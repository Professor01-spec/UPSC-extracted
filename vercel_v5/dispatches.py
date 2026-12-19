"""Admin-created broadcasts. Enqueue once, account for each Telegram result."""
import json
from datetime import datetime, timedelta

from aiogram import Router, F
from aiogram.filters import Command
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert

from config import ADMIN_ID
from database import async_session, User, ConnectedChat, ScheduledTask, Dispatch
from keyboards import AdminBroadcast
from tgutil import esc

router = Router(name="dispatches")
router.message.filter(F.chat.type == "private", F.from_user.id == ADMIN_ID)
TARGETS = ("users", "groups", "all", "hindi", "english", "prelims", "mains", "statepsc", "net")


def eligible():
    return (User.id > 0, User.id != ADMIN_ID, User.is_banned.is_(False),
            User.bot_blocked.is_(False), User.daily_optout.is_(False))


async def audience(s, target, *, promotional=False):
    if target not in TARGETS:
        raise ValueError("Unknown target")
    users, groups = [], []
    if target != "groups":
        q = select(User.id).where(*eligible())
        if promotional:
            q = q.where(User.last_seen_at.is_not(None), User.legacy_pending.is_(False))
        if target in ("hindi", "english"):
            q = q.where(User.medium == target)
        elif target not in ("users", "all"):
            q = q.where(User.stage == target)
        users = list(await s.scalars(q.order_by(User.id)))
    if target in ("groups", "all"):
        groups = list(await s.scalars(select(ConnectedChat.id).where(
            ConnectedChat.type.in_(("group","supergroup")), ConnectedChat.is_active.is_(True))))
    return users, groups


async def counts(s):
    return (await s.execute(select(
        select(func.count()).select_from(User).scalar_subquery(),
        select(func.count()).select_from(User).where(*eligible()).scalar_subquery(),
        select(func.count()).select_from(User).where(*eligible(),User.legacy_pending.is_(True)).scalar_subquery(),
        select(func.count()).select_from(User).where(User.bot_blocked.is_(True)).scalar_subquery(),
        select(func.count()).select_from(ConnectedChat).where(ConnectedChat.is_active.is_(True),
            ConnectedChat.type.in_(("group","supergroup"))).scalar_subquery()
    ))).one()


@router.message(Command("stats"))
async def stats(message):
    async with async_session() as s:
        total, candidates, imported, blocked, groups = await counts(s)
        from database import UserActivity, CourseInterest
        now=datetime.utcnow()
        start=(now+timedelta(minutes=330)).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(minutes=330)
        visits=await s.scalar(select(func.count(func.distinct(UserActivity.user_id))).where(
            UserActivity.step=="visit",UserActivity.created_at>=start,UserActivity.user_id!=ADMIN_ID))
        leads=await s.scalar(select(func.count(func.distinct(CourseInterest.user_id))).where(CourseInterest.created_at>=start))
    await message.answer(f"Today (IST) · {visits} visitors · {leads} interested students\n<b>Audience</b>\nSaved: {total} · Eligible: {candidates}\n"
        f"Imported among eligible: {imported}\nBlocked: {blocked} · Active groups: {groups}\n"
        "Eligibility does not guarantee Telegram delivery. See /delivery.")


async def check_groups(bot):
    import asyncio
    async with async_session() as s:
        chats = list(await s.scalars(select(ConnectedChat).where(ConnectedChat.is_active.is_(True),
                ConnectedChat.type.in_(("group","supergroup"))).order_by(ConnectedChat.title)))
    limit = asyncio.Semaphore(6)
    async def inspect(chat):
        async with limit:
            try:
                me = await bot.get_chat_member(chat.id, bot.id, request_timeout=3)
                if me.status in ("administrator","creator"):
                    status = "admin"
                elif me.status in ("left","kicked"):
                    status = "removed"
                elif me.status == "restricted" and not me.can_send_messages:
                    status = "restricted"
                else:
                    status = "member"
            except Exception:
                status = "unverified"
            return chat.title or "Group", status
    return await asyncio.gather(*(inspect(chat) for chat in chats))


