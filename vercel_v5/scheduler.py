"""Durable task queue (Postgres) used for delayed deletes AND bulk delivery.

Why a queue: Vercel functions are short-lived. Broadcasts, the 7 AM countdown, quiz posts and
win-back messages are enqueued as rows (one fast bulk insert) and delivered in rate-limited
batches by the cron endpoint and, opportunistically, by normal webhook traffic."""
import asyncio
import contextvars
import json
import logging
import time
from datetime import datetime, timedelta

from aiogram.exceptions import (
    TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter,
)
from sqlalchemy import select, update, delete
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database import (
    async_session, ScheduledTask, User, StudyStreak, QuizPoll,
)

log = logging.getLogger(__name__)

# Set while the queue itself sends a message that must NOT get the default 24h personal-chat
# auto-delete (broadcasts schedule their own, longer lifetime).
no_auto_delete: contextvars.ContextVar[bool] = contextvars.ContextVar("no_auto_delete", default=False)

DELETE_CAP_SECONDS = 46 * 3600   # Telegram refuses to delete messages older than 48h
BATCH = 25            # tasks per DB batch
CONCURRENCY = 10      # simultaneous Telegram calls
MAX_ATTEMPTS = 6

_TERMINAL_TOKENS = (
    "message to delete not found", "message_id_invalid", "message can't be deleted",
    "message can not be deleted", "chat not found", "bot was blocked by the user",
    "user is deactivated", "not enough rights", "have no rights", "forbidden",
    "bot was kicked", "bot is not a member", "chat_write_forbidden", "need administrator rights",
    "peer_id_invalid", "group chat was upgraded", "message to copy not found",
)


# ---------------------------------------------------------------- enqueue helpers
async def schedule_task(task_type: str, chat_id: int, message_id: int | None = None,
                        payload: dict | None = None, delay_seconds: int = 0,
                        dedupe_key: str | None = None) -> None:
    """Persist a delayed action in Postgres; no sleeping background coroutine."""
    if async_session is None:
        raise RuntimeError("DATABASE_URL is required to schedule tasks")
    delay_seconds = (max(0, min(int(delay_seconds), DELETE_CAP_SECONDS)) if task_type == "delete_message"
                     else max(0, int(delay_seconds)))
    values = dict(
        task_type=task_type, chat_id=int(chat_id),
        message_id=int(message_id) if message_id is not None else None,
        payload=json.dumps(payload or {}, ensure_ascii=False, default=str),
        run_at=datetime.utcnow() + timedelta(seconds=delay_seconds),
        dedupe_key=dedupe_key, attempts=0, created_at=datetime.utcnow(),
    )
    stmt = pg_insert(ScheduledTask).values(**values)
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(index_elements=[ScheduledTask.dedupe_key])
    async with async_session() as session:
        await session.execute(stmt)
        await session.commit()


async def auto_delete_task(bot, chat_id, message_id, delay_hours=24):
    """Schedule deletion durably, capped for Telegram's 48h deletion limit."""
    safe_hours = max(0.0, min(float(delay_hours), DELETE_CAP_SECONDS / 3600))
    await schedule_task("delete_message", chat_id, message_id,
                        delay_seconds=int(safe_hours * 3600),
                        dedupe_key=f"delete:{int(chat_id)}:{int(message_id)}")


async def auto_delete_payment_proof(bot, chat_id, message_id, delay_hours=24):
    await auto_delete_task(bot, chat_id, message_id, delay_hours=delay_hours)


async def enqueue_many(task_type: str, chat_ids: list[int], *, payload: dict | None = None,
                       dedupe_prefix: str | None = None, delay_seconds: int = 0) -> int:
    """Bulk-insert one task per chat id (idempotent when dedupe_prefix is given)."""
    if not chat_ids:
        return 0
    now = datetime.utcnow()
    run_at = now + timedelta(seconds=delay_seconds)
    body = json.dumps(payload or {}, ensure_ascii=False, default=str)
    total = 0
    async with async_session() as session:
        for i in range(0, len(chat_ids), 1000):
            chunk = chat_ids[i:i + 1000]
            rows = [dict(task_type=task_type, chat_id=int(cid), payload=body, run_at=run_at,
                         dedupe_key=(f"{dedupe_prefix}:{int(cid)}" if dedupe_prefix else None),
                         attempts=0, created_at=now) for cid in chunk]
            stmt = pg_insert(ScheduledTask).values(rows)
            if dedupe_prefix:
                stmt = stmt.on_conflict_do_nothing(index_elements=[ScheduledTask.dedupe_key])
            res = await session.execute(stmt)
            total += res.rowcount or 0
        await session.commit()
    return total


