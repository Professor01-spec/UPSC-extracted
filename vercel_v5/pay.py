"""Payments: Amazon Pay Gift Card (main, manual review + duplicate guard), UPI screenshots (AI reads,
rules decide), AI-granted discounts with hard caps,
automatic access delivery, join-request gating and /revoke.

The AI never approves anything by itself: it only reads a screenshot. Approvals come from code rules
(exact amount, unique reference, receiver match, fresh timestamp, daily caps)."""
import hashlib
import json
import logging
import math
import re
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery, ChatJoinRequest
from sqlalchemy import func, select, update, delete
from sqlalchemy.dialects.postgresql import insert as pg_insert

import ai
from config import (
    ADMIN_ID, AUTOVERIFY_DAILY_CAP, AUTOVERIFY_MAX_AMOUNT, UPI_EXTRA, UPI_ID, UPI_NAME,
)
from database import (
    Course, Offer, Order, PaymentFingerprint, UserCourse, User, async_session, get_meta, set_meta, log_step,
    ScheduledTask,
)
from rules import OFFER_TTL_HOURS, is_hinglish, max_discount
from security import admin_only
from tgutil import GREEN, BLUE, RED, btn, esc, kb, notify_admin

log = logging.getLogger(__name__)
router = Router(name="pay")


class PayFlow(StatesGroup):
    waiting_upi_shot = State()


# ================================================================== offers (AI discounts)
async def effective_price(user_id: int, course_id: int) -> tuple[float | None, int]:
    """(price after any valid unused offer, rupees off)."""
    async with async_session() as s:
        course = await s.get(Course, course_id)
        if not course or course.price is None:
            return None, 0
        offer = await s.get(Offer, (user_id, course_id))
    price = float(course.price)
    if offer and not offer.used and offer.expires_at > datetime.utcnow():
        return max(price - offer.amount_off, 1.0), offer.amount_off
    return price, 0


async def grant_offer(user_id: int, course_id: int, amount: int) -> tuple[bool, int, str]:
    """Create/raise a discount for this student. Caps are enforced HERE, whatever the AI asked for."""
    async with async_session() as s:
        course = await s.get(Course, course_id)
        if not course or not course.is_active or course.price is None:
            return False, 0, ""
        cap = max_discount(course.price)
        if cap <= 0:
            return False, 0, "No discount is available on this course."
        amount = max(0, min(int(amount), cap))
        if amount <= 0:
            return False, 0, ""
        owned = (await s.execute(select(UserCourse.user_id).where(
            UserCourse.user_id == user_id, UserCourse.course_id == course_id))).first()
        if owned:
            return False, 0, ""
        offer = await s.get(Offer, (user_id, course_id))
        now = datetime.utcnow()
        if offer and offer.used:
            return False, 0, "The discount for this course has already been used."
        if offer and offer.expires_at > now and offer.amount_off >= amount:
            return True, offer.amount_off, ""         # never lower an existing offer, never re-stack
        if offer:
            offer.amount_off = amount
            offer.expires_at = now + timedelta(hours=OFFER_TTL_HOURS)
        else:
            s.add(Offer(user_id=user_id, course_id=course_id, amount_off=amount,
                        expires_at=now + timedelta(hours=OFFER_TTL_HOURS)))
        await s.commit()
    return True, amount, ""


# ================================================================== fingerprints (no reuse of proofs)
def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:40]


async def claim_fingerprint(key: str, order_id: int | None, user_id: int) -> bool:
    """True if new. False if the same code / UTR / screenshot was already used."""
    stmt = pg_insert(PaymentFingerprint).values(key=key[:100], order_id=order_id, user_id=user_id) \
        .on_conflict_do_nothing().returning(PaymentFingerprint.key)
    async with async_session() as s:
        row = (await s.execute(stmt)).first()
        await s.commit()
    return row is not None


# ================================================================== approval + delivery
async def _auto_count_today() -> int:
    since = datetime.utcnow() - timedelta(days=1)
    async with async_session() as s:
        return (await s.execute(select(func.count(Order.id)).where(
            Order.auto_approved.is_(True), Order.decided_at >= since))).scalar_one()


