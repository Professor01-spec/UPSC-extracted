import json
import logging
import re
from datetime import datetime
from collections import defaultdict

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import CommandStart, CommandObject, Command
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import select

from database import (
    async_session, User, Course, Order, UserCourse, Section, ContactMessage, PromoCode, log_step,
)
from config import BACKUP_CHAT_ID, BACKUP_CHANNEL, BOT_NAME, ADMIN_ID
from database import claim_throttle
from engage import register_referrer, credit_referral, show_streak
from tgutil import notify_admin
from rules import OFFER_TTL_HOURS
from config import UPI_EXTRA as UPI_EXTRA_TXT
from keyboards import (
    main_menu_kb, upsc_subsections_kb, state_psc_kb, section_webapp_kb,
    all_courses_webapp_kb, payment_method_kb, amazon_gift_intro_kb, gift_card_collect_kb,
    upi_contact_kb, admin_order_decision_kb, join_channel_kb,
    help_kb, SECTION_TITLES, get_line, get_welcome_message, BuyFlow,
    prelims_mains_kb, subject_specific_kb, empty_section_kb, optional_subjects_kb,
    ContactFlow, contact_cancel_kb,
)


logger = logging.getLogger(__name__)
router = Router(name="user")
# Private chats only: in groups this router used to answer every message with the menu.
router.message.filter(F.chat.type == "private")

# ================= ZERO-TRUST ANTI-TRACKING & PRIVACY ENFORCER =================
def sanitize_telemetry_payload(text: str) -> str:
    """Zero-Trust Shield: Strips out any potential IP telemetry, tracking parameters, or exposed endpoints."""
    if not text:
        return ""
    # Scrub potential tracking URLs or IP leaking patterns
    clean_text = re.sub(r"https?://[^\s]+", "[SECURE_LINK_MASKED]", text)
    return clean_text

# ================= GLOBAL TRACKERS =================
broadcast_reply_counts = defaultdict(int)

def uid_tag(user_id: int) -> str:
    """User ID wrapped so a single tap copies it in Telegram with zero telemetry footprint."""
    return f"<code>{user_id}</code>"


# ================= CART ABANDONMENT REMINDER TASK =================
async def cart_abandonment_reminder(bot, user_id, course_name):
    """Persist a four-hour cart reminder for the external maintenance worker."""
    from security import schedule_task
    await schedule_task("cart_reminder", chat_id=user_id, payload={"course_name": str(course_name)}, delay_seconds=4 * 3600)
    await schedule_task("cart_reminder", chat_id=user_id, payload={"course_name": str(course_name), "final": True},
                        delay_seconds=24 * 3600)


# ================= START / CHANNEL GATE =================
async def _get_or_create_user(tg_user) -> tuple[User, bool]:
    from sqlalchemy.dialects.postgresql import insert
    from sqlalchemy import update
    from datetime import datetime
    async with async_session.begin() as session:
        profile = dict(username=tg_user.username, first_name=tg_user.first_name,
                       last_seen_at=datetime.utcnow(), legacy_pending=False, bot_blocked=False)
        stmt = insert(User).values(id=tg_user.id, **profile).on_conflict_do_nothing(index_elements=[User.id])
        created = (await session.execute(stmt.returning(User.id))).scalar_one_or_none() is not None
        if not created:
            await session.execute(update(User).where(User.id == tg_user.id).values(**profile))
        return await session.get(User, tg_user.id), created


async def _notify_admin_of_start(bot, tg_user, is_new: bool, user: User):
    if tg_user.id == ADMIN_ID or not is_new:
        return
    status_tag = "🆕 New user"
    text = (
        f"👋 <b>{status_tag} started the bot</b>\n\n"
        f"👤 Name: {tg_user.full_name}\n"
        f"🔗 Username: @{tg_user.username or '—'}\n"
        f"🆔 User ID: {uid_tag(tg_user.id)}\n"
        f"📅 First seen: {user.joined_at.strftime('%d %b %Y, %H:%M UTC') if user.joined_at else '—'}\n"
        f"✅ Backup channel verified: {'Yes' if user.has_joined_backup_channel else 'No'}"
    )
    await notify_admin(bot, text)