async def enqueue_personal(task_type: str, items: list[tuple[int, dict]], *,
                           dedupe_prefix: str | None = None) -> int:
    """Like enqueue_many, but every recipient gets its own payload (e.g. personalised offers)."""
    if not items:
        return 0
    now = datetime.utcnow()
    total = 0
    async with async_session() as session:
        for i in range(0, len(items), 1000):
            rows = [dict(task_type=task_type, chat_id=int(cid), payload=json.dumps(p, ensure_ascii=False, default=str),
                         run_at=now, dedupe_key=(f"{dedupe_prefix}:{int(cid)}" if dedupe_prefix else None),
                         attempts=0, created_at=now) for cid, p in items[i:i + 1000]]
            stmt = pg_insert(ScheduledTask).values(rows)
            if dedupe_prefix:
                stmt = stmt.on_conflict_do_nothing(index_elements=[ScheduledTask.dedupe_key])
            res = await session.execute(stmt)
            total += res.rowcount or 0
        await session.commit()
    return total


# ---------------------------------------------------------------- executing tasks
async def _prefetch(session, tasks) -> dict:
    """One query for names + streaks of every DM recipient in the batch (avoids N queries)."""
    uids = [t.chat_id for t in tasks if t.task_type == "dm"]
    ctx = {"names": {}, "streaks": {}}
    if not uids:
        return ctx
    rows = (await session.execute(select(User.id, User.first_name).where(User.id.in_(uids)))).all()
    ctx["names"] = {r[0]: r[1] for r in rows}
    rows = (await session.execute(
        select(StudyStreak.user_id, StudyStreak.current, StudyStreak.last_checkin)
        .where(StudyStreak.user_id.in_(uids)))).all()
    ctx["streaks"] = {r[0]: (r[1], r[2]) for r in rows}
    return ctx


async def _execute(bot, task: ScheduledTask, ctx: dict):
    payload = json.loads(task.payload or "{}")
    kind = task.task_type
    if kind == "inbox":
        from inbox import deliver
        await deliver(bot, task.message_id, retry=True)
    elif kind == "delete_message":
        await bot.delete_message(chat_id=task.chat_id, message_id=task.message_id)
    elif kind == "cart_reminder":
        course_name = str(payload.get("course_name", "a course"))[:180]
        if payload.get("final"):
            text = (f"⏳ <b>{course_name}</b> abhi bhi aapka intezaar kar raha hai.\n"
                    "Koi sawaal ho (price, payment, kaunsa batch behtar) to bas yahan likh do, main help karta hoon. 🙂")
        else:
            text = (f"👋 Aapne <b>{course_name}</b> ko select kiya tha.\n"
                    "Jab ready hon, menu se course open karke payment steps complete kar sakte hain.")
        await bot.send_message(task.chat_id, text, parse_mode="HTML")
    elif kind == "dm":
        from engage import build_dm
        built = build_dm(payload.get("kind", ""), task.chat_id, payload, ctx)
        if built is None:
            return
        text, markup = built
        await bot.send_message(task.chat_id, text, reply_markup=markup, parse_mode="HTML",
                               disable_web_page_preview=True)
    elif kind in ("copy_dm", "copy_group"):
        from config import BROADCAST_DELETE_HOURS
        from tgutil import GREEN, btn, get_bot_username, kb
        username = await get_bot_username(bot)
        markup = kb([btn("Start Bot", url=f"https://t.me/{username}?start=start", style=GREEN)])
        token = no_auto_delete.set(True)
        try:
            sent = await bot.copy_message(chat_id=task.chat_id, from_chat_id=int(payload["from_chat"]),
                                          message_id=int(payload["message_id"]), reply_markup=markup)
        finally:
            no_auto_delete.reset(token)
        hours = float(payload.get("delete_after_hours", BROADCAST_DELETE_HOURS) or 0)
        if hours > 0:
            await auto_delete_task(bot, task.chat_id, sent.message_id, delay_hours=hours)
    elif kind == "captcha_kick":
        from community_extra import captcha_expire
        await captcha_expire(bot, task.chat_id, int(task.message_id or 0), int(payload["user_id"]))
    elif kind == "access_retry":
        from pay import retry_access
        await retry_access(bot, int(payload["order_id"]), int(payload.get("attempt", 1)))
    elif kind == "focus_done":
        from engage import complete_focus
        await complete_focus(bot, task.chat_id, int(payload.get("minutes", 25)))
    elif kind == "group_post":
        from community import send_group_post
        await send_group_post(bot, task.chat_id, payload)
    else:
        log.warning("Dropping unknown scheduled task type: %s", kind)


def _is_terminal(exc: Exception) -> bool:
    if isinstance(exc, TelegramForbiddenError):
        return True
    desc = str(exc).lower()
    return any(tok in desc for tok in _TERMINAL_TOKENS)


