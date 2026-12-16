"""Telegram Business: the bot answers people who write to the admin's PERSONAL account.

Setup (admin, needs Telegram Premium): Settings -> Business -> Chatbots -> choose this bot and the chats it may see.
Telegram then delivers `business_connection` / `business_message` updates and replies go out through that connection.
The admin's own messages in those chats count as 'admin is online', so the AI stays quiet while the admin talks."""
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import BusinessConnection, Message

import ai
import feed
from config import ADMIN_ID
from database import claim_throttle, get_meta, set_meta
from security import _is_banned, admin_only
from tgutil import esc, notify_admin

log = logging.getLogger(__name__)
router = Router(name="business")


async def owner_id() -> int:
    v = await get_meta("biz_owner")
    return int(v) if v else ADMIN_ID


@router.business_connection()
async def on_connection(conn: BusinessConnection, bot: Bot):
    enabled = bool(getattr(conn, "is_enabled", True))
    await set_meta("biz_conn", conn.id if enabled else "")
    await set_meta("biz_owner", str(conn.user.id))
    await notify_admin(bot, "Personal-account assistant: " + (
        "connected. People who write to your personal chats can now be answered by the AI (/bizmode)." if enabled
        else "disconnected."))


@router.business_message()
async def on_business_message(message: Message, bot: Bot):
    conn = message.business_connection_id
    user = message.from_user
    if not conn or not user:
        return
    if user.id == await owner_id() or user.is_bot:
        await feed.touch_admin()            # the admin is typing in his own chat: he is online
        return
    text = (message.text or message.caption or "").strip()
    body = esc(text[:500]) if text else f"[{message.content_type}]"
    await feed.emit(f"{feed._t()} {feed.label(user)} [personal chat] › {feed._mask(body)}")
    if await _is_banned(user.id):
        return
    mode = await get_meta("biz_mode", "auto")
    if mode == "off" or (mode == "auto" and not await ai.admin_offline()):
        return
    if not text or not await claim_throttle(f"biz:{user.id}:{message.message_id}", 5):
        return                                # media and duplicates are left for the admin
    try:
        await bot.read_business_message(business_connection_id=conn, chat_id=message.chat.id,
                                        message_id=message.message_id)
    except (TelegramAPIError, AttributeError):
        pass
    await ai.respond(bot, message.chat.id, user, text, via="business", business=conn)


@router.message(Command("bizmode"), F.chat.type == "private")
@admin_only
async def cmd_bizmode(message: Message, command: CommandObject):
    arg = (command.args or "").strip().lower()
    if arg in ("auto", "on", "off"):
        await set_meta("biz_mode", arg)
    mode = await get_meta("biz_mode", "auto")
    conn = await get_meta("biz_conn")
    await message.answer(
        f"<b>Personal-chat assistant: {mode.upper()}</b>\n"
        f"Connection: {'active' if conn else 'not connected (Settings > Business > Chatbots, needs Telegram Premium)'}\n"
        "auto = replies only while you are away · on = always · off = never\n/bizmode auto | on | off", parse_mode="HTML")
