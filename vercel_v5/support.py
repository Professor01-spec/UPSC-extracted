"""English support entry points. Private button presses have already been acknowledged."""
from aiogram import Router, F
from batches import app_btn
from aiogram.filters import Command
from sqlalchemy import update
from config import ADMIN_ID
from database import User, async_session
from tgutil import btn, kb, get_bot_username
from security import forget_ban_cache

router = Router(name="support")
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")
admin = F.from_user.id == ADMIN_ID
HOME = "<b>Professor · Support</b>\n🔵 Target 2027 · 🟢 Foundation 2027–28\nBrowse by exam, subject or faculty.\n\nSend a message, photo, file or voice note here. The admin can reply in this chat.\n\nPlease keep passwords and payment codes private."
PRIVACY = ("Your private messages, attachments, name and available username go to the admin for support. "
           "We store Telegram IDs for replies, access checks and updates. Course enquiries may receive one reminder. Use /stop to pause morning prompts and broadcasts or /deletemydata to remove personal history. Existing order records are retained.")
def home_keys():
    return kb([app_btn("📚 Batch List  ·  Open Mini App")],
              [btn("My Batches","library:mine"),app_btn("★ Saved",view="?saved=1")],
              [btn("Browse by exam","library:list"),btn("Invite friends","library:share")],
              [btn("Community channels & groups","directory:public")],
              [btn("✉ Send a message","support:write"),btn("Help","support:help")],
              [btn("Today’s plan","support:today")])
def back():
    return kb([btn("‹ Home","support:home")])
def preferences():
    return kb([btn("Enable updates","support:on"),btn("Pause updates","support:off")],
              [btn("‹ Home","support:home")])

async def preference(uid, off):
    async with async_session.begin() as s:
        await s.execute(update(User).where(User.id==uid).values(daily_optout=off))
    return "Daily prompts and announcements paused. Your support chat stays open." if off else "Updates enabled."

@router.message(Command("ban","unban"),admin)
async def block(message,command):
    value=(command.args or "").strip()
    if not value.isdecimal() or len(value)>16 or int(value)==ADMIN_ID:
        return await message.answer("Use /ban or /unban followed by the Telegram ID from your private export.")
    uid=int(value)
    async with async_session.begin() as s:
        changed=await s.scalar(update(User).where(User.id==uid).values(is_banned=command.command=="ban").returning(User.id))
    forget_ban_cache(uid)
    await message.answer("Access updated." if changed else "User not found.")

@router.message(Command("privacy","deletemydata"))
async def privacy(message,command):
    if command.command=="privacy":
        return await message.answer(PRIVACY)
    await message.answer("Remove your personal history and pause updates? Order records are retained.",
        reply_markup=kb([btn("Confirm deletion","priv:yes"),btn("Keep data","priv:no")]))

@router.callback_query(F.data.in_({"priv:yes","priv:no"}))
async def confirm(call):
    if call.data=="priv:yes":
        from engage import delete_user_data
        await delete_user_data(call.from_user.id)
        await call.message.edit_text("Personal history removed. Updates paused.")
    else:
        await call.message.edit_text("Nothing was changed.")

@router.message(Command("settings"))
async def settings(message):
    await message.answer("Account settings", reply_markup=kb(
        [btn("Announcements","support:updates"), btn("Account data","support:privacy")]))


@router.message(Command("stop","resume","updates"))
async def prefs(message,command):
    if command.command=="updates":
        return await message.answer("🔵 <b>Updates</b> · Morning study prompts and admin announcements",reply_markup=preferences())
    await message.answer(await preference(message.from_user.id, command.command=="stop"))

@router.message(Command("start","help","contact","verify","menu"))
async def welcome(message, command):
    mode = "contact" if command.command == "start" and command.args == "support" else command.command
    text = {"verify":"✓ Membership verified. You can send a message.",
            "contact":"Send your question or attachment here. The admin can reply in this chat."}.get(mode,HOME)
    await message.answer(text,reply_markup=home_keys())

@router.callback_query()
async def navigate(call):
    if call.from_user.id==ADMIN_ID and call.data not in ("support:home","menu:main","support:today","support:help","support:privacy"):
        return await call.message.answer("Use /admin to open your admin desk.")
    action=call.data
    if action=="checkjoin":
        return await call.message.edit_text("✓ Membership verified.\n\n"+HOME,reply_markup=home_keys())
    if action=="support:today":
        from morning import plan, ist_now
        return await call.message.edit_text(plan(ist_now()),reply_markup=back())
    if action=="support:updates":
        return await call.message.edit_text("🔵 <b>Updates</b> · Morning study prompts and admin announcements",reply_markup=preferences())
    if action in ("support:off","support:on"):
        text=await preference(call.from_user.id,action=="support:off")
    elif action=="support:privacy":
        text=PRIVACY
    elif action in ("contact:open","support:write"):
        text="Send your question below. You can include a photo, voice message or document."
    elif action=="support:help":
        text="Use /batchlist to search or save batches, /mycourses for access and /invite to share. Send a message for a private reply.\n/verify checks membership.\n/updates manages broadcasts."
    else:
        return await call.message.edit_text(HOME,reply_markup=home_keys())
    await call.message.edit_text(text,reply_markup=back())

@router.message()
async def direct(message,inbox_result=None):
    if message.from_user.id==ADMIN_ID:
        return await message.answer("Reply to an inbox message or open /admin.")
    if inbox_result=="sent":
        from desk import auto_reply
        return await auto_reply(message)
    if inbox_result:
        return await message.answer("🟡 Saved. Delivery will retry automatically.")
    await message.answer(HOME,reply_markup=home_keys())

async def group_reply(message,bot,member):
    """Never quote private messages, student identifiers or personal details into a group."""
    from keyboards import join_channel_kb
    from config import BACKUP_CHANNEL
    handle=await get_bot_username(bot)
    link=btn("Open private support",url=f"https://t.me/{handle}?start=support")
    if not member:
        join=join_channel_kb(BACKUP_CHANNEL).inline_keyboard[0]
        return await message.reply("Join the backup channel to use support.",reply_markup=kb(join,[link]))
    text=(message.text or message.caption or "").lower().strip()
    if text.startswith(("/batchlist","/courses","/batches")) or "batch" in text:
        return await message.reply("Explore batches by exam, subject and medium in private.",
            reply_markup=kb([btn("Open Batch List",url=f"https://t.me/{handle}?start=batchlist")]))
    if text.startswith(("/help","/start","/contact")) or "support" in text:
        answer="Open the bot below and send your question directly. The admin will reply there."
    elif "join" in text or "verif" in text:
        answer="Your backup channel membership is verified."
    elif "update" in text or "broadcast" in text:
        answer="Open the bot and use /updates to manage announcements."
    elif text in {"hi","hello","hey","namaste"}:
        answer="Hello! How can we help? Use private support for account questions."
    else:
        answer="For a personal reply, send this to the admin in private support."
    await message.reply(answer,reply_markup=kb([link]))
