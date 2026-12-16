"""Automatic daily jobs (all times IST). The admin never has to trigger anything.

Each job only ENQUEUES work into the durable queue (fast bulk inserts); delivery happens in
rate-limited batches (scheduler.process_scheduled_tasks). Jobs run when cron, GitHub Actions or
ordinary bot traffic calls run_due_jobs(); a Postgres lease makes each job run once per day."""
import json
import logging
from datetime import datetime, timedelta

from aiogram.types import BufferedInputFile
from sqlalchemy import and_, delete, func, or_, select, update

from config import ADMIN_ID
from community import active_chat_ids, verify_chats
from database import (
    async_session, User, Order, Course, ConnectedChat, DailyTaskRun, GroupEvent, Referral,
    StudyStreak, UserActivity, FSMRecord, QuizPoll, QuizAnswer, UserCourse, AiMessage, claim_throttle,
)
from scheduler import enqueue_many, enqueue_personal
import ai
import countdown as cd
from tgutil import IST, esc, ist_now, ist_today, notify_admin

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ lease helpers
async def _claim(name: str, day: str) -> bool:
    now = datetime.utcnow()
    async with async_session() as session:
        row = await session.get(DailyTaskRun, name, with_for_update=True)
        if row and row.run_date == day and row.status == "success":
            return False
        if row and row.status == "running" and row.started_at and (now - row.started_at) < timedelta(minutes=20):
            return False
        if row is None:
            row = DailyTaskRun(task_name=name)
            session.add(row)
        row.run_date, row.status, row.started_at, row.last_error = day, "running", now, None
        await session.commit()
        return True


async def _finish(name: str, ok: bool, error: str = ""):
    async with async_session() as session:
        row = await session.get(DailyTaskRun, name)
        if row:
            row.status = "success" if ok else "failed"
            row.finished_at = datetime.utcnow()
            row.last_error = error[:1000] if error else None
            await session.commit()


def _eligible_users():
    return and_(User.is_banned.is_(False), User.bot_blocked.is_(False),
                User.daily_optout.is_(False), User.has_joined_backup_channel.is_(True))


# ------------------------------------------------------------------ jobs
async def job_morning_countdown(bot):
    day = ist_today().isoformat()
    async with async_session() as session:
        ids = [r[0] for r in (await session.execute(select(User.id).where(_eligible_users()))).all()]
    users = await enqueue_many("dm", ids, payload={"kind": "countdown"}, dedupe_prefix=f"dm:countdown:{day}")
    groups = await enqueue_many("group_post", await active_chat_ids(True), payload={"kind": "countdown"},
                                dedupe_prefix=f"gp:countdown:{day}")
    log.info("morning countdown queued: %s users, %s groups", users, groups)


async def job_leaderboard_post(bot):
    day = ist_today().isoformat()
    await enqueue_many("group_post", await active_chat_ids(True), payload={"kind": "leaderboard"},
                       dedupe_prefix=f"gp:lb:{day}")


async def job_streak_nudge(bot):
    day = ist_today().isoformat()
    yesterday = ist_today() - timedelta(days=1)
    async with async_session() as session:
        ids = [r[0] for r in (await session.execute(
            select(StudyStreak.user_id).join(User, User.id == StudyStreak.user_id)
            .where(StudyStreak.current >= 3, StudyStreak.last_checkin == yesterday, _eligible_users())
        )).all()]
    await enqueue_many("dm", ids, payload={"kind": "streak_nudge"}, dedupe_prefix=f"dm:nudge:{day}")


async def job_winback(bot):
    day = ist_today().isoformat()
    cutoff = datetime.utcnow() - timedelta(days=7)
    again = datetime.utcnow() - timedelta(days=14)
    async with async_session() as session:
        ids = [r[0] for r in (await session.execute(
            select(User.id).where(
                _eligible_users(),
                or_(User.last_seen_at < cutoff, and_(User.last_seen_at.is_(None), User.joined_at < cutoff)),
                or_(User.winback_at.is_(None), User.winback_at < again),
            ).limit(500))).all()]
        if ids:
            await session.execute(update(User).where(User.id.in_(ids)).values(winback_at=datetime.utcnow()))
            await session.commit()
    await enqueue_many("dm", ids, payload={"kind": "winback"}, dedupe_prefix=f"dm:winback:{day}")


async def job_mains_question(bot):
    day = ist_today().isoformat()
    await enqueue_many("group_post", await active_chat_ids(True), payload={"kind": "mains_q"},
                       dedupe_prefix=f"gp:mains:{day}")