async def approve_order(bot, order_id: int, by: str = "admin", note: str = "") -> tuple[bool, str]:
    """Approve once (idempotent), unlock the course, create the access link and tell the student."""
    async with async_session() as s:
        order = (await s.execute(select(Order).where(Order.id == order_id).with_for_update())).scalar_one_or_none()
        if not order or order.status != "pending":
            return False, "already processed"
        order.status = "approved"
        order.decided_at = datetime.utcnow()
        order.auto_approved = by != "admin"
        if note:
            order.verify_note = (note + " | " + (order.verify_note or ""))[:900]
        if order.submission_type == "text":
            order.submission_content = "[redacted after approval]"   # gift card codes are not kept
        has = (await s.execute(select(UserCourse.user_id).where(
            UserCourse.user_id == order.user_id, UserCourse.course_id == order.course_id))).first()
        if not has:
            s.add(UserCourse(user_id=order.user_id, course_id=order.course_id))
        offer = await s.get(Offer, (order.user_id, order.course_id))
        crs = await s.get(Course, order.course_id)
        paid = order.expected_amount or (int(float(crs.price) - (offer.amount_off if offer and not offer.used else 0))
                                         if crs and crs.price is not None else None)
        await s.execute(update(Offer).where(Offer.user_id == order.user_id, Offer.course_id == order.course_id)
                        .values(used=True))
        await s.execute(delete(ScheduledTask).where(ScheduledTask.task_type == "cart_reminder",
                                                    ScheduledTask.chat_id == order.user_id))
        await s.commit()
        course = await s.get(Course, order.course_id)
        user_id, course_name = order.user_id, course.name

    from scheduler import schedule_task
    for kind, delay in (("onboard", 24 * 3600), ("feedback", 7 * 24 * 3600)):
        await schedule_task("dm", user_id, payload={"kind": kind, "course": course_name, "order_id": order_id},
                            delay_seconds=delay, dedupe_key=f"dm:{kind}:{order_id}")
    await deliver_access(bot, order_id, attempt=0, paid=paid)
    if by != "admin":
        await notify_admin(
            bot, f"Auto-approved ({esc(by)}): order #{order_id}\n{esc(course_name)} · user <code>{user_id}</code>"
                 f"{(chr(10) + esc(note)) if note else ''}", parse_mode="HTML",
            reply_markup=kb([btn("Revoke access", f"rv:{order_id}", style=RED)]))
    return True, "ok"


async def deliver_access(bot, order_id: int, attempt: int = 0, paid: int | None = None) -> None:
    """Receipt + group access link. If Telegram refuses to create the link (bot lacks rights) the student is told the
    link is on its way, the admin is alerted once, and the delivery is retried automatically."""
    async with async_session() as s:
        order = await s.get(Order, order_id)
        if not order or order.status != "approved":
            return
        course = await s.get(Course, order.course_id)
    link = course.group_link
    failed = False
    if link and (link.startswith("-100") or link.startswith("@")):
        gate = (await get_meta("join_gate", "on")) == "on"
        try:
            if gate:   # request-to-join: the bot approves only students who own the course
                invite = await bot.create_chat_invite_link(chat_id=link, creates_join_request=True, name=f"Access_O{order_id}")
            else:
                invite = await bot.create_chat_invite_link(chat_id=link, member_limit=1, name=f"Access_O{order_id}")
            link = invite.invite_link
        except TelegramAPIError as exc:
            failed = True
            log.warning("could not create invite link for course %s: %s", course.id, exc)
    when = (order.decided_at or datetime.utcnow()) + timedelta(hours=5, minutes=30)
    amount = paid if paid is not None else order.expected_amount
    receipt = f"Receipt: order #{order_id}" + (f" · Rs {amount}" if amount else "") + f" · {when:%d %b %Y}"
    if failed:
        text = (f"<b>{esc(course.name)}</b> has been approved.\n{receipt}\n\n"
                "Your group link is being prepared and will arrive here shortly.")
    else:
        text = (f"<b>{esc(course.name)}</b> has been approved.\n{receipt}\n\n"
                + (f"Group access: {link}" if link else "The group link will be added shortly. Check My Courses."))
    try:
        if attempt == 0 or not failed:
            await bot.send_message(order.user_id, text)
    except TelegramAPIError:
        await notify_admin(bot, f"Could not message user <code>{order.user_id}</code> (bot blocked?). "
                                "Course is unlocked.", parse_mode="HTML")
    if failed:
        if attempt == 0:
            await notify_admin(bot, f"Could not create the group link for {esc(course.name)} (order #{order_id}). "
                                    "Check that the bot is an admin there with 'invite users'. Retrying automatically.",
                               parse_mode="HTML")
        if attempt < 3:
            from scheduler import schedule_task
            await schedule_task("access_retry", order.user_id, payload={"order_id": order_id, "attempt": attempt + 1},
                                delay_seconds=600, dedupe_key=f"access_retry:{order_id}:{attempt + 1}")


