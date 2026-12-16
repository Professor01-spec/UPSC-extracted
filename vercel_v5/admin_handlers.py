import csv
import io
import re
from datetime import datetime, timedelta
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, BufferedInputFile
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from sqlalchemy import select, func, desc

from database import (
    async_session, Course, Section, Order, UserCourse, User, UserActivity, ContactMessage,
    ConnectedChat, PromoCode, GroupEvent, Referral, StudyStreak, get_meta, set_meta,
)
from keyboards import AdminAddCourse, AdminBroadcast
from config import ADMIN_ID
from security import auto_delete_task, admin_unban_user, forget_ban_cache
from scheduler import enqueue_many
from community import active_chat_ids, remove_user_from_chats, verify_chats
from tgutil import esc

router = Router(name="admin")
# Admin commands only work in the admin's private chat with the bot.
router.message.filter(F.chat.type == "private", F.from_user.id == ADMIN_ID)

def admin_only(message: Message) -> bool:
    return message.from_user.id == ADMIN_ID


def uid_tag(user_id: int) -> str:
    """User ID wrapped so a single tap copies it in Telegram."""
    return f"<code>{user_id}</code>"


def _parse_price(txt: str):
    """Returns (price_or_None, error_message_or_None)."""
    txt = txt.strip().upper()
    if txt == "TBD":
        return None, None
    try:
        return float(txt), None
    except ValueError:
        return 0, f"⚠️ '{txt}' isn't a valid number. Send a number only (e.g. 350) or type 'TBD'."


def _parse_id(txt: str):
    """Returns (id_or_None, error_message_or_None) — guards against non-numeric IDs."""
    try:
        return int(txt.strip()), None
    except ValueError:
        return None, f"⚠️ '{txt}' isn't a valid ID. Send a number only."

# ================= NEW: PREMIUM ADMIN COMMANDS =================
@router.message(Command("createpromo"))
async def cmd_create_promo(message: Message):
    if not admin_only(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        return await message.answer("Usage: /createpromo <CODE> <DISCOUNT_PERCENT>\nExample: /createpromo DIWALI 20")
    code = parts[1].strip().upper()
    try:
        percent = int(parts[2])
    except ValueError:
        return await message.answer("Discount must be a whole number from 1 to 90.")
    if not re.fullmatch(r"[A-Z0-9_-]{3,80}", code) or not 1 <= percent <= 90:
        return await message.answer("Use a 3–80 character code (letters/numbers/_/-) and discount 1–90%.")
    async with async_session() as session:
        promo = await session.get(PromoCode, code)
        if promo:
            promo.discount = percent
            promo.is_active = True
        else:
            session.add(PromoCode(code=code, discount=percent, is_active=True))
        await session.commit()
    await message.answer(f"🎟️ Promo Code <b>{code}</b> created with {percent}% discount!", parse_mode="HTML")

@router.message(Command("addforall"))
async def cmd_addforall(message: Message):
    """Reply to an ad with /addforall: queued to every active group/channel, auto-deleted after 22h."""
    if not admin_only(message): return
    if not message.reply_to_message:
        return await message.answer("❌ Ad message/photo par reply karke /addforall bhejo.")
    ids = await active_chat_ids(only_groups=False)
    if not ids:
        return await message.answer("⚠️ Bot abhi kisi group/channel me nahi hai.")
    queued = await enqueue_many("copy_group", ids, payload={
        "from_chat": message.chat.id, "message_id": message.reply_to_message.message_id})
    await message.answer(f"📢 {queued} chats ke liye queue ho gaya. Rate-limit ke saath bhejna "
                         "shuru ho gaya hai (46 ghante baad auto-delete; Telegram 48h se purane messages delete nahi karne deta).")


# ================= ADD COURSE =================
@router.message(Command("addcourse"))
async def cmd_add_course(message: Message, state: FSMContext):
    if not admin_only(message):
        return
    await state.set_state(AdminAddCourse.name)
    await message.answer("➕ <b>New Course</b>\n\nSend the course name:")


@router.message(AdminAddCourse.name)
async def add_course_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text.strip())
    await state.set_state(AdminAddCourse.faculty)
    await message.answer("👨‍🏫 Faculty/Institute name:")


@router.message(AdminAddCourse.faculty)
async def add_course_faculty(message: Message, state: FSMContext):
    await state.update_data(faculty=message.text.strip())
    await state.set_state(AdminAddCourse.medium)
    await message.answer("🌐 Medium (English / Hindi / Both):")


@router.message(AdminAddCourse.medium)
async def add_course_medium(message: Message, state: FSMContext):
    await state.update_data(medium=message.text.strip())
    await state.set_state(AdminAddCourse.notes)
    await message.answer("📝 Short notes/description (or '-' if none):")


@router.message(AdminAddCourse.notes)
async def add_course_notes(message: Message, state: FSMContext):
    notes = "" if message.text.strip() == "-" else message.text.strip()
    await state.update_data(notes=notes)
    await state.set_state(AdminAddCourse.price)
    await message.answer("💰 Price in ₹ (number only, or 'TBD' if not decided yet):")