@router.message(Command("groups"))
async def groups(message):
    chats = await check_groups(message.bot)
    lines = [f"<b>Connected groups · {len(chats)}</b>"]
    for title, status in chats:
        lines.append(f"{esc(title[:60])} · {status}")
    lines.append("With privacy mode on, make the bot an admin to receive ordinary group messages.")
    for i in range(0,len(lines),12):
        await message.answer("\n".join(lines[i:i+12]))


@router.message(Command("broadcast"))
async def start(message, state, command):
    target = (command.args or "users").strip().lower()
    if target not in TARGETS:
        return await message.answer("Use /broadcast users, /broadcast groups or /broadcast all.")
    async with async_session() as s:
        users, groups = await audience(s, target)
    await state.clear()
    if not users and not groups:
        return await message.answer("No eligible recipients for this audience.")
    await state.set_state(AdminBroadcast.waiting_message)
    await state.set_data(dict(target=target, ids=[]))
    await message.answer(f"<b>Draft · {target}</b>\n{len(users)} users · {len(groups)} groups\n"
        "Send text or media here. Use /send to publish or /cancel to discard.")


async def queue(s, key, target, ids, *, pages=None,campaign=None):
    ids = list(dict.fromkeys(ids))
    users, groups = await audience(s, target, promotional=pages is not None)
    channels = list(await s.scalars(select(ConnectedChat.id).where(ConnectedChat.type=="channel",
                    ConnectedChat.is_active.is_(True),ConnectedChat.is_admin.is_(True)))) if campaign else []
    total = len(ids)*(len(users)+len(groups)+len(channels))
    if not total:
        return 0
    job = await s.scalar(insert(Dispatch).values(id=key,total=total).on_conflict_do_nothing().returning(Dispatch.id))
    if job is None:
        return None
    now = datetime.utcnow()
    for i, mid in enumerate(ids):
        payload = json.dumps(dict(from_chat=ADMIN_ID,message_id=mid,dispatch=key) if pages is None else
                             dict(approved_page=pages[i], dispatch=key, campaign=campaign))
        for kind, destinations in (("copy_dm",users),("copy_group",groups),("offer_channel",channels)):
            for start in range(0,len(destinations),500):
                await s.execute(insert(ScheduledTask).values([dict(task_type=kind, chat_id=uid, payload=payload,
                    run_at=now+timedelta(seconds=i*2),dedupe_key=f"bc:{key}:{mid}:{uid}")
                    for uid in destinations[start:start+500]]))
    return total


@router.message(Command("send"))
async def send(message, state):
    if await state.get_state() != AdminBroadcast.waiting_message.state:
        return await message.answer("Start a draft with /broadcast.")
    data = await state.get_data()
    if not data.get("ids"):
        return await message.answer("Add a message to this draft first.")
    async with async_session.begin() as s:
        n = await queue(s, message.message_id, data["target"], data["ids"])
    await state.clear()
    if n is None:
        return
    await message.answer(f"Queued {n} deliveries. Check /delivery for Telegram results.")


@router.message(Command("delivery"))
async def delivery(message):
    async with async_session() as s:
        jobs = list(await s.scalars(select(Dispatch).where(Dispatch.id>0).order_by(Dispatch.id.desc()).limit(5)))
    lines = ["<b>Latest broadcasts</b>"]
    for j in jobs:
        remaining = j.total-j.sent-j.failed-j.skipped
        lines.append(f"{j.created_at:%d %b %H:%M} UTC · {j.total} total\n"
            f"Sent {j.sent} · Failed {j.failed} · Skipped {j.skipped} · Pending {remaining}")
    await message.answer("\n\n".join(lines) if jobs else "No tracked broadcasts yet. Start with /broadcast.")


@router.message(AdminBroadcast.waiting_message, (F.text == None) | ~F.text.startswith("/"), ~F.reply_to_message)
async def collect(message, state):
    if not (message.text or message.photo or message.video or message.voice or message.audio or message.document or message.animation or message.sticker):
        return await message.answer("Send text, a photo, video, audio, sticker or file.")
    data = await state.get_data()
    ids = list(dict.fromkeys(data.get("ids", []) + [message.message_id]))
    await state.update_data(ids=ids)
    await message.answer(f"Draft · {len(ids)} message(s). /send or /cancel")
