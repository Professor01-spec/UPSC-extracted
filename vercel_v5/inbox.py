"""Private support messages, durable delivery and server-side reply routing."""
from datetime import datetime, timedelta
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message, ReplyParameters
from sqlalchemy import select, func, or_, update
from sqlalchemy.dialects.postgresql import insert

from config import ADMIN_ID
from database import async_session, ContactMessage, InboxItem, ScheduledTask
from feed import _mask
from tgutil import esc, kb, btn

log = logging.getLogger(__name__)
router = Router(name="private_inbox")
router.message.filter(F.chat.type == "private", F.from_user.id == ADMIN_ID)
router.callback_query.filter(F.from_user.id == ADMIN_ID, F.message.chat.id == ADMIN_ID)


def is_plain(message, state):
    if state and not state.startswith("ContactFlow:"):
        return False
    if message.web_app_data or message.successful_payment:
        return False
    return bool(message.text or message.photo or message.video or message.document or message.audio
                or message.voice or message.sticker or message.video_note or message.animation
                or message.contact or message.location or message.poll or message.dice) and not (
                    message.text or "").startswith("/")


async def accept(message):
    user = message.from_user
    body = _mask(message.text or message.caption or "")
    kind = "text" if message.text else message.content_type.value
    async with async_session.begin() as s:
        row = insert(InboxItem).values(user_id=user.id, source_id=message.message_id,
            label=(user.full_name or "Student")[:100], username=user.username,
            body=body, kind=kind).on_conflict_do_nothing().returning(InboxItem.id)
        ticket = (await s.execute(row)).scalar_one_or_none()
        if ticket is None:
            return False
        s.add(ContactMessage(user_id=user.id, direction="in", content=body or f"[{kind}]"))
        s.add(ScheduledTask(task_type="inbox", chat_id=ADMIN_ID, message_id=ticket,
            payload="{}", run_at=datetime.utcnow()+timedelta(seconds=25), dedupe_key=f"inbox:{ticket}"))
    try:
        await deliver(message.bot, ticket)
    except Exception as exc:
        log.warning("Support retry queued (%s)", type(exc).__name__)
        return "queued"
    return "sent"


def heading(row):
    handle = f" @{row.username}" if row.username else ""
    when = (row.created_at + timedelta(hours=5, minutes=30)).strftime("%d %b %H:%M IST")
    return (f"📨 #{row.id} · {when}\n{row.label}{handle}\nID {row.user_id} · {row.kind}\n"
            "Reply here to answer privately.")


async def deliver(bot, ticket, retry=False):
    async with async_session.begin() as s:
        row = await s.get(InboxItem, ticket, with_for_update=True)
        if not row or row.delivered:
            return
        if not row.header_id:
            text = heading(row)
            if row.kind == "text" and len(row.body) <= 3600:
                text += "\n\n" + row.body
            sent = await bot.send_message(ADMIN_ID, text, parse_mode=None, protect_content=True,
                reply_markup=kb([btn("✓ Resolve", f"ticket:close:{ticket}")]))
            row.header_id = sent.message_id
            if row.kind == "text" and len(row.body) <= 3600:
                row.delivered = True
    async with async_session.begin() as s:
        row = await s.get(InboxItem, ticket, with_for_update=True)
        if not row:
            return
        if not row.delivered:
            reply = ReplyParameters(message_id=row.header_id, allow_sending_without_reply=True)
            if row.kind == "text":
                sent = await bot.send_message(ADMIN_ID, row.body, parse_mode=None,
                    reply_parameters=reply, protect_content=True)
            else:
                options = {}
                if row.kind in ("photo", "document", "video", "audio", "voice", "animation"):
                    options.update(caption=row.body, parse_mode=None)
                sent = await bot.copy_message(ADMIN_ID, row.user_id, row.source_id,
                    reply_parameters=reply, protect_content=True, **options)
            row.copy_id = sent.message_id
            row.delivered = True
        if not retry:
            from sqlalchemy import delete
            await s.execute(delete(ScheduledTask).where(ScheduledTask.dedupe_key == f"inbox:{ticket}"))


@router.message(Command("inbox"))
async def inbox(message: Message):
    async with async_session() as s:
        items = (await s.scalars(select(InboxItem).where(InboxItem.closed.is_(False))
                  .order_by(InboxItem.id.desc()).limit(10))).all()
        count = await s.scalar(select(func.count()).select_from(InboxItem).where(InboxItem.closed.is_(False)))
    if not items:
        return await message.answer("Inbox clear ✓")
    lines = [f"<b>Open requests · {count}</b>\nTap a number to reopen the message."]
    for t in items:
        lines.append(f"#{t.id} · {esc(t.label[:35])} · {esc(t.body[:65] or t.kind)}")
    await message.answer("\n\n".join(lines), reply_markup=kb(*[
        [btn(f"#{t.id}", f"ticket:open:{t.id}") for t in items[i:i+4]] for i in range(0,len(items),4)]))


@router.callback_query(F.data.startswith("ticket:"))
async def manage(call):
    _, action, ident = call.data.split(":")
    async with async_session.begin() as s:
        t = await s.get(InboxItem, int(ident))
        if not t:
            return await call.answer("Request no longer available")
        if action == "close":
            t.closed = True
            return await call.answer("Resolved ✓")
        original = t.copy_id or t.header_id
    await call.answer()
    if not t.delivered:
        try:
            return await deliver(call.bot, t.id)
        except Exception:
            return await call.message.answer("Attachment unavailable. Open the original ticket to reply.")
    await call.message.answer(heading(t) + "\n\n" + t.body[:3400], parse_mode=None,
        reply_parameters=ReplyParameters(message_id=original, allow_sending_without_reply=True),
        reply_markup=kb([btn("✓ Resolve", f"ticket:close:{t.id}")]), protect_content=True)


@router.message(F.reply_to_message)
async def reply(message: Message):
    from aiogram.dispatcher.event.bases import SkipHandler
    parent = message.reply_to_message
    if not parent.from_user or parent.from_user.id != message.bot.id:
        raise SkipHandler
    async with async_session() as s:
        ticket = await s.scalar(select(InboxItem).where(or_(
            InboxItem.header_id == parent.message_id, InboxItem.copy_id == parent.message_id)))
        if ticket is None and parent.reply_markup:
            data = parent.reply_markup.inline_keyboard[0][0].callback_data or ""
            if data.startswith("ticket:close:"):
                ticket = await s.get(InboxItem, int(data.split(":")[-1]))
    if ticket is None:
        raise SkipHandler
    try:
        await message.copy_to(chat_id=ticket.user_id, protect_content=True)
    except Exception:
        return await message.reply("Delivery failed. Request stays open.")
    async with async_session.begin() as s:
        await s.execute(update(InboxItem).where(InboxItem.id == ticket.id).values(closed=True))
        s.add(ContactMessage(user_id=ticket.user_id, direction="out",
              content=_mask(message.text or message.caption or "[media]")))
    await message.reply(f"✓ Reply sent · #{ticket.id}")