async def _is_member_of_backup_channel(bot, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=BACKUP_CHAT_ID, user_id=user_id)
        return member.status in ("member", "administrator", "creator")
    except TelegramForbiddenError:
        logger.error(f"Backup-channel check failed for user {user_id}: bot is not an admin of {BACKUP_CHANNEL}.")
        return False
    except TelegramBadRequest:
        logger.warning(f"Backup-channel check: user {user_id} not found in {BACKUP_CHANNEL}.")
        return False
    except Exception:
        return False


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, state: FSMContext):
    user, is_new = await _get_or_create_user(message.from_user)
    await _notify_admin_of_start(message.bot, message.from_user, is_new, user)
    await log_step(user.id, "Started the bot (/start)")

    # Referral deep link: t.me/<bot>?start=ref_<referrer_id> (only counts for brand-new users)
    if is_new and command.args and command.args.startswith("ref_"):
        try:
            await register_referrer(user.id, int(command.args.split("_", 1)[1]))
        except (ValueError, IndexError):
            pass

    if user.is_banned:
        await message.answer("🚫 You don't have access to this bot. Contact Professor if you have a query.")
        return

    pending_course_id = None
    if command.args and command.args.startswith("buy_"):
        try:
            pending_course_id = int(command.args.split("_", 1)[1])
        except ValueError:
            pending_course_id = None

    if not user.has_joined_backup_channel:
        is_member = await _is_member_of_backup_channel(message.bot, message.from_user.id)
        if not is_member:
            if pending_course_id:
                await state.update_data(pending_course_id=pending_course_id)
            await message.answer(
                f"👋 Welcome to <b>{BOT_NAME}</b>!\n\n"
                "Joining our backup channel is required before you can access the bot — "
                "this is a one-time step.",
                reply_markup=join_channel_kb(BACKUP_CHANNEL),
            )
            return
        async with async_session() as session:
            u = await session.get(User, user.id)
            u.has_joined_backup_channel = True
            await session.commit()
        await credit_referral(message.bot, user.id)
    else:
        await credit_referral(message.bot, user.id)   # idempotent

    if pending_course_id:
        await _show_buy_screen(message, pending_course_id, tg_user=message.from_user)
        return

    welcome = get_welcome_message(message.from_user.first_name)
    await message.answer(
        f"{welcome}\nSelect an option.",
        reply_markup=main_menu_kb(),
    )
    if user.stage is None and not pending_course_id:
        from keyboards import onboarding_stage_kb
        await message.answer("Which exam are you preparing for? This helps us show relevant courses.",
                             reply_markup=onboarding_stage_kb())
    if command.args == "streak":
        await show_streak(message, user.id)
    elif command.args == "pyq":
        from pyq import _home as _pyq_home
        await _pyq_home(message, user.id, edit=False)
    elif command.args == "evaluate":
        from ai_handlers import begin_evaluation
        from mains_bank import question_for_day
        from tgutil import ist_today
        await begin_evaluation(message, state, question_for_day(ist_today()))


@router.callback_query(F.data == "checkjoin")
async def cb_check_join(call: CallbackQuery, state: FSMContext):
    is_member = await _is_member_of_backup_channel(call.bot, call.from_user.id)
    if not is_member:
        await call.answer(
            "We still can't see you in the channel — join, then try again 🙏",
            show_alert=True,
        )
        return
    async with async_session() as session:
        u = await session.get(User, call.from_user.id)
        if u:
            u.has_joined_backup_channel = True
            await session.commit()
    await credit_referral(call.bot, call.from_user.id)

    data = await state.get_data()
    pending_course_id = data.get("pending_course_id")
    if pending_course_id:
        await state.update_data(pending_course_id=None)
        await _show_buy_screen(call.message, pending_course_id, tg_user=call.from_user, edit=True)
        await call.answer()
        return

    welcome = get_welcome_message(call.from_user.first_name)
    await call.message.edit_text(
        f"Verified. {welcome}\nSelect an option.",
        reply_markup=main_menu_kb(),
    )
    await call.answer()


@router.callback_query(F.data.in_(["menu:main", "menu:back"]))
async def cb_back_main(call: CallbackQuery, state: FSMContext):
    await call.message.edit_text(
        f"<b>{BOT_NAME}</b>\nSelect an option.",
        reply_markup=main_menu_kb(),
    )
    await call.answer()


@router.callback_query(F.data == "courses:open")
async def cb_courses(call: CallbackQuery):
    from keyboards import courses_kb
    await call.message.edit_text("<b>Courses</b>\nChoose a category.", reply_markup=courses_kb())
    await call.answer()


