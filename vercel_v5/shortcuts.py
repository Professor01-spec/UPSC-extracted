"""High priority private chat shortcuts. Never interpret typed admin labels as privileges."""
import csv
import io
import os
import json
from datetime import datetime
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.types import BufferedInputFile
from sqlalchemy import select, func
from cryptography.fernet import Fernet
from config import ADMIN_ID
from database import User, LegacyProfile, async_session, InboxItem, ScheduledTask
from keyboards import main_menu_kb, all_courses_webapp_kb
from tgutil import kb, btn

router = Router(name="shortcuts")
router.message.filter(F.chat.type == "private")
admin = F.from_user.id == ADMIN_ID


def safe_cell(value):
    if not isinstance(value, str):
        return value
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def export_csv(rows, key):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["id", "username", "first_name", "contact_number", "joined_at_utc", "is_banned",
                     "channel_last_known", "last_seen_utc", "bot_blocked", "referred_by", "stage", "medium",
                     "daily_optout", "legacy_pending", "previous_username", "previous_name", "previous_membership"])
    cipher = Fernet(key.encode()) if key else None
    for user, sealed in rows:
        previous = [user.id, None, None, None, None]
        if sealed:
            if not cipher:
                raise ValueError("Missing archive key")
            previous = json.loads(cipher.decrypt(sealed.encode()))
            if previous[0] != user.id:
                raise ValueError("Archive mismatch")
        writer.writerow(map(safe_cell, [
            user.id, user.username, user.first_name, previous[4], user.joined_at, user.is_banned,
            user.has_joined_backup_channel, user.last_seen_at, user.bot_blocked, user.referred_by,
            user.stage, user.medium, user.daily_optout, user.legacy_pending, *previous[1:4]]))
    return output.getvalue().encode("utf-8-sig")


@router.message(Command("exportall", "exportusers"), admin)
async def export_all(message):
    if message.chat.id != ADMIN_ID or message.from_user.id != ADMIN_ID:
        return
    async with async_session() as s:
        rows = (await s.execute(select(User, LegacyProfile.sealed)
            .outerjoin(LegacyProfile, LegacyProfile.user_id == User.id).order_by(User.id))).all()
    try:
        data = export_csv(rows, os.getenv("PROFILE_ARCHIVE_KEY"))
    except Exception:
        return await message.answer("Archive verification failed. No partial export was sent.")
    file = BufferedInputFile(data, filename=f"all_users_{datetime.utcnow():%Y%m%d_%H%M}.csv")
    await message.answer_document(file, caption=f"🔐 {len(rows)} users · Private admin export. Store securely.",
                                  protect_content=False)


@router.message(Command("admin", "start"), admin)
async def dashboard(message, state):
    await state.clear()
    async with async_session() as s:
        users, pending, retries = (await s.execute(select(
            select(func.count()).select_from(User).scalar_subquery(),
            select(func.count()).select_from(InboxItem).where(InboxItem.closed.is_(False)).scalar_subquery(),
            select(func.count()).select_from(ScheduledTask).where(ScheduledTask.task_type=="inbox").scalar_subquery()
        ))).one()
    await message.answer(f"<b>Admin desk</b>\n{users} users  ·  {pending} open  ·  {retries} queued\n\n"
        "/inbox  ·  Reply to messages\n/exportall  ·  Private user CSV\n/stats  ·  Activity and sales\n"
        "/pending  ·  Review orders\n/adminhelp  ·  All tools\n/menu  ·  Student view")


@router.message(Command("menu", "cancel"))
async def menu(message, state):
    await state.clear()
    await message.answer("<b>Study desk</b>\nChoose a tool or send a message to the admin.", reply_markup=main_menu_kb())


@router.message(Command("courses"))
async def catalog(message):
    await message.answer("<b>Course library</b>\nSearch by course or faculty and save favourites.", reply_markup=all_courses_webapp_kb())