@router.message(AdminAddCourse.price)
async def add_course_price(message: Message, state: FSMContext):
    price, error = _parse_price(message.text)
    if error:
        await message.answer(error)
        return  # stay in same state, let them retry
    await state.update_data(price=price)
    await state.set_state(AdminAddCourse.section)

    async with async_session() as session:
        result = await session.execute(select(Section).where(Section.parent_id.isnot(None)))
        sections = result.scalars().all()
    listing = "\n".join(f"{s.id} — {s.name}" for s in sections) or "(No sub-sections found in DB)"
    await message.answer(
        f"📂 Which section(s)? Send the section ID (comma-separated if the course belongs in multiple sections):\n\n{listing}"
    )


@router.message(AdminAddCourse.section)
async def add_course_section(message: Message, state: FSMContext):
    data = await state.get_data()
    try:
        section_ids = [int(x.strip()) for x in message.text.split(",")]
    except ValueError:
        await message.answer("⚠️ Send numbers only, comma-separated. Try again:")
        return

    async with async_session() as session:
        course = Course(name=data["name"], faculty=data["faculty"], medium=data["medium"],
                         notes=data["notes"], price=data["price"], is_custom=True)
        for sid in section_ids:
            section = await session.get(Section, sid)
            if section:
                course.sections.append(section)
        session.add(course)
        await session.commit()
        await session.refresh(course)

    await state.clear()
    price_tag = f"₹{int(course.price)}" if course.price is not None else "TBD"
    await message.answer(f"✅ Course added!\n\n📘 {course.name} — {price_tag}\n🆔 Course ID: {course.id}")
    await _announce_new_course(message, course)


# ================= QUICK ADD (one-line, using section KEYS) =================
@router.message(Command("quickadd"))
async def cmd_quick_add(message: Message):
    if not admin_only(message):
        return
    body = message.text.split(maxsplit=1)
    if len(body) != 2:
        await message.answer(
            "Usage:\n/quickadd Name | Faculty | Medium | Notes | Price(or TBD) | section_key1,section_key2\n\n"
            "Example:\n/quickadd Polity Crash 2027 | Jatin Gupta | Hindi | Complete crash course | 499 | subj_polity\n\n"
            "Use /listsectionkeys to see valid section keys."
        )
        return
    parts = [p.strip() for p in body[1].split("|")]
    if len(parts) != 6:
        await message.answer("⚠️ Need exactly 6 parts separated by '|': Name | Faculty | Medium | Notes | Price | section_keys")
        return
    name, faculty, medium, notes, price_txt, keys_txt = parts
    price, error = _parse_price(price_txt)
    if error:
        await message.answer(error)
        return
    section_keys = [k.strip() for k in keys_txt.split(",") if k.strip()]

    async with async_session() as session:
        result = await session.execute(select(Section))
        sections_by_key = {s.key: s for s in result.scalars().all()}
        matched, unmatched = [], []
        for k in section_keys:
            if k in sections_by_key:
                matched.append(sections_by_key[k])
            else:
                unmatched.append(k)
        course = Course(name=name, faculty=faculty, medium=medium, notes=notes, price=price, is_custom=True)
        course.sections = matched
        session.add(course)
        await session.commit()
        await session.refresh(course)

    await _announce_new_course(message, course)
    price_tag = f"₹{int(course.price)}" if course.price is not None else "TBD"
    warn = f"\n⚠️ Unknown section key(s) ignored: {', '.join(unmatched)}" if unmatched else ""
    await message.answer(
        f"✅ Course added!\n\n📘 {course.name} — {price_tag}\n🆔 Course ID: {course.id}\n"
        f"📂 Sections: {', '.join(s.name for s in matched) or '(none — unlisted)'}{warn}"
    )


@router.message(Command("listsectionkeys"))
async def cmd_list_section_keys(message: Message):
    if not admin_only(message):
        return
    async with async_session() as session:
        result = await session.execute(select(Section).order_by(Section.parent_id, Section.id))
        sections = result.scalars().all()
    lines = ["🔑 <b>Section Keys</b> (use with /quickadd, /movecourse)\n"]
    for s in sections:
        tag = " (top-level)" if s.parent_id is None else ""
        lines.append(f"<code>{s.key}</code> — {s.name}{tag}")
    text = "\n".join(lines)
    for i in range(0, len(text), 3500):
        await message.answer(text[i:i + 3500])


