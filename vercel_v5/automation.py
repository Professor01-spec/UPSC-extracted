"""Background automations (nobody has to type a command): abandoned-cart offers written by the AI,
payment-status reassurance, unfinished-test and practice nudges, offer-expiry reminders, new-course
alerts for people who asked for it, unanswered-handoff follow-up for the admin, and health alerts.
`tick()` is called by the background worker; every step is throttled across serverless instances."""
import json
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select

import ai
from config import ADMIN_ID
from database import (
    AiMessage, Course, CourseInterest, CourseRequest, Offer, Order, PyqQuestion, User,
    UserCourse, async_session, claim_throttle, get_meta, set_meta,
)
from rules import is_hinglish, max_discount
from scheduler import enqueue_personal
from tgutil import GREEN, BLUE, btn, esc, kb, notify_admin

log = logging.getLogger(__name__)


def _ok_user():
    return (User.is_banned.is_(False), User.bot_blocked.is_(False), User.has_joined_backup_channel.is_(True))


# ------------------------------------------------------------------ abandoned cart -> AI nudge + offer
async def _nudge_text(course_name: str, price: int, off: int, hindi: bool) -> str:
    final = price - off
    fallback = (f"Aapne {course_name} dekha tha. " + (f"Aaj ke liye Rs {off} ki chhoot hai, Rs {final} me mil jayega." if off
                else f"Rs {price} me available hai.") if hindi else
                f"You viewed {course_name}. " + (f"A Rs {off} discount is available for you now: Rs {final}." if off
                else f"It is available for Rs {price}."))
    if not ai.ai_available():
        return fallback
    system = ("Write ONE short purchase reminder (max 30 words) from a course support desk. Professional, polite, specific, "
              f"no emojis, no pressure, no false urgency. Language: {'Hinglish (Hindi in Roman letters)' if hindi else 'English'}. "
              "Mention the course name and, if given, the discounted price. Output only the message.")
    prompt = f"Course: {course_name}. Price: Rs {price}. " + (f"Discount for the student: Rs {off}, final Rs {final}." if off else "No discount.")
    out = await ai.call_llm(system, [{"role": "user", "content": prompt}], max_tokens=120, temperature=0.5)
    return (out or fallback).strip()[:300]