async def job_admin_digest(bot):
    """Morning digest to the admin: yesterday at a glance + what needs attention."""
    since = datetime.utcnow() - timedelta(days=1)
    async with async_session() as session:
        async def one(q):
            return (await session.execute(q)).scalar() or 0
        new_users = await one(select(func.count(User.id)).where(User.joined_at >= since))
        sales, revenue = (await session.execute(
            select(func.count(Order.id), func.coalesce(func.sum(Course.price), 0))
            .join(Course, Course.id == Order.course_id)
            .where(Order.status == "approved", Order.decided_at >= since))).one()
        pending = await one(select(func.count(Order.id)).where(Order.status == "pending"))
        joins = await one(select(func.count(GroupEvent.id)).where(GroupEvent.event == "join", GroupEvent.created_at >= since))
        leaves = await one(select(func.count(GroupEvent.id)).where(GroupEvent.event == "leave", GroupEvent.created_at >= since))
        ai_chats = await one(select(func.count(AiMessage.id)).where(AiMessage.role == "user", AiMessage.created_at >= since))
        handoffs = await one(select(func.count(AiMessage.id)).where(AiMessage.handoff.is_(True), AiMessage.created_at >= since))
        from database import CourseRequest
        open_reqs = await one(select(func.count(CourseRequest.id)).where(CourseRequest.notified.is_(False)))
    p = cd.parts()
    text = (
        "☀️ <b>Good Morning, Professor!</b>\n\n"
        f"👥 Naye users (24h): <b>{new_users}</b>\n"
        f"💰 Sales: <b>{sales}</b> · Revenue: <b>₹{int(revenue)}</b>\n"
        f"⏳ Pending orders: <b>{pending}</b>{' ⚠️ /pending dekho' if pending else ''}\n"
        f"➕ Group joins: {joins} · ➖ Leaves: {leaves}\n"
        f"🤖 AI chats: {ai_chats} · 🆘 Handoffs: {handoffs}\n"
        f"📨 Open course requests: {open_reqs}\n"
        f"AI: {esc(ai.pool_status().replace(chr(10), ' | '))}\n\n"
        f"🎯 Prelims me <b>{p['days']} din</b> baaki.")
    await notify_admin(bot, text, parse_mode="HTML")