# ================= MANUAL GRANT =================
@router.message(Command("grant"))
async def cmd_grant(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 3:
        await message.answer("Usage: /grant <user_id> <course_id>\n\nDirectly unlocks a course for a user — bypasses payment, shows up in their 'My Courses' immediately.")
        return
    user_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    course_id, id_error2 = _parse_id(parts[2])
    if id_error2:
        await message.answer(id_error2)
        return
    async with async_session() as session:
        user = await session.get(User, user_id)
        course = await session.get(Course, course_id)
        if not user:
            await message.answer("❌ User not found (they must /start the bot at least once first).")
            return
        if not course:
            await message.answer("❌ Course ID not found.")
            return
        existing = await session.execute(
            select(UserCourse).where(UserCourse.user_id == user_id, UserCourse.course_id == course_id)
        )
        if existing.scalar_one_or_none():
            await message.answer("ℹ️ This user already owns this course.")
            return
        session.add(UserCourse(user_id=user_id, course_id=course_id))
        await session.commit()

    try:
        group_text = (
            f"🎉 Professor has assigned you <b>{course.name}</b>!\n\n"
            + (f"Join the group here: {course.group_link}" if course.group_link
               else "The group link will be added shortly — check 'My Courses' again soon.")
        )
        await message.bot.send_message(user_id, group_text)
    except Exception:
        pass
    await message.answer(f"✅ Granted {course.name} (ID {course.id}) to user {uid_tag(user_id)}.")


# ================= QUICK COMMANDS =================
@router.message(Command("price"))
async def cmd_price(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 3:
        await message.answer("Usage: /price <course_id> <new_price_or_TBD>")
        return
    course_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    price, error = _parse_price(parts[2])
    if error:
        await message.answer(error)
        return
    async with async_session() as session:
        course = await session.get(Course, course_id)
        if not course:
            await message.answer("❌ Course ID not found.")
            return
        old_price = course.price
        course.price = price
        await session.commit()
        tag = f"₹{int(price)}" if price is not None else "TBD"
        await message.answer(f"✅ Price updated: {course.name} → {tag}")
        course_name, cid = course.name, course.id
    if price is not None and (old_price is None or price < old_price):
        # Automatic price-drop alert for students who opened this course in the last 60 days.
        from database import CourseInterest
        async with async_session() as session:
            owned = select(UserCourse.user_id).where(UserCourse.course_id == cid)
            ids = [r[0] for r in (await session.execute(
                select(CourseInterest.user_id).join(User, User.id == CourseInterest.user_id).where(
                    CourseInterest.course_id == cid,
                    CourseInterest.created_at >= datetime.utcnow() - timedelta(days=60),
                    User.is_banned.is_(False), User.bot_blocked.is_(False),
                    CourseInterest.user_id.notin_(owned)))).all()]
        queued = await enqueue_many("dm", ids, payload={
            "kind": "price_drop", "course": course_name, "course_id": cid,
            "old": int(old_price) if old_price is not None else "TBD", "new": int(price)},
            dedupe_prefix=f"dm:pd:{cid}:{int(price)}")
        if queued:
            await message.answer(f"🔔 {queued} interested students ko price-drop alert queue ho gaya.")


@router.message(Command("removecourse"))
async def cmd_remove_course(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2:
        await message.answer(
            "Usage: /removecourse [course_id]\n"
            "Multiple at once: /removecourse 12,15,20  (comma or space separated)"
        )
        return

    raw_ids = [p for p in parts[1].replace(",", " ").split() if p]
    ids, bad = [], []
    for raw in raw_ids:
        cid, err = _parse_id(raw)
        if err:
            bad.append(raw)
        else:
            ids.append(cid)

    if bad:
        await message.answer(f"⚠️ Skipping invalid ID(s): {', '.join(bad)}")

    if not ids:
        return

    removed, missing = [], []
    async with async_session() as session:
        for cid in ids:
            course = await session.get(Course, cid)
            if not course:
                missing.append(cid)
                continue
            course.is_active = False
            removed.append(f"{cid} — {course.name}")
        await session.commit()

    reply = ""
    if removed:
        reply += f"🗑️ Hidden {len(removed)} course(s):\n" + "\n".join(removed)
    if missing:
        reply += ("\n\n" if reply else "") + "❌ Not found: " + ", ".join(str(m) for m in missing)
    await message.answer(reply or "Nothing removed.")


@router.message(Command("setlink"))
async def cmd_set_link(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) != 3:
        await message.answer("Usage: /setlink <course_id> <group_link>")
        return
    course_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        course = await session.get(Course, course_id)
        if not course:
            await message.answer("❌ Course ID not found.")
            return
        course.group_link = parts[2].strip()
        await session.commit()
        owners = [r[0] for r in (await session.execute(select(UserCourse.user_id).where(UserCourse.course_id == course_id))).all()]
    if owners:
        await enqueue_many("dm", owners, payload={"kind": "link_updated", "course": course.name},
                           dedupe_prefix=f"dm:linkupd:{course_id}:{int(datetime.utcnow().timestamp() // 3600)}")
        await message.answer(f"🔗 Group link set: {course.name}")


@router.message(Command("trending_add"))
async def cmd_trending_add(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer("Usage: /trending_add <course_id>")
        return
    course_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        course = await session.get(Course, course_id)
        if not course:
            await message.answer("❌ Course ID not found.")
            return
        course.is_trending = True
        await session.commit()
        await message.answer(f"🔥 Added to trending: {course.name}")


@router.message(Command("trending_remove"))
async def cmd_trending_remove(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer("Usage: /trending_remove <course_id>")
        return
    course_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        course = await session.get(Course, course_id)
        if not course:
            await message.answer("❌ Course ID not found.")
            return
        course.is_trending = False
        await session.commit()
        await message.answer(f"➖ Removed from trending: {course.name}")


@router.message(Command("listcourses"))
async def cmd_list_courses(message: Message):
    if not admin_only(message):
        return
    async with async_session() as session:
        result = await session.execute(select(Course).where(Course.is_active == True))  # noqa: E712
        courses = result.scalars().all()
    if not courses:
        await message.answer("No courses found.")
        return
    lines = []
    for c in courses:
        tag = f"₹{int(c.price)}" if c.price is not None else "TBD"
        star = "🔥" if c.is_trending else ""
        lines.append(f"{c.id}. {star}{c.name} — {tag}")
    text = "\n".join(lines)
    for i in range(0, len(text), 3500):
        await message.answer(text[i:i + 3500])


@router.message(Command("movecourse"))
async def cmd_move_course(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) != 3:
        await message.answer(
            "Usage: /movecourse <course_id> <section_id1,section_id2,...>\n"
            "Replaces the course's current section(s) with the ones you list. "
            "Use /listsections to see section IDs."
        )
        return
    course_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    try:
        section_ids = [int(x.strip()) for x in parts[2].split(",")]
    except ValueError:
        await message.answer("⚠️ Section IDs must be numbers, comma-separated.")
        return

    async with async_session() as session:
        course = await session.get(Course, course_id)
        if not course:
            await message.answer("❌ Course ID not found.")
            return
        new_sections = []
        for sid in section_ids:
            sec = await session.get(Section, sid)
            if sec:
                new_sections.append(sec)
        course.sections = new_sections
        await session.commit()
        names = ", ".join(s.name for s in new_sections) or "(none — course is now unlisted)"
        await message.answer(f"📂 {course.name} moved to: {names}")


@router.message(Command("pending"))
async def cmd_pending(message: Message):
    if not admin_only(message):
        return
    async with async_session() as session:
        result = await session.execute(
            select(Order, Course, User)
            .join(Course, Order.course_id == Course.id)
            .join(User, Order.user_id == User.id)
            .where(Order.status == "pending")
            .order_by(Order.created_at)
        )
        rows = result.all()
    if not rows:
        await message.answer("✅ No pending orders right now.")
        return
    lines = ["⏳ <b>Pending Orders</b>\n"]
    for order, course, user in rows:
        lines.append(
            f"#{order.id} — {course.name} — @{user.username or '—'} (ID {uid_tag(user.id)}) — "
            f"{order.created_at.strftime('%d %b, %H:%M')}"
        )
    text = "\n".join(lines)
    for i in range(0, len(text), 3500):
        await message.answer(text[i:i + 3500])


@router.message(Command("userinfo"))
async def cmd_user_info(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer("Usage: /userinfo <user_id>")
        return
    user_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        user = await session.get(User, user_id)
        if not user:
            await message.answer("❌ User not found.")
            return
        courses_result = await session.execute(
            select(Course).join(UserCourse, UserCourse.course_id == Course.id).where(UserCourse.user_id == user_id)
        )
        courses = courses_result.scalars().all()
        orders_result = await session.execute(select(func.count(Order.id)).where(Order.user_id == user_id))
        order_count = orders_result.scalar()

        activity_result = await session.execute(
            select(UserActivity).where(UserActivity.user_id == user_id).order_by(desc(UserActivity.created_at)).limit(8)
        )
        activity_rows = activity_result.scalars().all()

    course_lines = "\n".join(f"• {c.name} (ID {c.id})" for c in courses) or "None yet"
    activity_lines = "\n".join(
        f"• {a.step} ({a.created_at.strftime('%d %b, %H:%M')})" for a in activity_rows
    ) or "No activity logged yet."

    await message.answer(
        f"👤 <b>{user.first_name or '—'}</b> (@{user.username or '—'})\n"
        f"🆔 ID: {uid_tag(user.id)}\n"
        f"📅 Joined: {user.joined_at.strftime('%d %b %Y') if user.joined_at else '—'}\n"
        f"🚫 Banned: {'Yes' if user.is_banned else 'No'}\n"
        f"✅ Backup channel verified: {'Yes' if user.has_joined_backup_channel else 'No'}\n"
        f"🧾 Total orders placed: {order_count}\n\n"
        f"📘 <b>Courses owned:</b>\n{course_lines}\n\n"
        f"🕘 <b>Recent steps:</b>\n{activity_lines}"
    )


@router.message(Command("contacthistory"))
async def cmd_contact_history(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer("Usage: /contacthistory <user_id>")
        return
    user_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        result = await session.execute(
            select(ContactMessage).where(ContactMessage.user_id == user_id).order_by(ContactMessage.created_at)
        )
        rows = result.scalars().all()
    if not rows:
        await message.answer("No contact messages with this user yet.")
        return
    lines = [f"💬 <b>Contact history — {uid_tag(user_id)}</b>\n"]
    for m in rows:
        arrow = "👤→🧑‍🏫" if m.direction == "in" else "🧑‍🏫→👤"
        lines.append(f"{arrow} {m.content} ({m.created_at.strftime('%d %b, %H:%M')})")
    text = "\n".join(lines)
    for i in range(0, len(text), 3500):
        await message.answer(text[i:i + 3500])


@router.message(Command("export"))
async def cmd_export(message: Message):
    if not admin_only(message):
        return
    async with async_session() as session:
        result = await session.execute(select(User))
        users = result.scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "username", "first_name", "joined_at", "is_banned", "backup_channel_verified", "last_seen_at", "bot_blocked", "referred_by"])
    for u in users:
        writer.writerow([u.id, u.username or "", u.first_name or "",
                          u.joined_at.isoformat() if u.joined_at else "", u.is_banned, u.has_joined_backup_channel,
                          u.last_seen_at.isoformat() if u.last_seen_at else "", u.bot_blocked, u.referred_by or ""])

    file_bytes = buf.getvalue().encode("utf-8")
    await message.answer_document(
        BufferedInputFile(file_bytes, filename=f"users_export_{datetime.utcnow().strftime('%Y%m%d_%H%M')}.csv"),
        caption=f"📤 Exported {len(users)} users."
    )


@router.message(Command("topcourses"))
async def cmd_top_courses(message: Message):
    if not admin_only(message):
        return
    async with async_session() as session:
        result = await session.execute(
            select(Course.name, func.count(UserCourse.id).label("cnt"))
            .join(UserCourse, UserCourse.course_id == Course.id)
            .group_by(Course.id, Course.name)
            .order_by(desc("cnt"))
            .limit(10)
        )
        rows = result.all()
    if not rows:
        await message.answer("No course grants yet.")
        return
    lines = ["🏆 <b>Top Courses (by grants)</b>\n"]
    for i, (name, cnt) in enumerate(rows, 1):
        lines.append(f"{i}. {name} — {cnt} students")
    await message.answer("\n".join(lines))


@router.message(Command("findcourse"))
async def cmd_find_course(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Usage: /findcourse <keyword>")
        return
    keyword = parts[1].strip().lower()
    async with async_session() as session:
        result = await session.execute(select(Course))
        all_courses = result.scalars().all()
    matches = [c for c in all_courses if keyword in c.name.lower() or keyword in (c.faculty or "").lower()]
    if not matches:
        await message.answer("No matching courses found.")
        return
    lines = [f"🔎 <b>Matches for '{parts[1].strip()}'</b>\n"]
    for c in matches[:40]:
        tag = f"₹{int(c.price)}" if c.price is not None else "TBD"
        active = "" if c.is_active else " (hidden)"
        sections = ", ".join(s.name for s in c.sections) or "—"
        lines.append(f"{c.id}. {c.name} — {tag}{active}\n   📂 {sections}")
    text = "\n".join(lines)
    for i in range(0, len(text), 3500):
        await message.answer(text[i:i + 3500])


@router.message(Command("courseinfo"))
async def cmd_course_info(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer("Usage: /courseinfo <course_id>")
        return
    course_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        course = await session.get(Course, course_id)
        if not course:
            await message.answer("❌ Course ID not found.")
            return
        owners_result = await session.execute(select(func.count(UserCourse.id)).where(UserCourse.course_id == course_id))
        owner_count = owners_result.scalar()

    tag = f"₹{int(course.price)}" if course.price is not None else "TBD"
    sections = ", ".join(s.name for s in course.sections) or "— (unlisted)"
    await message.answer(
        f"📘 <b>{course.name}</b>\n"
        f"🆔 Course ID: {course.id}\n"
        f"👨‍🏫 Faculty: {course.faculty or '—'}\n"
        f"🌐 Medium: {course.medium or '—'}\n"
        f"📝 Notes: {course.notes or '—'}\n"
        f"💰 Price: {tag}\n"
        f"🔗 Group link: {course.group_link or 'Not set — /setlink'}\n"
        f"🔥 Trending: {'Yes' if course.is_trending else 'No'}\n"
        f"✅ Active: {'Yes' if course.is_active else 'No (hidden)'}\n"
        f"📂 Sections: {sections}\n"
        f"🎓 Students granted: {owner_count}"
    )


# ================= ORDER APPROVE/REJECT =================
# MODIFIED WITH SINGLE-USE INVITE LINK FOR ANTI-PIRACY
@router.callback_query(F.data.startswith("adm_ok:"))
async def cb_approve(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer("Not allowed.", show_alert=True)
        return
    from pay import approve_order
    order_id = int(call.data.split(":", 1)[1])
    ok, why = await approve_order(call.bot, order_id, by="admin")
    if not ok:
        await call.answer("This order has already been processed.", show_alert=True)
        return
    try:
        if call.message.caption:
            await call.message.edit_caption(caption=call.message.caption + "\n\nAPPROVED")
        else:
            await call.message.edit_text(call.message.text + "\n\nAPPROVED")
    except Exception:
        pass
    await call.answer("Approved")


@router.callback_query(F.data.startswith("adm_no:"))
async def cb_reject(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        await call.answer("This is for Professor only.", show_alert=True)
        return
    order_id = int(call.data.split(":", 1)[1])
    async with async_session() as session:
        order = await session.get(Order, order_id)
        if not order or order.status != "pending":
            await call.answer("This order has already been processed.", show_alert=True)
            return
        order.status = "rejected"
        order.decided_at = datetime.utcnow()
        if order.submission_type == "text":
            order.submission_content = "[redacted after rejection]"
        await session.commit()

    if call.message.caption:
        await call.message.edit_caption(caption=call.message.caption + "\n\n❌ REJECTED")
    else:
        await call.message.edit_text(call.message.text + "\n\n❌ REJECTED")

    try:
        await call.bot.send_message(
            order.user_id,
            "The payment could not be verified. Please retry with a valid code or screenshot, "
            "or message the team from the Support section.",
        )
    except Exception:
        pass
    await call.answer("Rejected ❌")


# ================= BROADCAST =================
async def _announce_new_course(message, course) -> None:
    """Students who asked for something like this are told automatically; nobody has to be messaged by hand."""
    try:
        from automation import notify_requesters
        from community import active_chat_ids
        await enqueue_many("group_post", await active_chat_ids(True),
                           payload={"kind": "new_course", "course_id": course.id, "name": course.name,
                                    "price": int(course.price) if course.price is not None else None},
                           dedupe_prefix=f"gp:newcourse:{course.id}")
        sent = await notify_requesters(message.bot, course)
        if sent:
            await message.answer(f"{sent} student(s) who requested a similar course were notified automatically.")
    except Exception:
        pass


BROADCAST_TARGETS = {"all", "users", "groups", "hindi", "english", "prelims", "mains", "statepsc", "net"}


async def _broadcast_user_ids(target: str) -> list[int]:
    if target == "groups":
        return []
    now = datetime.utcnow()
    q = select(User.id).where(User.is_banned.is_(False), User.bot_blocked.is_(False), User.legacy_pending.is_(False))
    if target in ("hindi", "english"):
        q = q.where(User.medium == target)
    elif target in ("prelims", "mains", "statepsc", "net"):
        q = q.where(User.stage == target)
    async with async_session() as session:
        return [r[0] for r in (await session.execute(q)).all()]


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, state: FSMContext, command: CommandObject):
    """/broadcast [users|groups|all|hindi|english|prelims|mains|statepsc|net]
    Send as many messages as you like, then /send. Everything is deleted again after 24 hours."""
    if not admin_only(message):
        return
    target = ((command.args or "users").split() or ["users"])[0].lower()
    if target not in BROADCAST_TARGETS:
        target = "users"
    await state.set_state(AdminBroadcast.waiting_message)
    await state.update_data(target=target, ids=[])
    await message.answer(f"Broadcast to: {target}\nSend your messages one by one (text, photos, files). "
                         "Then /send to dispatch them in order, or /cancel.")


@router.message(AdminBroadcast.waiting_message, Command("cancel"))
async def bc_cancel(message: Message, state: FSMContext):
    if admin_only(message):
        await state.clear()
        await message.answer("Broadcast cancelled.")


@router.message(AdminBroadcast.waiting_message, Command("send"))
async def bc_send(message: Message, state: FSMContext):
    if not admin_only(message):
        return
    data = await state.get_data()
    await state.clear()
    ids, target = data.get("ids", []), data.get("target", "users")
    if not ids:
        return await message.answer("Nothing to send. Start again with /broadcast.")
    users = await _broadcast_user_ids(target)
    groups = await active_chat_ids(only_groups=False) if target in ("all", "groups") else []
    if target == "all":
        users = users or await _broadcast_user_ids("users")
    n_user = n_group = 0
    for i, mid in enumerate(ids):
        payload = {"from_chat": message.chat.id, "message_id": mid}
        n_user = await enqueue_many("copy_dm", users, payload=payload, delay_seconds=i * 3)
        n_group = await enqueue_many("copy_group", groups, payload=payload, delay_seconds=i * 3)
    await message.answer(f"Queued {len(ids)} message(s): {len(users)} students, {len(groups)} groups. "
                         "Each message carries a Start Bot button and is deleted after 24 hours.")
    from audit import record
    await record(f"broadcast target={target} messages={len(ids)} users={len(users)} groups={len(groups)}")


@router.message(AdminBroadcast.waiting_message)
async def bc_collect(message: Message, state: FSMContext):
    if not admin_only(message):
        return
    data = await state.get_data()
    ids = data.get("ids", []) + [message.message_id]
    await state.update_data(ids=ids)
    await message.answer(f"Added ({len(ids)}). Send more, /send to dispatch, /cancel to abort.")


# ================= STATS =================
@router.message(Command("stats"))
async def cmd_stats(message: Message):
    if not admin_only(message):
        return
    since = datetime.utcnow() - timedelta(days=7)
    async with async_session() as session:
        async def count(q):
            return (await session.execute(q)).scalar() or 0
        total_users = await count(select(func.count(User.id)))
        new_week = await count(select(func.count(User.id)).where(User.joined_at >= since))
        active_week = await count(select(func.count(User.id)).where(User.last_seen_at >= since))
        blocked = await count(select(func.count(User.id)).where(User.bot_blocked.is_(True)))
        banned = await count(select(func.count(User.id)).where(User.is_banned.is_(True)))
        courses = await count(select(func.count(Course.id)).where(Course.is_active.is_(True)))
        pending = await count(select(func.count(Order.id)).where(Order.status == "pending"))
        approved = await count(select(func.count(Order.id)).where(Order.status == "approved"))
        rejected = await count(select(func.count(Order.id)).where(Order.status == "rejected"))
        prices = [p for (p,) in (await session.execute(
            select(Course.price).join(UserCourse, UserCourse.course_id == Course.id))).all() if p is not None]
        groups = await count(select(func.count(ConnectedChat.id)).where(ConnectedChat.is_active.is_(True)))
        groups_admin = await count(select(func.count(ConnectedChat.id)).where(
            ConnectedChat.is_active.is_(True), ConnectedChat.is_admin.is_(True)))
        joins = await count(select(func.count(GroupEvent.id)).where(GroupEvent.event == "join", GroupEvent.created_at >= since))
        leaves = await count(select(func.count(GroupEvent.id)).where(GroupEvent.event == "leave", GroupEvent.created_at >= since))
        referrals = await count(select(func.count(Referral.id)))
        streakers = await count(select(func.count(StudyStreak.user_id)).where(StudyStreak.current > 0))
    await message.answer(
        "📊 <b>Bot Stats</b>\n\n"
        f"👥 Users: <b>{total_users}</b> (+{new_week} this week) · active 7d: <b>{active_week}</b>\n"
        f"🚫 Banned: {banned} · 🔕 Blocked bot: {blocked}\n\n"
        f"📘 Active courses: {courses}\n"
        f"⏳ Pending: {pending} · ✅ Approved: {approved} · ❌ Rejected: {rejected}\n"
        f"💰 Revenue estimate: <b>₹{int(sum(float(p) for p in prices))}</b> from {len(prices)} grants\n\n"
        f"📢 Groups: <b>{groups}</b> (bot admin in {groups_admin})\n"
        f"➕ Joins 7d: {joins} · ➖ Leaves 7d: {leaves}\n"
        f"🔥 Active streaks: {streakers} · 🎁 Referrals: {referrals}", parse_mode="HTML")


# ================= BAN / UNBAN =================
@router.message(Command("ban"))
async def cmd_ban(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer("Usage: /ban <user_id>")
        return
    user_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        user = await session.get(User, user_id)
        if not user:
            await message.answer("❌ User not found.")
            return
        user.is_banned = True
        await session.commit()
        forget_ban_cache(user_id)
        await message.answer(f"🚫 User {parts[1]} banned. Groups se hatane ke liye: /removeuser {parts[1]} all ban")


@router.message(Command("unban"))
async def cmd_unban(message: Message):
    if not admin_only(message):
        return
    parts = message.text.split()
    if len(parts) != 2:
        await message.answer("Usage: /unban <user_id>")
        return
    user_id, id_error = _parse_id(parts[1])
    if id_error:
        await message.answer(id_error)
        return
    async with async_session() as session:
        user = await session.get(User, user_id)
        if not user:
            await message.answer("❌ User not found.")
            return
        user.is_banned = False
        await session.commit()
    await message.answer(await admin_unban_user(user_id))


# ================= GROUP MANAGEMENT =================
@router.message(Command("groups"))
async def cmd_groups(message: Message):
    if not admin_only(message):
        return
    async with async_session() as session:
        rows = (await session.execute(select(ConnectedChat).order_by(ConnectedChat.is_active.desc(),
                                                                     ConnectedChat.title))).scalars().all()
    if not rows:
        return await message.answer("Abhi koi group/channel registered nahi hai. Group me koi bhi message aate hi "
                                    "bot use khud register kar lega.")
    lines = [f"📢 <b>Groups & Channels ({sum(1 for r in rows if r.is_active)} active / {len(rows)})</b>\n"
             "<i>🟢 bot admin · 🟡 sirf member · 🔴 inactive</i>\n"]
    for r in rows:
        mark = "🔴" if not r.is_active else ("🟢" if r.is_admin else "🟡")
        lines.append(f"{mark} {esc(r.title or '—')} · <code>{r.id}</code> · {r.type}")
    text = "\n".join(lines)
    for i in range(0, len(text), 3500):
        await message.answer(text[i:i + 3500], parse_mode="HTML")


@router.message(Command("syncgroups"))
async def cmd_syncgroups(message: Message):
    if not admin_only(message):
        return
    status = await message.answer("🔄 Groups verify ho rahe hain...")
    res = await verify_chats(message.bot)
    text = (f"✅ <b>Sync complete</b>\nChecked: {res['checked']}\n"
            f"🟢 Admin: {res['admin']} · 🟡 Member only: {res['member_only']}\n")
    if res["lost_admin"]:
        text += "\n🟡 Admin rights chahiye:\n" + "\n".join(f"• {esc(t)}" for t in res["lost_admin"][:15])
    if res["gone"]:
        text += "\n\n🔴 Bot nikal chuka:\n" + "\n".join(f"• {esc(t)}" for t in res["gone"][:15])
    await status.edit_text(text, parse_mode="HTML")


@router.message(Command("removeuser"))
async def cmd_removeuser(message: Message):
    """/removeuser <user_id> [chat_id|all] [ban] - remove (or ban) a user from one/all groups."""
    if not admin_only(message):
        return
    parts = (message.text or "").split()[1:]
    if not parts:
        return await message.answer(
            "Usage:\n/removeuser &lt;user_id&gt; — saare groups se hatao (wapas aa sakta hai)\n"
            "/removeuser &lt;user_id&gt; &lt;chat_id&gt; — ek group se\n"
            "/removeuser &lt;user_id&gt; all ban — saare groups se permanent ban", parse_mode="HTML")
    user_id, err = _parse_id(parts[0])
    if err:
        return await message.answer(err)
    permanent = "ban" in [p.lower() for p in parts[1:]]
    target = next((p for p in parts[1:] if p.lower() not in ("all", "ban")), None)
    if target:
        chat_id, err = _parse_id(target)
        if err:
            return await message.answer(err)
        chat_ids = [chat_id]
    else:
        chat_ids = await active_chat_ids(only_groups=True)
    if user_id == ADMIN_ID:
        return await message.answer("🙂 Khud ko remove nahi kar sakte.")
    status = await message.answer(f"⏳ {len(chat_ids)} chats me check ho raha hai...")
    done, skipped, failed = await remove_user_from_chats(message.bot, user_id, chat_ids, permanent=permanent)
    text = (f"{'🚫 Ban' if permanent else '👢 Remove'} result for <code>{user_id}</code>\n"
            f"✅ Done: {len(done)} · ➖ Member nahi tha: {len(skipped)} · ❌ Fail: {len(failed)}")
    if failed:
        text += "\n\n" + "\n".join(f"• <code>{cid}</code>: {esc(err)}" for cid, err in failed[:8])
    await status.edit_text(text, parse_mode="HTML")


async def _toggle(message: Message, key: str, label: str):
    parts = (message.text or "").split()
    current = await get_meta(key)
    current_on = True if current is None else current == "on"
    if len(parts) == 2 and parts[1].lower() in ("on", "off"):
        await set_meta(key, parts[1].lower())
        return await message.answer(f"{'🟢' if parts[1].lower() == 'on' else '🔴'} {label}: <b>{parts[1].upper()}</b>",
                                    parse_mode="HTML")
    await message.answer(f"{label}: <b>{'ON' if current_on else 'OFF'}</b>\nBadalne ke liye: {parts[0]} on|off",
                         parse_mode="HTML")


@router.message(Command("relay"))
async def cmd_relay(message: Message):
    if admin_only(message):
        await _toggle(message, "relay_groups", "Group messages ➜ admin relay")


@router.message(Command("groupalerts"))
async def cmd_groupalerts(message: Message):
    if admin_only(message):
        await _toggle(message, "alerts_membership", "Join/Leave alerts")


@router.message(Command("adminhelp"))
async def cmd_admin_help(message: Message):
    if not admin_only(message):
        return
    await message.answer(
        "🛠 <b>Admin Commands</b>\n\n"
        "<b>🟢 Courses</b>\n"
        "/addcourse — step-by-step · /quickadd Name | Faculty | Medium | Notes | Price|TBD | keys\n"
        "/listsectionkeys · /listcourses · /findcourse &lt;kw&gt; · /courseinfo &lt;id&gt;\n"
        "/price &lt;id&gt; &lt;price|TBD&gt; · /removecourse &lt;id&gt; · /setlink &lt;id&gt; &lt;link&gt;\n"
        "/movecourse &lt;id&gt; &lt;section_ids&gt; · /trending_add &lt;id&gt; · /trending_remove &lt;id&gt;\n"
        "/grant &lt;user_id&gt; &lt;course_id&gt; · /createpromo &lt;CODE&gt; &lt;PERCENT&gt;\n\n"
        "<b>🔵 Orders &amp; Users</b>\n"
        "/pending · /userinfo &lt;id&gt; · /contacthistory &lt;id&gt; · /topcourses · /stats · /export · /exportall · /inbox · /admin\n"
        "/ban &lt;id&gt; · /unban &lt;id&gt;\n\n"
        "<b>🟡 Groups (auto-synced)</b>\n"
        "/groups — list · /syncgroups — verify admin status\n"
        "/removeuser &lt;id&gt; [chat_id|all] [ban] — remove/ban from groups\n"
        "/relay on|off — group messages ➜ you · /groupalerts on|off — join/leave alerts\n"
        "/addforall (reply to an ad) — post in all groups (auto-delete 46h)\n\n"
        "<b>🤖 AI, payments &amp; visibility</b>\n"
        "/autopilot on|off — sell and verify without you · /aimode auto|on|off · /away · /online · /aiinfo · /aistyle\n"
        "/bizmode auto|on|off — AI answers people who write to your PERSONAL account (Telegram Business)\n"
        "/autoverify upi|gift on|off · /joingate on|off · /revoke &lt;order_id&gt; · /feed on|verbose|off\n"
        "/aigaps · /funnel · /groupstats · /auditlog\n\n"
        "<b>📚 PYQ (on demand only)</b>\n"
        "/importpyq (upload Zite CSV/JSON) · /pyqquiz [count] [subject] — quiz polls in all groups\n\n"
        "<b>👥 Group tools (also for group admins inside a group)</b>\n"
        "/setrules · /groupfocus · /captcha on|off · /linkpolicy normal|strict · /warn · /clearwarns · /schedule\n\n"
        "<b>📤 Messaging</b>\n"
        "/broadcast — message all users (queued, auto-delete 46h)\n"
        "Reply to a user's message or to a 💬 group relay message — the <i>bot</i> delivers your reply, "
        "your identity stays hidden.\n\n"
        "<b>🤖 Fully automatic</b>\n"
        "7 AM countdown · answer-writing + quiz in groups · streak reminders · win-back · price-drop alerts · "
        "feedback requests · admin digest · stale-order alerts · payment follow-ups · group health",
        parse_mode="HTML",
    )