async def retry_access(bot, order_id: int, attempt: int) -> None:
    await deliver_access(bot, order_id, attempt=attempt)


async def revoke_access(bot, order_id: int) -> str:
    async with async_session() as s:
        order = await s.get(Order, order_id)
        if not order or order.status != "approved":
            return "Order not found or not approved."
        course = await s.get(Course, order.course_id)
        await s.execute(delete(UserCourse).where(UserCourse.user_id == order.user_id,
                                                 UserCourse.course_id == order.course_id))
        order.status = "revoked"
        note = order.verify_note or ""
        await s.commit()
    out = ["Access revoked."]
    link = course.group_link
    if link and (link.startswith("-100") or link.startswith("@")):
        from community import remove_user_from_chats
        try:
            chat = int(link) if link.startswith("-100") else (await bot.get_chat(link)).id
            done, _, failed = await remove_user_from_chats(bot, order.user_id, [chat])
            out.append("Removed from the group." if done else "Not removed from the group (not a member or no rights).")
        except TelegramAPIError as exc:
            out.append(f"Group removal failed: {str(exc)[:60]}")
    return " ".join(out)


# ================================================================== UPI screenshot (AI reads, rules decide)
_UTR = re.compile(r"^\d{12}$")


def decide_upi(fields: dict | None, expected: int, now: datetime, auto_on: bool, auto_today: int) -> tuple[str, list[str]]:
    """-> ('approve' | 'review' | 'reject', reasons). Pure function so it can be unit-tested."""
    notes: list[str] = []
    if not fields or not fields.get("is_payment_screenshot"):
        return "review", ["screenshot could not be read as a UPI payment"]
    status = str(fields.get("status") or "unknown").lower()
    if status == "failed":
        return "reject", ["payment shows as failed"]
    if status != "success":
        notes.append(f"status is '{status}'")
    if fields.get("looks_edited"):
        notes.append("screenshot looks edited")
    try:
        amount = float(fields.get("amount"))
    except (TypeError, ValueError):
        amount = None
    if amount is None or abs(amount - expected) > 0.001:
        notes.append(f"amount {amount} does not match Rs {expected}")
    utr = re.sub(r"\D", "", str(fields.get("utr") or ""))
    if not _UTR.match(utr):
        notes.append("UTR missing or not 12 digits")
    receiver = str(fields.get("receiver") or "").lower()
    handle = UPI_ID.lower().split("@")[0] if UPI_ID else ""
    words = [w for w in re.findall(r"[a-z]{3,}", UPI_NAME.lower())]
    if not receiver or not ((handle and handle in receiver) or any(w in receiver for w in words)):
        notes.append("receiver does not match the configured UPI account")
    try:
        when = datetime.strptime(str(fields.get("datetime")), "%Y-%m-%d %H:%M")
        age = (now + timedelta(hours=5, minutes=30) - when).total_seconds() / 60    # screenshot time is IST
        if age > 25 or age < -5:
            notes.append(f"payment time is {int(age)} min away from now")
    except (TypeError, ValueError):
        notes.append("payment time not readable")
    if expected > AUTOVERIFY_MAX_AMOUNT:
        notes.append("amount above the auto-approval limit")
    if auto_today >= AUTOVERIFY_DAILY_CAP:
        notes.append("daily auto-approval cap reached")
    if not auto_on:
        notes.append("auto-approval is switched off")
    return ("approve" if not notes else "review"), notes