async def cart_nudges(bot, limit: int = 30) -> int:
    from pay import grant_offer
    now = datetime.utcnow()
    async with async_session() as s:
        rows = (await s.execute(
            select(CourseInterest.user_id, CourseInterest.course_id, CourseInterest.created_at, Course.name, Course.price, User.medium)
            .join(Course, Course.id == CourseInterest.course_id).join(User, User.id == CourseInterest.user_id)
            .where(CourseInterest.created_at < now - timedelta(hours=3), CourseInterest.created_at > now - timedelta(hours=72),
                   Course.is_active.is_(True), Course.price.isnot(None), *_ok_user())
            .order_by(CourseInterest.created_at).limit(limit * 3))).all()
        done = {(u, c) for u, c in (await s.execute(select(UserCourse.user_id, UserCourse.course_id))).all()}
        pending = {(u, c) for u, c in (await s.execute(select(Order.user_id, Order.course_id).where(Order.status == "pending"))).all()}
    items, count = [], 0
    for uid, cid, seen, name, price, medium in rows:
        if count >= limit:
            break
        if (uid, cid) in done or (uid, cid) in pending:
            continue
        age_h = (now - seen).total_seconds() / 3600
        stage = 1 if age_h < 30 else 2
        if not await claim_throttle(f"nudge{stage}:{uid}:{cid}", 30 * 86400):
            continue
        if stage == 2 and await claim_throttle(f"nudge1:{uid}:{cid}", 30 * 86400):
            continue            # the first reminder was never sent, so skip the second
        cap = max_discount(price)
        off = 0
        if cap:
            ok, applied, _ = await grant_offer(uid, cid, cap // 2 if stage == 1 else cap)
            off = applied if ok else 0
        text = await _nudge_text(name, int(price), off, medium == "hindi")
        items.append((uid, {"kind": "cart_nudge", "text": text, "course_id": cid, "price": int(price) - off, "off": off}))
        count += 1
    await enqueue_personal("dm", items, dedupe_prefix=f"dm:cartnudge:{now:%Y%m%d%H}")
    return count


# ------------------------------------------------------------------ payment status reassurance
async def order_status_updates(bot) -> int:
    now = datetime.utcnow()
    async with async_session() as s:
        rows = (await s.execute(select(Order.id, Order.user_id, Course.name).join(Course, Course.id == Order.course_id)
                                .where(Order.status == "pending", Order.method.in_(["gift", "upi"]),
                                       Order.created_at < now - timedelta(minutes=30),
                                       Order.created_at > now - timedelta(hours=12)).limit(30))).all()
    sent = 0
    for oid, uid, name in rows:
        if await claim_throttle(f"ordstat:{oid}", 7 * 86400):
            try:
                await bot.send_message(uid, f"Your payment for {name} is under review. You will receive the access link here "
                                             "as soon as it is confirmed. No action is needed.")
                sent += 1
            except Exception:
                pass
    return sent


# ------------------------------------------------------------------ offer expiry reminder
async def offer_reminders(bot) -> int:
    now = datetime.utcnow()
    async with async_session() as s:
        rows = (await s.execute(select(Offer.user_id, Offer.course_id, Offer.amount_off, Course.name, Course.price)
                                .join(Course, Course.id == Offer.course_id)
                                .where(Offer.used.is_(False), Offer.expires_at > now, Offer.expires_at < now + timedelta(hours=3)))).all()
        owned = {(u, c) for u, c in (await s.execute(select(UserCourse.user_id, UserCourse.course_id))).all()}
    sent = 0
    for uid, cid, off, name, price in rows:
        if (uid, cid) in owned or not await claim_throttle(f"offerrem:{uid}:{cid}", 7 * 86400):
            continue
        try:
            await bot.send_message(uid, f"Your Rs {off} offer on {name} ends in under 3 hours. Price now: Rs {int(price) - off}.",
                                   reply_markup=kb([btn("Buy now", f"buy:{cid}", style=GREEN)]))
            sent += 1
        except Exception:
            pass
    return sent


# ------------------------------------------------------------------ requested courses became available
async def notify_requesters(bot, course) -> int:
    """After the admin adds a course: tell students whose earlier request matches it."""
    async with async_session() as s:
        reqs = (await s.execute(select(CourseRequest).where(CourseRequest.notified.is_(False)))).scalars().all()
    cat_item = [{"id": course.id, "name": course.name, "faculty": course.faculty or "", "medium": course.medium or "",
                 "notes": course.notes or "", "price": course.price, "sections": " ".join(sec.name for sec in course.sections)}]
    sent = 0
    for r in reqs:
        if ai.search_courses(cat_item, r.text, 1):
            try:
                await bot.send_message(r.user_id, f"The course you asked for is now available: {course.name}.",
                                       reply_markup=kb([btn("View course", f"buy:{course.id}", style=GREEN)]))
                sent += 1
            except Exception:
                pass
            async with async_session() as s:
                row = await s.get(CourseRequest, r.id)
                row.notified = True
                await s.commit()
    return sent


# ------------------------------------------------------------------ handoff follow-up + health
async def handoff_followup(bot) -> int:
    now = datetime.utcnow()
    async with async_session() as s:
        rows = (await s.execute(select(AiMessage.user_id, func.max(AiMessage.created_at)).where(
            AiMessage.handoff.is_(True), AiMessage.created_at < now - timedelta(hours=2),
            AiMessage.created_at > now - timedelta(hours=8)).group_by(AiMessage.user_id))).all()
    sent = 0
    for uid, at in rows:
        replied = float(await get_meta(f"adm_reply:{uid}", "0") or 0)
        if replied < at.timestamp() and await claim_throttle(f"hofollow:{uid}", 24 * 3600):
            await notify_admin(bot, f"Pending for 2h+: student <code>{uid}</code> is waiting for your reply "
                                    "(AI handed the chat over).", parse_mode="HTML")
            sent += 1
    return sent


async def health_check(bot) -> None:
    from scheduler import pending_count
    err = ai._last_error[0]
    if err and ai.AI_ENABLED and await claim_throttle("health:ai", 3600):
        await notify_admin(bot, f"AI problem: <code>{esc(err)}</code>\nStudents get keyword answers meanwhile. "
                                "Check the Gemini/Grok keys and their quota.", parse_mode="HTML")
        ai._last_error[0] = ""
    try:
        from config import BACKUP_CHAT_ID, BACKUP_CHANNEL
        await bot.get_chat_member(chat_id=BACKUP_CHAT_ID, user_id=bot.id)
    except Exception as exc:
        if await claim_throttle("health:backup", 12 * 3600):
            await notify_admin(bot, "The bot cannot read the backup group's member list "
                                    f"(<code>{esc(str(exc)[:100])}</code>). Make it an admin there, otherwise the join check cannot work.",
                               parse_mode="HTML")
    backlog = await pending_count()
    if backlog > 3000 and await claim_throttle("health:queue", 6 * 3600):
        await notify_admin(bot, f"Message queue backlog: {backlog} tasks waiting. Trigger /api/cron/maintenance more often.")
    async with async_session() as s:
        qn = (await s.execute(select(func.count()).select_from(PyqQuestion))).scalar_one()
    if qn == 0 and await claim_throttle("health:pyq", 86400):
        await notify_admin(bot, "The PYQ bank is empty. Send /importpyq and upload the Zite export (CSV/JSON).")


# ------------------------------------------------------------------ backup group stays mandatory
async def backup_recheck(bot, limit: int = 40) -> int:
    """Students who left the backup group lose access again; checked in small batches around the clock."""
    from config import BACKUP_CHAT_ID, BACKUP_CHANNEL
    from security import joined_cache
    from keyboards import join_channel_kb
    async with async_session() as s:
        ids = [r[0] for r in (await s.execute(
            select(User.id).where(User.has_joined_backup_channel.is_(True), User.is_banned.is_(False))
            .order_by(User.backup_checked_at.asc().nullsfirst()).limit(limit))).all()]
    locked = 0
    for uid in ids:
        status = None
        try:
            status = (await bot.get_chat_member(chat_id=BACKUP_CHAT_ID, user_id=uid)).status
        except Exception:
            status = "unknown"            # cannot check (bot not admin there): keep access
        async with async_session() as s:
            row = await s.get(User, uid)
            row.backup_checked_at = datetime.utcnow()
            if status in ("left", "kicked"):
                row.has_joined_backup_channel = False
                locked += 1
            await s.commit()
        if status in ("left", "kicked"):
            joined_cache.discard(uid)
            try:
                await bot.send_message(uid, "Access is paused because you left the backup group. Join again to continue.",
                                       reply_markup=join_channel_kb(BACKUP_CHANNEL))
            except Exception:
                pass
    return locked


# ------------------------------------------------------------------ payment follow-ups
async def intent_reminders(bot) -> int:
    """A student chose gift card / UPI but never submitted anything: one reminder after 20 minutes."""
    from database import PayIntent
    now = datetime.utcnow()
    async with async_session() as s:
        rows = (await s.execute(select(PayIntent, Course.name).join(Course, Course.id == PayIntent.course_id)
                                .where(PayIntent.reminded.is_(False), PayIntent.created_at < now - timedelta(minutes=20),
                                       PayIntent.created_at > now - timedelta(hours=6)).limit(40))).all()
        sent = 0
        for intent, name in rows:
            intent.reminded = True
            ordered = (await s.execute(select(Order.id).where(Order.user_id == intent.user_id, Order.course_id == intent.course_id,
                                                              Order.created_at >= intent.created_at))).first()
            if ordered:
                continue
            try:
                await bot.send_message(intent.user_id, f"You started the payment for {name} but did not finish. "
                                                       "If something is unclear, write your question here.",
                                       reply_markup=kb([btn("Continue", f"buy:{intent.course_id}", style=GREEN)]))
                sent += 1
            except Exception:
                pass
        await s.commit()
    return sent


async def cross_sell(bot) -> int:
    """Two to three days after a purchase: one related course from the same section (never one they own)."""
    from database import course_sections
    now = datetime.utcnow()
    sent = 0
    async with async_session() as s:
        orders = (await s.execute(select(Order).where(Order.status == "approved", Order.decided_at < now - timedelta(days=2),
                                                      Order.decided_at > now - timedelta(days=3)).limit(40))).scalars().all()
        for o in orders:
            if not await claim_throttle(f"xsell:{o.id}", 30 * 86400):
                continue
            owned = {r[0] for r in (await s.execute(select(UserCourse.course_id).where(UserCourse.user_id == o.user_id))).all()}
            secs = [r[0] for r in (await s.execute(select(course_sections.c.section_id).where(course_sections.c.course_id == o.course_id))).all()]
            if not secs:
                continue
            cand = (await s.execute(select(Course).join(course_sections, course_sections.c.course_id == Course.id).where(
                course_sections.c.section_id.in_(secs), Course.is_active.is_(True), Course.price.isnot(None),
                Course.id.notin_(owned | {o.course_id})).order_by(Course.id).limit(1))).scalars().first()
            base = await s.get(Course, o.course_id)
            if cand:
                try:
                    await bot.send_message(o.user_id, f"Related to {base.name}: {cand.name} (Rs {int(cand.price)}).",
                                           reply_markup=kb([btn("View course", f"buy:{cand.id}", style=GREEN)]))
                    sent += 1
                except Exception:
                    pass
    return sent


async def rejected_flags(bot) -> int:
    """Two or more rejected payments in a week: the admin is told once (possible misuse or confusion)."""
    since = datetime.utcnow() - timedelta(days=7)
    async with async_session() as s:
        rows = (await s.execute(select(Order.user_id, func.count()).where(Order.status == "rejected", Order.created_at >= since)
                                .group_by(Order.user_id).having(func.count() >= 2))).all()
    n = 0
    for uid, cnt in rows:
        if await claim_throttle(f"rejflag:{uid}", 7 * 86400):
            await notify_admin(bot, f"Student <code>{uid}</code> had {cnt} rejected payments this week. Worth a look.", parse_mode="HTML")
            n += 1
    return n


async def live_countdown(bot, hours: tuple[int, int] = (7, 23)) -> int:
    """The countdown in each group is edited in place every hour, so it stays live all day."""
    import countdown as cd
    from community import active_chat_ids
    from tgutil import get_bot_username, ist_now, ist_today
    if not hours[0] <= ist_now().hour <= hours[1]:
        return 0
    username = await get_bot_username(bot)
    done = 0
    for chat_id in await active_chat_ids(True):
        raw = await get_meta(f"cd_msg:{chat_id}")
        if not raw or raw.split("|")[1] != ist_today().isoformat():
            continue
        try:
            await bot.edit_message_text(cd.countdown_text("Aspirants"), chat_id=chat_id, message_id=int(raw.split("|")[0]),
                                        parse_mode="HTML", reply_markup=cd.countdown_group_kb(username))
            done += 1
        except Exception:
            pass
    return done


async def cleanup(bot) -> None:
    """Expired offers and old message-author rows are removed daily."""
    from database import MsgAuthor, PayIntent
    now = datetime.utcnow()
    async with async_session() as s:
        await s.execute(delete(Offer).where(Offer.expires_at < now - timedelta(days=7)))
        await s.execute(delete(MsgAuthor).where(MsgAuthor.created_at < now - timedelta(days=3)))
        await s.execute(delete(PayIntent).where(PayIntent.created_at < now - timedelta(days=14)))
        await s.commit()


# ------------------------------------------------------------------ scheduler
_TICKS = (("orders", 600), ("nudges", 1800), ("offers", 1800), ("followup", 1800), ("health", 1800), ("backup", 300),
          ("intents", 300), ("xsell", 3600), ("rejected", 3600), ("cdlive", 3300), ("cleanup", 86400))


async def tick(bot) -> None:
    """Throttled across all instances, safe to call very often."""
    jobs = {"orders": lambda: order_status_updates(bot),
            "nudges": lambda: _nudges(bot), "offers": lambda: offer_reminders(bot),
            "followup": lambda: handoff_followup(bot), "health": lambda: health_check(bot),
            "backup": lambda: backup_recheck(bot), "intents": lambda: intent_reminders(bot),
            "xsell": lambda: cross_sell(bot), "rejected": lambda: rejected_flags(bot),
            "cdlive": lambda: live_countdown(bot), "cleanup": lambda: cleanup(bot)}
    for name, every in _TICKS:
        try:
            if await claim_throttle(f"tick:{name}", every):
                await jobs[name]()
        except Exception:
            log.exception("automation %s failed", name)


async def _nudges(bot):
    await cart_nudges(bot)