async def _run_feed(bot, tasks) -> dict:
    """Merge pending feed events into a few messages (one Telegram call per ~3.8k characters)."""
    by_chat: dict[int, list] = {}
    for t in tasks:
        by_chat.setdefault(t.chat_id, []).append(t)
    outcome = {}
    for chat_id, items in by_chat.items():
        chunks, cur, size = [], [], 0
        for t in items:
            text = json.loads(t.payload or "{}").get("text", "")
            if cur and size + len(text) > 3700:
                chunks.append((cur, size)); cur, size = [], 0
            cur.append((t, text)); size += len(text) + 2
        if cur:
            chunks.append((cur, size))
        for chunk, _ in chunks:
            body = "\n\n".join(text for _, text in chunk)
            try:
                await bot.send_message(chat_id, body, parse_mode="HTML", disable_web_page_preview=True,
                                       protect_content=False)
                for t, _ in chunk:
                    outcome[t.id] = ("ok", None)
            except TelegramRetryAfter as exc:
                for t, _ in chunk:
                    outcome[t.id] = ("retry", int(exc.retry_after) + 1)
            except Exception as exc:  # noqa: BLE001
                for t, _ in chunk:
                    outcome[t.id] = ("fail", str(exc))
    return outcome


async def process_scheduled_tasks(bot, limit: int = 100, budget: float = 40.0) -> int:
    """Deliver due tasks in rate-limited batches. Returns how many were handled."""
    if async_session is None:
        raise RuntimeError("DATABASE_URL is required to process scheduled tasks")
    started = time.monotonic()
    handled = 0
    sem = asyncio.Semaphore(CONCURRENCY)
    blocked_users: set[int] = set()

    async def run(task, ctx):
        async with sem:
            try:
                await _execute(bot, task, ctx)
                return ("ok", None)
            except TelegramRetryAfter as exc:
                return ("retry", int(exc.retry_after) + 1)
            except (TelegramAPIError, Exception) as exc:  # noqa: BLE001 - classify below
                if _is_terminal(exc):
                    desc = str(exc).lower()
                    if task.task_type in ("dm", "copy_dm") and (
                            isinstance(exc, TelegramForbiddenError) or "blocked" in desc or "deactivated" in desc):
                        blocked_users.add(task.chat_id)
                    return ("drop", str(exc))
                return ("fail", str(exc))

    while handled < limit and (time.monotonic() - started) < budget:
        batch_start = time.monotonic()
        async with async_session() as session:
            rows = (await session.execute(
                select(ScheduledTask).where(ScheduledTask.run_at <= datetime.utcnow())
                .order_by(ScheduledTask.run_at, ScheduledTask.id)
                .with_for_update(skip_locked=True).limit(min(BATCH, limit - handled))
            )).scalars().all()
            if not rows:
                await session.rollback()
                break
            ctx = await _prefetch(session, rows)
            feed_rows = [t for t in rows if t.task_type == "feed"]
            other_rows = [t for t in rows if t.task_type != "feed"]
            outcome = {}
            if feed_rows:
                outcome.update(await _run_feed(bot, feed_rows))
            by_chat: dict[int, list] = {}
            for t in other_rows:
                by_chat.setdefault(t.chat_id, []).append(t)

            async def run_in_order(group):          # several messages for one chat keep their order
                return [(t.id, await run(t, ctx)) for t in group]
            for pairs in await asyncio.gather(*[run_in_order(g) for g in by_chat.values()]):
                outcome.update(dict(pairs))
            results = [outcome[t.id] for t in rows]
            done_ids = []
            for task, (status, info) in zip(rows, results):
                if status in ("ok", "drop"):
                    done_ids.append(task.id)
                    if status == "drop":
                        log.info("Dropping task %s (%s): %s", task.id, task.task_type, info)
                elif status == "retry":
                    task.run_at = datetime.utcnow() + timedelta(seconds=info)
                else:
                    task.attempts = int(task.attempts or 0) + 1
                    task.last_error = str(info)[:500]
                    if task.attempts >= MAX_ATTEMPTS:
                        done_ids.append(task.id)
                    else:
                        task.run_at = datetime.utcnow() + timedelta(
                            seconds=min(3600, 30 * (2 ** task.attempts)))
            if done_ids:
                await session.execute(delete(ScheduledTask).where(ScheduledTask.id.in_(done_ids)))
            await session.commit()
            handled += len(rows)
        # Stay under Telegram's ~30 messages/second bot limit.
        spent = time.monotonic() - batch_start
        if spent < 0.95 and any(t.task_type != "delete_message" for t in rows):
            await asyncio.sleep(0.95 - spent)

    if blocked_users:
        async with async_session() as session:
            await session.execute(update(User).where(User.id.in_(list(blocked_users))).values(bot_blocked=True))
            await session.commit()
    return handled


async def pending_count() -> int:
    from sqlalchemy import func
    async with async_session() as session:
        return (await session.execute(
            select(func.count()).select_from(ScheduledTask).where(ScheduledTask.run_at <= datetime.utcnow())
        )).scalar_one()