@router.callback_query(F.data.startswith("paym:upi:"))
async def cb_pay_upi(call: CallbackQuery, state: FSMContext):
    if not UPI_ID:
        raise SkipHandler()                  # old flow: contact the team for UPI details
    course_id = int(call.data.split(":")[2])
    price, off = await effective_price(call.from_user.id, course_id)
    async with async_session() as s:
        course = await s.get(Course, course_id)
    if not course or price is None:
        return await call.answer("Price is not set yet. Please contact the team.", show_alert=True)
    amount = int(price) + UPI_EXTRA
    await state.set_state(PayFlow.waiting_upi_shot)
    await state.update_data(course_id=course_id, amount=amount)
    await record_intent(call.from_user.id, course_id, "upi")
    await log_step(call.from_user.id, f"Chose UPI for {course.name}")
    await call.message.edit_text(
        f"<b>UPI payment</b>\n{esc(course.name)}\n\nAmount: <b>Rs {amount}</b> (includes Rs {UPI_EXTRA} UPI charge)\n"
        f"Pay to: <code>{esc(UPI_ID)}</code>{(' (' + esc(UPI_NAME) + ')') if UPI_NAME else ''}\n\n"
        "Pay the exact amount, then send the payment screenshot here within 20 minutes.",
        reply_markup=kb([btn("Cancel", "menu:main", style=RED)]))
    await call.answer()


@router.message(PayFlow.waiting_upi_shot, F.photo)
async def upi_screenshot(message: Message, state: FSMContext):
    data = await state.get_data()
    course_id, amount = data["course_id"], data["amount"]
    uid = message.from_user.id
    bot = message.bot
    hi = is_hinglish(message.caption or "")
    buf = await bot.download(message.photo[-1].file_id)
    raw = buf.read() if buf else b""
    if not raw:
        return await message.answer("Could not read the image. Please send it again.")
    sha = hashlib.sha256(raw).hexdigest()
    async with async_session() as s:
        course = await s.get(Course, course_id)
        order = Order(user_id=uid, course_id=course_id, status="pending", method="upi",
                      submission_type="photo", submission_content=message.photo[-1].file_id, expected_amount=amount)
        s.add(order)
        await s.commit()
        await s.refresh(order)
    oid = order.id
    await state.clear()

    if not await claim_fingerprint(f"img:{sha}", oid, uid):
        await _reject(bot, oid, "This screenshot was already submitted.", uid, flag=True, message=message)
        return

    fields = await ai.read_payment_screenshot(raw)
    utr = re.sub(r"\D", "", str((fields or {}).get("utr") or ""))
    if _UTR.match(utr) and not await claim_fingerprint(f"utr:{utr}", oid, uid):
        await _reject(bot, oid, "This transaction reference was already used.", uid, flag=True, message=message)
        return
    auto_on = (await get_meta("autoverify_upi", "on")) == "on"
    decision, notes = decide_upi(fields, amount, datetime.utcnow(), auto_on, await _auto_count_today())
    summary = json.dumps({k: (fields or {}).get(k) for k in ("status", "amount", "utr", "receiver", "datetime")})
    async with async_session() as s:
        await s.execute(update(Order).where(Order.id == oid).values(verify_note=f"{decision}: {'; '.join(notes)} | {summary}"[:900]))
        await s.commit()
    try:
        await message.delete()                # privacy: the screenshot is removed from the chat right away
    except TelegramAPIError:
        pass

    if decision == "approve":
        await message.answer("Payment verified. Sending your access now." if not hi else "Payment verify ho gaya. Access bheja ja raha hai.")
        await approve_order(bot, oid, by="upi-auto", note=f"UPI Rs {amount} UTR {utr}")
    elif decision == "reject":
        await _reject(bot, oid, "The payment shows as failed. Please retry the payment.", uid)
    else:
        await message.answer("Screenshot received. It is under review and you will get access here once confirmed."
                             if not hi else "Screenshot mil gaya. Review ke baad access yahin mil jayega.")
        text = (f"UPI order #{oid} needs review\n{esc(course.name)} · Rs {amount}\nUser: <code>{uid}</code>\n"
                f"Reasons: {esc('; '.join(notes)[:400])}")
        from keyboards import admin_order_decision_kb
        try:
            await bot.send_photo(ADMIN_ID, message.photo[-1].file_id, caption=text, parse_mode="HTML",
                                 reply_markup=admin_order_decision_kb(oid), protect_content=False)
        except TelegramAPIError:
            await notify_admin(bot, text, parse_mode="HTML", reply_markup=admin_order_decision_kb(oid))