async def check_stale_orders(bot) -> int:
    """Pending payments older than 30 minutes get one reminder (faster approvals = more conversions)."""
    from keyboards import admin_order_decision_kb
    cutoff = datetime.utcnow() - timedelta(minutes=30)
    async with async_session() as session:
        rows = (await session.execute(
            select(Order.id, Order.user_id, Order.created_at, Course.name)
            .join(Course, Course.id == Order.course_id)
            .where(Order.status == "pending", Order.created_at < cutoff)
            .order_by(Order.created_at).limit(5))).all()
    sent = 0
    for oid, uid, created, cname in rows:
        if await claim_throttle(f"stale_order:{oid}", 6 * 3600):
            mins = int((datetime.utcnow() - created).total_seconds() // 60)
            await notify_admin(
                bot, f"⏰ <b>Order #{oid} {mins} min se pending</b>\n📘 {esc(cname)}\n🆔 User ID: <code>{uid}</code>",
                parse_mode="HTML", reply_markup=admin_order_decision_kb(oid))
            sent += 1
    return sent


async def job_discussion(bot):
    day = ist_today().isoformat()
    await enqueue_many("group_post", await active_chat_ids(True), payload={"kind": "discuss"}, dedupe_prefix=f"gp:discuss:{day}")


async def job_helper_shoutout(bot):
    day = ist_today().isoformat()
    await enqueue_many("group_post", await active_chat_ids(True), payload={"kind": "helper_top"}, dedupe_prefix=f"gp:helper:{day}")


async def job_sales_csv(bot):
    """Yesterday-to-now sales as a CSV for the admin's accounts (only sent when there were sales)."""
    import csv
    import io
    since = datetime.utcnow() - timedelta(days=1)
    async with async_session() as session:
        rows = (await session.execute(
            select(Order.id, Order.decided_at, Order.user_id, Course.name, Order.method, Order.expected_amount, Course.price, Order.auto_approved)
            .join(Course, Course.id == Order.course_id).where(Order.status == "approved", Order.decided_at >= since)
            .order_by(Order.decided_at))).all()
    if not rows:
        return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["order_id", "approved_at_ist", "user_id", "course", "method", "amount_rs", "auto"])
    for oid, at, uid, name, method, paid, price, auto in rows:
        w.writerow([oid, (at + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M"), uid, name, method,
                    paid or (int(price) if price is not None else ""), "yes" if auto else "no"])
    await bot.send_document(ADMIN_ID, BufferedInputFile(buf.getvalue().encode(), filename=f"sales_{ist_today():%Y%m%d}.csv"),
                            caption=f"Sales in the last 24 hours: {len(rows)}", protect_content=False)


async def job_backup(bot):
    async with async_session() as session:
        users = (await session.execute(select(User))).scalars().all()
        orders = (await session.execute(select(Order))).scalars().all()
        courses = (await session.execute(select(Course))).scalars().all()
        groups = (await session.execute(select(ConnectedChat))).scalars().all()
    payload = {
        "exported_at": datetime.utcnow().isoformat() + "Z",
        "users": [{"id": u.id, "username": u.username, "first_name": u.first_name,
                   "joined_at": str(u.joined_at), "verified": u.has_joined_backup_channel,
                   "banned": u.is_banned, "referred_by": u.referred_by} for u in users],
        "orders": [{"id": o.id, "user_id": o.user_id, "course_id": o.course_id, "status": o.status,
                    "decided_at": str(o.decided_at)} for o in orders],
        "courses": [{"id": c.id, "name": c.name, "faculty": c.faculty,
                     "price": float(c.price) if c.price is not None else None,
                     "is_active": c.is_active, "group_link": c.group_link} for c in courses],
        "groups": [{"id": g.id, "title": g.title, "type": g.type, "is_admin": g.is_admin,
                    "is_active": g.is_active} for g in groups],
    }
    data = json.dumps(payload, indent=1, default=str).encode()
    await bot.send_document(
        ADMIN_ID, BufferedInputFile(data, filename=f"bot_backup_{datetime.utcnow():%Y%m%d_%H%M}.json"),
        caption="🗄️ <b>Daily backup</b> — users, orders, courses, groups.\nIs file ko apne paas safe rakho.",
        parse_mode="HTML", protect_content=False)


async def job_maintenance(bot):
    """Silent daily upkeep: verify groups (alert only if something is wrong) and purge old data (privacy)."""
    health = await verify_chats(bot)
    problems = []
    if health["lost_admin"]:
        problems.append("Admin rights needed in: " + ", ".join(esc(t) for t in health["lost_admin"][:8]))
    if health["gone"]:
        problems.append("Bot was removed from: " + ", ".join(esc(t) for t in health["gone"][:8]))
    from database import GroupDay
    async with async_session() as session:
        active_ids = {r[0] for r in (await session.execute(select(GroupDay.chat_id).where(
            GroupDay.day >= ist_today() - timedelta(days=14)).distinct())).all()}
        quiet = (await session.execute(select(ConnectedChat.title, ConnectedChat.id).where(
            ConnectedChat.is_active.is_(True), ConnectedChat.type.in_(["group", "supergroup"]),
            ConnectedChat.id.notin_(active_ids or {0})))).all()
    if quiet:
        problems.append("No activity for 14 days: " + ", ".join(esc(t or str(i)) for t, i in quiet[:8]))
    if problems:
        await notify_admin(bot, "<b>Group check</b>\n" + "\n".join(problems), parse_mode="HTML")
    async with async_session() as session:
        now = datetime.utcnow()
        await session.execute(delete(UserActivity).where(UserActivity.created_at < now - timedelta(days=90)))
        await session.execute(delete(GroupEvent).where(GroupEvent.created_at < now - timedelta(days=180)))
        await session.execute(delete(FSMRecord).where(FSMRecord.updated_at < now - timedelta(days=30)))
        await session.execute(delete(QuizPoll).where(QuizPoll.created_at < now - timedelta(days=30)))
        await session.execute(delete(AiMessage).where(AiMessage.created_at < now - timedelta(days=30)))
        await session.execute(delete(QuizAnswer).where(QuizAnswer.week_key < (ist_today() - timedelta(days=90)).strftime("%Y-%m")))
        await session.commit()


# (name, start minute, last minute, weekday (Mon=0) or None, coroutine)
JOBS = [
    ("morning_countdown", 7 * 60, 11 * 60, None, job_morning_countdown),
    ("admin_digest", 7 * 60 + 10, 11 * 60, None, job_admin_digest),
    ("maintenance", 3 * 60, 6 * 60 + 30, None, job_maintenance),
    ("discussion", 12 * 60, 16 * 60, None, job_discussion),
    ("mains_question", 18 * 60, 22 * 60 + 30, None, job_mains_question),
    ("helper_shoutout", 21 * 60, 23 * 60, None, job_helper_shoutout),
    ("streak_nudge", 21 * 60 + 30, 23 * 60 + 30, None, job_streak_nudge),
    ("winback", 22 * 60, 23 * 60 + 55, None, job_winback),
    ("sales_csv", 22 * 60 + 5, 23 * 60 + 59, None, job_sales_csv),
    ("daily_backup", 22 * 60, 23 * 60 + 59, None, job_backup),
]


async def run_due_jobs(bot) -> list[str]:
    """Run every job whose window is open and that has not succeeded today."""
    now = ist_now()
    day = now.date().isoformat()
    minute = now.hour * 60 + now.minute
    ran = []
    async with async_session() as session:
        done = {r[0] for r in (await session.execute(
            select(DailyTaskRun.task_name).where(DailyTaskRun.run_date == day,
                                                 DailyTaskRun.status == "success"))).all()}
    for name, start, end, weekday, coro in JOBS:
        if name in done or not (start <= minute <= end):
            continue
        if weekday is not None and now.weekday() != weekday:
            continue
        if not await _claim(name, day):
            continue
        try:
            await coro(bot)
            await _finish(name, True)
            ran.append(name)
        except Exception as exc:  # noqa: BLE001
            log.exception("Daily job %s failed", name)
            await _finish(name, False, str(exc))
    try:
        await check_stale_orders(bot)
        from automation import tick
        await tick(bot)
        from community import flush_counters
        await flush_counters()
    except Exception:
        log.exception("automation tick failed")
    return ran