# ================= SECTIONS =================
@router.callback_query(F.data == "topsec:upsc")
async def cb_upsc(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened UPSC menu")
    await call.message.edit_text(f"🏛 <b>UPSC</b>\n\nWhich stage do you need?", reply_markup=upsc_subsections_kb())
    await call.answer()


@router.callback_query(F.data == "topsec:state_psc")
async def cb_state_psc(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened All State PSC menu")
    await call.message.edit_text(f"🏢 <b>All State PSC</b>\n\nChoose your state:", reply_markup=state_psc_kb())
    await call.answer()


@router.callback_query(F.data == "topsec:prelims_mains")
async def cb_prelims_mains(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened Prelims & Mains Specific Batch menu")
    await call.message.edit_text(
        f"♛ <b>Prelims & Mains Specific Batch</b>\n\nWhich stage do you need?",
        reply_markup=prelims_mains_kb(),
    )
    await call.answer()


@router.callback_query(F.data == "topsec:subject_specific")
async def cb_subject_specific(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened Subject Specific Batch menu")
    await call.message.edit_text(
        f"🧑‍🏫 <b>Subject Specific Batch</b>\n\nChoose a subject:",
        reply_markup=subject_specific_kb(),
    )
    await call.answer()


@router.callback_query(F.data == "upscopt:open")
async def cb_upsc_optional_picker(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened UPSC Optional picker")
    await call.message.edit_text(
        f"📗 <b>UPSC Optional Subjects</b>\n\nChoose your optional:",
        reply_markup=optional_subjects_kb(),
    )
    await call.answer()


async def _section_course_count(key: str) -> int:
    async with async_session() as session:
        result = await session.execute(select(Section).where(Section.key == key))
        section = result.scalar_one_or_none()
        if not section:
            return 0
        return len([c for c in section.courses if c.is_active])


@router.callback_query(F.data.startswith("sec:"))
async def cb_leaf_section(call: CallbackQuery):
    key = call.data.split(":", 1)[1]
    title = SECTION_TITLES.get(key, key.title())
    await log_step(call.from_user.id, f"Opened section: {title}")

    count = await _section_course_count(key)
    if count == 0:
        await call.message.edit_text(
            f"📂 <b>{title}</b>\n\n"
            "Abhi is category me koi course listed nahi hai. Aapki specific demand ke liye "
            "Professor ko seedha message kar sakte ho 👇",
            reply_markup=empty_section_kb(),
        )
        await call.answer()
        return

    await call.message.edit_text(
        f"📂 <b>{title}</b>\n\nFull course catalog is in the Mini App 👇",
        reply_markup=section_webapp_kb(key, title),
    )
    await call.answer()


# ================= SEARCH ALL COURSES =================
@router.callback_query(F.data == "allcourses:open")
async def cb_all_courses(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened Search All Courses")
    await call.message.edit_text(
        f"🔍 <b>Search All Courses</b>\n\n"
        "Browse and search across every section — foundation, mains, optionals, "
        "state PSCs, NET/JRF, and combo deals — in one place 👇",
        reply_markup=all_courses_webapp_kb(),
    )
    await call.answer()


# ================= TRENDING =================
async def _trending_kb() -> InlineKeyboardMarkup:
    async with async_session() as session:
        result = await session.execute(select(Course).where(Course.is_trending == True, Course.is_active == True))  # noqa: E712
        courses = result.scalars().all()
    rows = []
    for c in courses:
        price_tag = f"₹{int(c.price)}" if c.price is not None else "Price TBD"
        rows.append([InlineKeyboardButton(text=f"🔥 {c.name} — {price_tag}", callback_data=f"buy:{c.id}")])
    rows.append([InlineKeyboardButton(text="⬅ Back", callback_data="menu:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

TRENDING_TEXT = "🔥 <b>Trending Courses</b>\n\n{line}\n\nThe courses in highest demand right now — buy directly from here."

@router.message(Command("trending"))
async def cmd_trending(message: Message):
    await message.answer(TRENDING_TEXT.format(line=get_line()), reply_markup=await _trending_kb())

@router.callback_query(F.data == "trending:open")
async def cb_trending(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened Trending Courses")
    await call.message.edit_text(TRENDING_TEXT.format(line=get_line()), reply_markup=await _trending_kb())
    await call.answer()


# ================= BUY FLOW & FLASH SALES (PROMO) =================
def _course_detail_text(course: Course) -> str:
    price_tag = f"₹{int(course.price)}" if course.price is not None else "Price on request — Professor will confirm with you"
    return (
        f"📘 <b>{course.name}</b>\n"
        f"🆔 Course ID: {course.id}\n"
        f"👨‍🏫 Faculty: {course.faculty or '—'}\n"
        f"🌐 Medium: {course.medium or '—'}\n"
        f"📝 Notes: {course.notes or '—'}\n"
        f"💰 {price_tag}\n♾️ Validity: Lifetime\n\n"
        "Choose a payment method below 👇"
    )


async def _notify_admin_buy_intent(bot, tg_user, course: Course):
    if tg_user.id == ADMIN_ID:
        return
    if not await claim_throttle(f"buy:{tg_user.id}:{course.id}", 86400):
        return
    price_tag = f"₹{int(course.price)}" if course.price is not None else "TBD"
    text = (
        "👀 <b>Buy intent</b> — user opened the payment screen\n\n"
        f"👤 Name: {tg_user.full_name}\n"
        f"🔗 Username: @{tg_user.username or '—'}\n"
        f"🆔 User ID: {uid_tag(tg_user.id)}\n"
        f"📘 Course: {course.name}\n"
        f"🆔 Course ID: {course.id}\n"
        f"💰 Price: {price_tag}"
    )
    await notify_admin(bot, text)


async def _show_buy_screen(message: Message, course_id: int, tg_user=None, edit: bool = False):
    tg_user = tg_user or message.from_user
    async with async_session() as session:
        course = await session.get(Course, course_id)
    if not course or not course.is_active:
        target = message.edit_text if edit else message.answer
        await target("This course isn't available right now — please pick another from the menu.", reply_markup=main_menu_kb())
        return
    await log_step(tg_user.id, f"Viewed buy screen: {course.name}")
    try:   # remembered so price-drop alerts can reach interested students
        from sqlalchemy.dialects.postgresql import insert as _pg_insert
        from database import CourseInterest
        async with async_session() as session:
            await session.execute(_pg_insert(CourseInterest).values(user_id=tg_user.id, course_id=course.id)
                                  .on_conflict_do_update(index_elements=[CourseInterest.user_id, CourseInterest.course_id],
                                                         set_={"created_at": datetime.utcnow()}))
            await session.commit()
    except Exception:
        logger.exception("could not record course interest")
    await _notify_admin_buy_intent(message.bot, tg_user, course)
    text, kb = _course_detail_text(course), payment_method_kb(course.id)
    from pay import effective_price
    eff, off = await effective_price(tg_user.id, course.id)
    if off:
        text += f"\n\nYour offer: Rs {off} off. Pay Rs {int(eff)} (valid {OFFER_TTL_HOURS}h)."
    if edit:
        await message.edit_text(text, reply_markup=kb)
    else:
        await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(call: CallbackQuery):
    course_id = int(call.data.split(":", 1)[1])
    await _show_buy_screen(call.message, course_id, tg_user=call.from_user, edit=True)
    await call.answer()


@router.callback_query(F.data.startswith("paym:upi:"))
async def cb_pay_upi(call: CallbackQuery):
    course_id = int(call.data.split(":", 2)[2])
    await log_step(call.from_user.id, f"Chose UPI payment for course_id={course_id}")
    await call.message.edit_text(
        "💳 <b>UPI Payment</b>\n\n"
        f"UPI payments are handled by the team (Rs {UPI_EXTRA_TXT} extra charge applies).\n"
        f"Tap below to message Professor and share which course (ID {course_id}) you want — "
        "they'll share UPI details and confirm the amount.",
        reply_markup=upi_contact_kb(),
    )
    await call.answer()


@router.callback_query(F.data.startswith("paym:amazon:"))
async def cb_pay_amazon(call: CallbackQuery):
    course_id = int(call.data.split(":", 2)[2])
    async with async_session() as session:
        course = await session.get(Course, course_id)
    if not course:
        await call.answer("This course isn't available right now.", show_alert=True)
        return
    await log_step(call.from_user.id, f"Chose Amazon Pay Gift Card for course_id={course_id}")
    from pay import record_intent
    await record_intent(call.from_user.id, course_id, "gift")
    from pay import effective_price
    eff, off = await effective_price(call.from_user.id, course.id)
    price_tag = f"₹{int(eff)}" if eff is not None else "to be confirmed by the team"
    await call.message.edit_text(
        f"<b>Amazon Pay Gift Card</b>\n{course.name}\nAmount: {price_tag}{' (offer applied)' if off else ''}\n\n"
        "Buy a gift card of this exact amount in any UPI app (see the how-to button), then send the code here.",
        reply_markup=amazon_gift_intro_kb(course_id),
    )
    await call.answer()


@router.callback_query(F.data.startswith("sendgc:"))
async def cb_send_gift_card(call: CallbackQuery, state: FSMContext):
    course_id = int(call.data.split(":", 1)[1])
    async with async_session() as session:
        course = await session.get(Course, course_id)
    if not course:
        await call.answer("This course isn't available right now.", show_alert=True)
        return
        
    from pay import effective_price
    eff, off = await effective_price(call.from_user.id, course.id)
    await state.set_state(BuyFlow.waiting_for_gift_card)
    await state.update_data(
        course_id=course_id, 
        order_id=None, 
        msg_count=0, 
        attempt=0, 
        price=float(eff) if eff else 0,
        original_price=float(eff) if eff else 0,
    )
    await log_step(call.from_user.id, f"Started gift card submission for course_id={course_id}")
    
    await cart_abandonment_reminder(call.bot, call.from_user.id, course.name)

    price_tag = f"₹{int(eff)}" if eff is not None else "to be confirmed by the team"
    await call.message.edit_text(
        f"<b>Payment for:</b> {course.name}\nAmount: {price_tag}\n\n"
        "Send the gift card code (or a photo of it). Up to 3 messages.\n"
        "Promo code: <code>/applypromo CODE</code>\n\n"
        "Access is sent here once the payment is confirmed.",
        reply_markup=gift_card_collect_kb(),
    )
    await call.answer()

@router.message(Command("applypromo"))
async def cmd_apply_promo(message: Message, state: FSMContext):
    data = await state.get_data()
    if not data or not data.get("price"):
        return await message.answer("⚠️ Promo codes can only be applied on the payment screen.")
    parts = (message.text or "").split()
    if len(parts) != 2:
        return await message.answer("Usage: /applypromo <CODE>")
    code = parts[1].strip().upper()
    async with async_session() as session:
        promo = await session.get(PromoCode, code)
        discount = promo.discount if promo and promo.is_active else None
        if promo and promo.owner_id and promo.owner_id != message.from_user.id:
            discount = None   # reward codes belong to one user
        if promo and promo.uses_left is not None and promo.uses_left <= 0:
            discount = None
    if discount is None or not 1 <= discount <= 90:
        return await message.answer("❌ Invalid or expired promo code.")
    original = float(data.get("original_price", data["price"]))
    new_price = original - (original * discount / 100)
    await state.update_data(price=new_price, promo_code=code, original_price=original)
    await message.answer(f"🎉 <b>Promo Applied!</b> You got {discount}% off.\nNew price to pay: <b>₹{int(new_price)}</b>", parse_mode="HTML")

MAX_GIFT_CARD_MESSAGES = 3

# ==============================================================================
# 💳 WORLD-LEVEL PAYMENT & GIFT CARD PROOF HANDLER (ANTI-TRACKING HARDENED)
# ==============================================================================

@router.message(BuyFlow.waiting_for_gift_card, F.photo | F.text | F.document)
async def receive_gift_card_proof(message: Message, state: FSMContext):
    data = await state.get_data()
    course_id = data["course_id"]
    order_id = data.get("order_id")
    msg_count = data.get("msg_count", 0)
    attempt = data.get("attempt", 0) + 1
    
    if attempt > 4:
        await state.clear()
        return await message.answer(
            "❌ <b>Session Cancelled:</b> Aapne 4 invalid attempts kiye hain. "
            "Kripya menu se phir se course select karein aur valid payment proof bhejein.", 
            parse_mode="HTML"
        )
        
    await state.update_data(attempt=attempt)

    code_text = ""
    kind, content = "", ""
    payment_mode_tag = "UNKNOWN"

    if message.photo:
        kind, content = "photo", message.photo[-1].file_id
        payment_mode_tag = "PHOTO_PROOF"
        code_text = ""
    
    elif message.document:
        kind, content = "document", message.document.file_id
        payment_mode_tag = "DOCUMENT_VOUCHER"
    else:
        kind, content = "text", message.text
        code_text = message.text
        payment_mode_tag = "TEXT_CODE"
        
        # 🛡️ Enterprise-Grade Flexible Alphanumeric Validation: Strips hyphens, spaces, and special symbols; validates clean length between 10 and 18
        alphanumeric_only = re.sub(r"[^A-Za-z0-9]", "", code_text)
        
        if not (10 <= len(alphanumeric_only) <= 18):
            remaining_attempts = 4 - attempt
            
            # Professional Copy-Pasteable Telemetry Report Dispatched to Admin Endpoint
            try:
                admin_telemetry_report = (
                    f"⚠️ <b>[SECURITY AUDIT] Invalid Code Format Blocked</b>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤 <b>User Name:</b> {message.from_user.full_name}\n"
                    f"🔗 <b>Username:</b> @{message.from_user.username or '—'}\n"
                    f"🆔 <b>User ID:</b> {uid_tag(message.from_user.id)}\n"
                    f"🔄 <b>Attempt Tracker:</b> <code>{attempt}/4</code>\n"
                    f"📊 <b>Extracted Alphanumeric Length:</b> <code>{len(alphanumeric_only)}</code> (Criteria: 10-18)\n"
                    f"📋 <b>Raw Submitted Code / Text:</b>\n"
                    f"<code>{sanitize_telemetry_payload(code_text)}</code>\n"
                    f"━━━━━━━━━━━━━━━━━━━━━━━━━━━"
                )
                await message.bot.send_message(
                    ADMIN_ID, 
                    admin_telemetry_report, 
                    parse_mode="HTML"
                )
            except Exception:
                logger.exception("Failed to dispatch professional validation audit to admin endpoint")

            await message.answer(
                f"⚠️ <b>Invalid Code Format!</b>\n"
                f"Gift card code valid alphanumeric (10 se 18 characters) hona chahiye (dashes, spaces aur special symbols count nahi hote).\n"
                f"(Attempt {attempt}/4 — {remaining_attempts} attempts left)",
                parse_mode="HTML"
            )
            return
                        
    async with async_session() as session:
        course = await session.get(Course, course_id)
        if order_id is None:
            order = Order(
                user_id=message.from_user.id, 
                course_id=course_id, 
                submission_type=kind,
                submission_content=str(content), 
                status="pending"
            )
            session.add(order)
            # A paying customer must not get "you selected this course" reminders any more.
            from database import ScheduledTask
            from sqlalchemy import delete as _delete
            await session.execute(_delete(ScheduledTask).where(
                ScheduledTask.task_type == "cart_reminder", ScheduledTask.chat_id == message.from_user.id))
            promo_used = data.get("promo_code")
            if promo_used:
                promo = await session.get(PromoCode, promo_used)
                if promo and promo.uses_left is not None and promo.uses_left > 0:
                    promo.uses_left -= 1          # single-use reward codes are consumed here
            await session.commit()
            await session.refresh(order)
            order_id = order.id

    msg_count += 1
    await state.update_data(order_id=order_id, msg_count=msg_count)
    await log_step(message.from_user.id, f"Submitted payment proof #{msg_count} for order #{order_id} ({course.name})")

    price_to_show = f"₹{int(data.get('price', course.price))}" if course.price is not None else "TBD"
    verdict = "review"
    if msg_count == 1:
        from pay import gift_precheck
        verdict = await gift_precheck(message.bot, order_id, message.from_user, kind, content, data.get("price"))
        if verdict == "duplicate":
            await state.clear()
            return await message.answer("This code has already been submitted. Please use a different gift card.",
                                        reply_markup=main_menu_kb())

    mode_badge = "🖼️ Screenshot (manual review)" if payment_mode_tag == "PHOTO_PROOF" else ("🎁 Gift Card Code" if payment_mode_tag == "TEXT_CODE" else "📄 Document (manual review)")

    if msg_count == 1:
        admin_caption = (
            "🔔 <b>New Order — Manual Review Required</b>\n\n"
            f"🧾 Order ID: #{order_id}\n"
            f"👤 Name: {message.from_user.full_name}\n"
            f"🔗 Username: @{message.from_user.username or '—'}\n"
            f"🆔 User ID: {uid_tag(message.from_user.id)}\n"
            f"📘 Course: {course.name}\n"
            f"🆔 Course ID: {course.id}\n"
            f"💰 Final Price: {price_to_show}\n"
            f"💳 Payment Mode: <b>{mode_badge}</b>\n"
            f"📎 Message 1/{MAX_GIFT_CARD_MESSAGES}"
        )
        if code_text and kind != "document":
            admin_caption += f"\n\n📋 Submitted Code: <code>{sanitize_telemetry_payload(code_text)}</code>"

        kb = admin_order_decision_kb(order_id)
    else:
        admin_caption = (
            f"📎 <b>Additional proof for Order #{order_id}</b> "
            f"(message {msg_count}/{MAX_GIFT_CARD_MESSAGES}) — {course.name} — {uid_tag(message.from_user.id)}"
        )
        kb = None

    try:
        if kind == "text":
            admin_caption += f"\n\n🎁 Content:\n<code>{sanitize_telemetry_payload(content)}</code>"
            await message.bot.send_message(ADMIN_ID, admin_caption, reply_markup=kb, parse_mode="HTML")
        elif kind == "photo":
            await message.bot.send_photo(ADMIN_ID, photo=content, caption=admin_caption, reply_markup=kb, parse_mode="HTML")
        else:
            await message.bot.send_document(ADMIN_ID, document=content, caption=admin_caption, reply_markup=kb, parse_mode="HTML")
    except Exception:
        logger.exception("Failed to forward payment proof to admin")

    if verdict == "approve":
        from pay import approve_order
        await state.clear()
        await message.answer("Payment accepted. Sending your access now.")
        await approve_order(message.bot, order_id, by="gift-auto",
                            note="gift card accepted by opt-in auto mode (code NOT verified with Amazon)")
        return

    if msg_count >= MAX_GIFT_CARD_MESSAGES:
        await state.clear()
        await message.answer(
            "✅ All submissions received and forwarded for manual review.\n"
            "Approve hote hi course aapke 'My Courses' section mein show hone lagega 🎉",
            reply_markup=main_menu_kb(),
        )
    else:
        remaining = MAX_GIFT_CARD_MESSAGES - msg_count
        await message.answer(
            f"✅ Received (message {msg_count}/{MAX_GIFT_CARD_MESSAGES}). "
            f"Proof manual review ke liye pending hai. Aap {remaining} messages aur bhej sakte hain, ya niche 'Done' tap karein.",
            reply_markup=gift_card_collect_kb(),
        )
        


@router.callback_query(F.data == "gcdone")
async def cb_gift_card_done(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data.get("order_id"):
        await call.answer("Send at least one message (photo/code) first.", show_alert=True)
        return
    await state.clear()
    await call.message.edit_text(
        "✅ Got it — everything's been sent to Professor for verification.\n"
        "You'll get a notification once it's approved, and the course will appear under 'My Courses' 🎉",
        reply_markup=main_menu_kb(),
    )
    await call.answer()


# ================= MINI APP -> BUY BRIDGE =================
@router.message(F.web_app_data)
async def handle_webapp_data(message: Message):
    try:
        data = json.loads(message.web_app_data.data)
    except (json.JSONDecodeError, AttributeError):
        return
    if data.get("action") != "buy":
        return
    await _show_buy_screen(message, data.get("course_id"))


# ================= MY COURSES =================
@router.callback_query(F.data == "mycourses:open")
async def cb_my_courses(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened My Courses")
    async with async_session() as session:
        result = await session.execute(
            select(UserCourse, Course).join(Course, UserCourse.course_id == Course.id)
            .where(UserCourse.user_id == call.from_user.id)
        )
        rows = result.all()

    if not rows:
        await call.message.edit_text(
            "<b>My Courses</b>\nNo course yet. Purchased courses appear here once the payment is confirmed.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅ Back", callback_data="menu:main")]]),
        )
        await call.answer()
        return

    kb_rows = []
    for _uc, course in rows:
        if course.group_link and course.group_link.startswith("http"):
            kb_rows.append([InlineKeyboardButton(text=f"📂 {course.name}", url=course.group_link)])
        elif course.group_link:
            kb_rows.append([InlineKeyboardButton(text=f"📂 {course.name}", callback_data=f"mc:link:{course.id}")])
        else:
            kb_rows.append([InlineKeyboardButton(text=f"⏳ {course.name} (link pending)", callback_data="noop")])
    kb_rows.append([InlineKeyboardButton(text="⬅ Back", callback_data="menu:main")])

    await call.message.edit_text("<b>My Courses</b>\nTap a course to get its group access link:",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))
    await call.answer()


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery):
    await call.answer("Professor will add the group link shortly.", show_alert=True)


# ================= HELP / FAQ =================
HELP_TEXT = (
    "🆘 <b>Help</b>\n\nFor any course, payment, or access issue, message Professor from here — "
    "tap the button below 👇"
)

FAQ_TEXT = (
    "❓ <b>Frequently Asked Questions</b>\n\n"
    "<b>How do I pay?</b>\nOnly Amazon Pay Gift Cards are accepted. Tap 'How to buy an Amazon Gift Card?' "
    "on any course's payment screen for instructions.\n\n"
    "<b>How long until my course is approved?</b>\nOrders are reviewed by Professor personally — "
    "you'll get a notification the moment it's approved or if something needs to be resent.\n\n"
    "<b>Is access lifetime?</b>\nYes — every course listed has lifetime validity and free updates when the source material updates.\n\n"
    "<b>A course shows 'Coming Soon' / no price — can I still get it?</b>\nMessage Professor via Help; "
    "pricing for that course hasn't been finalized yet.\n\n"
    "<b>I joined the backup channel but the bot still asks me to join.</b>\nTap 'I've Joined — Continue' again. "
    "If it persists, message Professor — occasionally Telegram takes a minute to reflect a new channel join."
)


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP_TEXT, reply_markup=help_kb())


@router.callback_query(F.data == "help:open")
async def cb_help(call: CallbackQuery):
    await log_step(call.from_user.id, "Opened Help")
    await call.message.edit_text(HELP_TEXT, reply_markup=help_kb())
    await call.answer()


@router.message(Command("faq"))
async def cmd_faq(message: Message):
    await message.answer(FAQ_TEXT, reply_markup=help_kb())


@router.callback_query(F.data == "faq:open")
async def cb_faq(call: CallbackQuery):
    await call.message.edit_text(FAQ_TEXT, reply_markup=help_kb())
    await call.answer()


# ================= CONTACT PROFESSOR =================
@router.callback_query(F.data == "contact:open")
async def cb_contact_open(call: CallbackQuery, state: FSMContext):
    if call.from_user.id == ADMIN_ID:
        await call.answer("Professor can't message themselves here 🙂", show_alert=True)
        return
    await state.set_state(ContactFlow.waiting_for_message)
    await log_step(call.from_user.id, "Started Contact Professor flow")
    await call.message.edit_text(
        "💬 <b>Contact Professor</b>\n\n"
        "Apna sawaal ya demand yahin type karke bhejo (text/photo/document) — "
        "seedha Professor ko pahunchega aur wahi is chat me reply karenge. "
        "Aapki pehchaan sirf support ke liye use hoti hai.",
        reply_markup=contact_cancel_kb(),
    )
    await call.answer()


@router.message(Command("contact"))
async def cmd_contact(message: Message, state: FSMContext):
    if message.from_user.id == ADMIN_ID:
        return
    await state.set_state(ContactFlow.waiting_for_message)
    await message.answer(
        "💬 <b>Contact Professor</b>\n\nApna sawaal yahin likho — seedha Professor tak pahunchega.",
        reply_markup=contact_cancel_kb(),
    )


@router.message(ContactFlow.waiting_for_message)
async def receive_contact_message(message: Message, state: FSMContext):
    await state.clear()
    tg_user = message.from_user

    async with async_session() as session:
        session.add(ContactMessage(user_id=tg_user.id, direction="in", content=sanitize_telemetry_payload(message.text or message.caption or "[media]")))
        await session.commit()
    await log_step(tg_user.id, "Sent a Contact Professor message")

    header = (
        "📩 <b>New message via Contact Professor</b>\n\n"
        f"👤 Name: {tg_user.full_name}\n"
        f"🔗 Username: @{tg_user.username or '—'}\n"
        f"🆔 User ID: {uid_tag(tg_user.id)}\n\n"
        "↩️ <i>Reply directly to this message in Telegram to answer — it'll be delivered to the user automatically.</i>"
    )
    try:
        if message.text:
            await message.bot.send_message(ADMIN_ID, header + f"\n\n💬 {sanitize_telemetry_payload(message.text)}")
        else:
            await message.copy_to(chat_id=ADMIN_ID, caption=header + (f"\n\n💬 {sanitize_telemetry_payload(message.caption)}" if message.caption else ""))
    except Exception:
        logger.exception("Failed to forward contact message to admin")

    text_in = (message.text or "").strip()
    use_ai = False
    try:
        import ai
        use_ai = bool(text_in) and await ai.admin_offline() and (ai.ai_available() or ai.faq_fallback(text_in) is not None)
    except Exception:
        logger.exception("AI availability check failed")
    await message.answer("✅ Aapka message Professor ko bhej diya gaya hai. " +
                         ("Wo online aate hi khud reply karenge. Tab tak main madad karta hoon 🙂" if use_ai
                          else "Jaldi hi reply milega."))
    if use_ai:
        try:
            await ai.respond(message.bot, message.chat.id, tg_user, text_in, via="contact")
        except Exception:
            logger.exception("AI reply in contact flow failed")


# ================= ADMIN REPLY ROUTING =================
@router.message(F.reply_to_message, F.from_user.id == ADMIN_ID)
async def admin_reply_to_user(message: Message):
    source_text = message.reply_to_message.text or message.reply_to_message.caption or ""
    match = re.search(r"User ID:\s*(?:<code>)?(\d+)", source_text)
    if not match:
        return 
    target_user_id = int(match.group(1))

    async with async_session() as session:
        session.add(ContactMessage(user_id=target_user_id, direction="out", content=sanitize_telemetry_payload(message.text or message.caption or "[media]")))
        await session.commit()

    try:
        from database import get_meta as _gm
        biz = await _gm(f"biz_user:{target_user_id}")
        if biz:        # the student wrote to the admin's personal account: answer there
            if not message.text:
                return await message.reply("Only text replies can be sent into a personal chat from here.")
            await message.bot.send_message(target_user_id, message.text, business_connection_id=biz)
        elif message.text:
            await message.bot.send_message(target_user_id, message.text)
        else:
            await message.copy_to(chat_id=target_user_id)
        import time as _time
        from database import set_meta as _set_meta
        await _set_meta(f"adm_reply:{target_user_id}", str(_time.time()))
        await message.reply("Reply sent.")
    except TelegramForbiddenError:
        await message.reply("⚠️ Couldn't deliver — user has blocked the bot.")
    except Exception:
        logger.exception("Failed to deliver admin reply to user")
        await message.reply("⚠️ Couldn't deliver the reply — something went wrong.")


@router.message(Command("myid"))
async def cmd_my_id(message: Message):
    await message.answer(f"🆔 Your Telegram ID: {uid_tag(message.from_user.id)}", protect_content=False)


@router.message()
async def fallback(message: Message):
    user_id = message.from_user.id
    user_text = message.text or message.caption or ""
    if message.reply_to_message and message.reply_to_message.from_user and message.reply_to_message.from_user.id == message.bot.id:
        broadcast_reply_counts[user_id] += 1
        if broadcast_reply_counts[user_id] > 5:
            await message.answer("⚠️ Reply limit reach ho gayi hai. Professor se baat karne ke liye /contact use karein.")
            return
        content = sanitize_telemetry_payload(user_text) or "[Media]"
        try:
            await message.bot.send_message(ADMIN_ID,
                f"📩 <b>User Reply Received</b>\n👤 User ID: {uid_tag(user_id)}\n\n💬 Content:\n<code>{content}</code>",
                parse_mode="HTML")
            await message.answer("✅ Aapka message Professor ko bhej diya gaya hai. Jaldi hi reply milega.")
        except Exception:
            logger.exception("Failed to deliver broadcast reply to admin")
        return
    await message.answer(f"{get_line()}\n\nUse the menu below to choose a section 👇", reply_markup=main_menu_kb())