@router.message(PayFlow.waiting_upi_shot)
async def upi_wrong_input(message: Message):
    await message.answer("Please send the payment screenshot as a photo. To stop, tap Cancel in the menu.")


async def _reject(bot, order_id: int, reason: str, user_id: int, flag: bool = False, message: Message | None = None):
    async with async_session() as s:
        await s.execute(update(Order).where(Order.id == order_id, Order.status == "pending")
                        .values(status="rejected", decided_at=datetime.utcnow(), verify_note=reason))
        await s.commit()
    try:
        await bot.send_message(user_id, reason)
    except TelegramAPIError:
        pass
    if message:
        try:
            await message.delete()
        except TelegramAPIError:
            pass
    if flag:
        await notify_admin(bot, f"Possible duplicate/fraud: order #{order_id}, user <code>{user_id}</code>. {esc(reason)}",
                           parse_mode="HTML")


# ================================================================== gift card hook (called by the existing flow)
_GIFT = re.compile(r"^[A-Z0-9]{14,15}$")


async def gift_precheck(bot, order_id: int, tg_user, kind: str, content: str, price) -> str:
    """-> 'duplicate' | 'approve' | 'review'. Codes can't be checked with Amazon, so by default everything
    goes to the admin; only duplicates are rejected automatically. Auto-approval is opt-in."""
    if kind != "text":
        return "review"
    norm = re.sub(r"[^A-Za-z0-9]", "", content or "").upper()
    if not await claim_fingerprint(f"code:{_h(norm)}", order_id, tg_user.id):
        async with async_session() as s:
            await s.execute(update(Order).where(Order.id == order_id).values(
                status="rejected", decided_at=datetime.utcnow(), verify_note="duplicate gift card code",
                submission_content="[duplicate code]"))
            await s.commit()
        await notify_admin(bot, f"Duplicate gift card code blocked: order #{order_id}, user <code>{tg_user.id}</code>",
                           parse_mode="HTML")
        return "duplicate"
    if (await get_meta("autoverify_gift", "off")) != "on":
        return "review"
    amount = int(price or 0)
    async with async_session() as s:
        prior_bad = (await s.execute(select(func.count(Order.id)).where(
            Order.user_id == tg_user.id, Order.status == "rejected"))).scalar_one()
    if (_GIFT.match(norm) and 0 < amount <= AUTOVERIFY_MAX_AMOUNT and prior_bad == 0
            and await _auto_count_today() < AUTOVERIFY_DAILY_CAP):
        return "approve"
    return "review"


# ================================================================== join-request gate + admin tools
@router.chat_join_request()
async def on_join_request(event: ChatJoinRequest):
    chat = event.chat
    async with async_session() as s:
        courses = (await s.execute(select(Course.id).where(
            Course.group_link.in_([str(chat.id), f"@{chat.username}" if chat.username else "-"])))).scalars().all()
        if not courses:
            return                                   # not a course group: leave the request to the admins
        owned = (await s.execute(select(UserCourse.user_id).where(
            UserCourse.user_id == event.from_user.id, UserCourse.course_id.in_(courses)))).first()
    if owned:
        try:
            await event.approve()
        except TelegramAPIError:
            pass
        return
    try:
        await event.decline()
    except TelegramAPIError:
        pass
    who = ""
    if event.invite_link and event.invite_link.name and event.invite_link.name.startswith("Access_O"):
        try:
            oid = int(event.invite_link.name.split("Access_O")[1])
            async with async_session() as s:
                o = await s.get(Order, oid)
            who = f"\nLink belongs to order #{oid} (buyer <code>{o.user_id}</code>)" if o else ""
        except ValueError:
            pass
    await notify_admin(event.bot, f"Join request declined (no purchase): {esc(event.from_user.full_name)} "
                                  f"<code>{event.from_user.id}</code> in {esc(chat.title or str(chat.id))}{who}",
                       parse_mode="HTML")


@router.callback_query(F.data.startswith("rv:"), F.from_user.id == ADMIN_ID)
async def cb_revoke(call: CallbackQuery):
    result = await revoke_access(call.bot, int(call.data.split(":")[1]))
    await call.answer(result[:190], show_alert=True)
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass


@router.message(Command("revoke"), F.chat.type == "private")
@admin_only
async def cmd_revoke(message: Message, command: CommandObject):
    parts = (command.args or "").split()
    if not parts or not parts[0].isdigit():
        return await message.answer("Usage: /revoke <order_id>")
    await message.answer(await revoke_access(message.bot, int(parts[0])))


@router.message(Command("autoverify"), F.chat.type == "private")
@admin_only
async def cmd_autoverify(message: Message, command: CommandObject):
    parts = (command.args or "").lower().split()
    if len(parts) >= 2 and parts[0] in ("upi", "gift") and parts[1] in ("on", "off"):
        if parts[0] == "gift" and parts[1] == "on" and "confirm" not in parts:
            return await message.answer(
                "Gift card auto-approval cannot check whether a code is real or unredeemed. A fake code would unlock a "
                "course. If you accept that risk send: /autoverify gift on confirm")
        await set_meta(f"autoverify_{parts[0]}", parts[1])
    upi = await get_meta("autoverify_upi", "on")
    gift = await get_meta("autoverify_gift", "off")
    await message.answer(
        "<b>Payment verification</b>\n"
        "Main method: Amazon Pay Gift Card (reviewed by you; duplicate codes are blocked)\n"
        f"UPI screenshot auto-approval: <b>{upi.upper()}</b>{'' if UPI_ID else ' (set UPI_ID first)'}\n"
        f"Gift card auto-approval: <b>{gift.upper()}</b>\n"
        f"Auto-approvals in last 24h: {await _auto_count_today()} / {AUTOVERIFY_DAILY_CAP}\n"
        f"Join gate: <b>{(await get_meta('join_gate', 'on')).upper()}</b>\n\n"
        "/autoverify upi on|off · /autoverify gift on|off · /joingate on|off", parse_mode="HTML")


@router.message(Command("joingate"), F.chat.type == "private")
@admin_only
async def cmd_joingate(message: Message, command: CommandObject):
    arg = (command.args or "").strip().lower()
    if arg in ("on", "off"):
        await set_meta("join_gate", arg)
    await message.answer(f"Join gate is {(await get_meta('join_gate', 'on')).upper()}. "
                         "When ON, course group links are request-to-join and only buyers are approved.")


@router.message(Command("autopilot"), F.chat.type == "private")
@admin_only
async def cmd_autopilot(message: Message, command: CommandObject):
    """One switch for 'sell while I am offline': AI always on + UPI auto-approval on."""
    arg = (command.args or "").strip().lower()
    if arg in ("on", "off"):
        await set_meta("ai_mode", "on" if arg == "on" else "auto")
        await set_meta("autoverify_upi", "on" if arg == "on" else "off")
    on = (await get_meta("ai_mode", "auto")) == "on"
    await message.answer(f"Autopilot: <b>{'ON' if on else 'OFF'}</b>\nON = the AI answers every student, "
                         "UPI payments are verified and access is sent without you.\n"
                         "/autopilot on | off", parse_mode="HTML")


@router.callback_query(F.data.startswith("mc:link:"))
async def cb_my_course_link(call: CallbackQuery):
    """Fresh join-request link for a course the student owns (links in chat are deleted after 24h)."""
    cid = int(call.data.split(":")[2])
    async with async_session() as s:
        owned = (await s.execute(select(UserCourse.user_id).where(UserCourse.user_id == call.from_user.id,
                                                                  UserCourse.course_id == cid))).first()
        course = await s.get(Course, cid)
    if not owned or not course:
        return await call.answer("Course not found in your account.", show_alert=True)
    link = course.group_link
    if link and (link.startswith("-100") or link.startswith("@")):
        try:
            link = (await call.bot.create_chat_invite_link(chat_id=link, creates_join_request=True,
                                                           name=f"Access_U{call.from_user.id}_C{cid}")).invite_link
        except TelegramAPIError:
            return await call.answer("Could not create the link. Please contact support.", show_alert=True)
    if not link:
        return await call.answer("No group link is set for this course yet.", show_alert=True)
    await call.message.answer(f"<b>{esc(course.name)}</b>\nGroup access: {link}")
    await call.answer()


async def record_intent(user_id: int, course_id: int, method: str) -> None:
    from database import PayIntent
    async with async_session() as s:
        s.add(PayIntent(user_id=user_id, course_id=course_id, method=method))
        await s.commit()
