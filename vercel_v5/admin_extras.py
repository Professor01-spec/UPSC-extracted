"""More admin tools: /aigaps, /groupstats, /funnel and the notes library (/addnote, /notes)."""
import logging
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from sqlalchemy import distinct, func, select

from database import (
    AiGap, ConnectedChat, GroupDay, Note, Order, PyqSession, User, CourseInterest, async_session,
)
from security import admin_only
from tgutil import GREEN, btn, esc, kb, ist_today

log = logging.getLogger(__name__)
router = Router(name="admin_extras")
PRIV = F.chat.type == "private"


@router.message(Command("aigaps"), PRIV)
@admin_only
async def cmd_aigaps(message: Message):
    async with async_session() as s:
        rows = (await s.execute(select(AiGap).order_by(AiGap.id.desc()).limit(15))).scalars().all()
    lines = [f"- {esc(r.text[:140])}" for r in rows]
    await message.answer("<b>Questions the AI could not answer</b>\n" + ("\n".join(lines) or "None so far.") +
                         "\n\nTeach it with /aiinfo add <text>.", parse_mode="HTML")


@router.message(Command("groupstats"), PRIV)
@admin_only
async def cmd_groupstats(message: Message):
    since = ist_today() - timedelta(days=7)
    async with async_session() as s:
        rows = (await s.execute(
            select(ConnectedChat.title, ConnectedChat.id, func.coalesce(func.sum(GroupDay.messages), 0),
                   func.coalesce(func.sum(GroupDay.relevant), 0), func.coalesce(func.sum(GroupDay.offtopic), 0),
                   func.coalesce(func.sum(GroupDay.flagged), 0))
            .join(GroupDay, (GroupDay.chat_id == ConnectedChat.id) & (GroupDay.day >= since), isouter=True)
            .where(ConnectedChat.is_active.is_(True)).group_by(ConnectedChat.id, ConnectedChat.title)
            .order_by(func.coalesce(func.sum(GroupDay.messages), 0).desc()).limit(20))).all()
    lines = [f"{esc(t or str(i))[:28]}: {m} msgs · {r} relevant · {o} off-topic · {f} removed" for t, i, m, r, o, f in rows]
    await message.answer("<b>Group activity (7 days)</b>\n" + ("\n".join(lines) or "No groups connected yet."), parse_mode="HTML")


@router.message(Command("funnel"), PRIV)
@admin_only
async def cmd_funnel(message: Message):
    async with async_session() as s:
        async def one(q):
            return (await s.execute(q)).scalar() or 0
        users = await one(select(func.count(User.id)))
        verified = await one(select(func.count(User.id)).where(User.has_joined_backup_channel.is_(True)))
        viewed = await one(select(func.count(distinct(CourseInterest.user_id))))
        ordered = await one(select(func.count(distinct(Order.user_id))))
        paid = await one(select(func.count(distinct(Order.user_id))).where(Order.status == "approved"))
        auto = await one(select(func.count(Order.id)).where(Order.auto_approved.is_(True)))
        pyq_users = await one(select(func.count(distinct(PyqSession.user_id))))
    pct = lambda a, b: f"{round(a * 100 / b)}%" if b else "-"
    await message.answer(
        "<b>Funnel</b>\n"
        f"Started: {users}\nVerified (backup group): {verified} ({pct(verified, users)})\n"
        f"Viewed a course: {viewed} ({pct(viewed, verified)})\nSubmitted payment: {ordered} ({pct(ordered, viewed)})\n"
        f"Paid: {paid} ({pct(paid, ordered)}) · auto-approved orders: {auto}\n"
        f"Students who used PYQ practice: {pyq_users}", parse_mode="HTML")


# ---------------------------------------------------------------- notes library
@router.message(Command("addnote"), PRIV)
@admin_only
async def cmd_addnote(message: Message, command: CommandObject):
    """Reply to a document with: /addnote <tag> <title>"""
    parts = (command.args or "").split(maxsplit=1)
    doc = message.reply_to_message.document if message.reply_to_message else None
    if len(parts) < 2 or not doc:
        return await message.answer("Reply to a PDF/document with: /addnote <tag> <title>   e.g. /addnote polity Laxmikanth summary")
    async with async_session() as s:
        s.add(Note(tag=parts[0].lower()[:40], title=parts[1][:160], file_id=doc.file_id))
        await s.commit()
    await message.answer(f"Note saved under '{parts[0].lower()}'.")


@router.message(Command("notes"), PRIV)
async def cmd_notes(message: Message, command: CommandObject):
    tag = (command.args or "").strip().lower()
    async with async_session() as s:
        if tag:
            rows = (await s.execute(select(Note).where(Note.tag.ilike(f"%{tag}%")).order_by(Note.id.desc()).limit(10))).scalars().all()
        else:
            tags = (await s.execute(select(Note.tag, func.count()).group_by(Note.tag).order_by(Note.tag))).all()
            if not tags:
                return await message.answer("No notes are available yet.")
            return await message.answer("Available topics: " + ", ".join(f"{t} ({n})" for t, n in tags) + "\nUse /notes <topic>.")
    if not rows:
        return await message.answer("No notes found for that topic. Use /notes to see topics.")
    await message.answer("Select a note:", reply_markup=kb(*[[btn(r.title[:40], f"note:{r.id}", style=GREEN)] for r in rows]))


@router.callback_query(F.data.startswith("note:"))
async def cb_note(call: CallbackQuery):
    async with async_session() as s:
        n = await s.get(Note, int(call.data.split(":")[1]))
    if n:
        await call.message.answer_document(n.file_id, caption=n.title)
    await call.answer()
