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
from sqlalchemy import select, update, delete, case
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database import (
    async_session, ScheduledTask, User, StudyStreak, QuizPoll, Dispatch,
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
    recipients = [t.chat_id for t in tasks if t.task_type == "copy_dm"]
    if recipients:
        from dispatches import eligible
        ctx["eligible"] = set(await session.scalars(select(User.id).where(User.id.in_(recipients), *eligible())))
    from database import ConnectedChat
    group_ids = {t.chat_id for t in tasks if t.task_type == "copy_group"}
    if group_ids:
        ctx["active_groups"] = set(await session.scalars(select(ConnectedChat.id).where(
            ConnectedChat.id.in_(group_ids), ConnectedChat.is_active.is_(True), ConnectedChat.type.in_(("group","supergroup")))))
    from database import AppMeta
    campaigns=[json.loads(t.payload or "{}").get("campaign") for t in tasks if t.task_type in ("copy_dm","copy_group","offer_channel")]
    keys={c["key"] for c in campaigns if c}
    if keys:
        ctx["campaigns"]=dict((await session.execute(select(AppMeta.key,AppMeta.value).where(AppMeta.key.in_(keys)).with_for_update(read=True))).all())
    channels=[t.chat_id for t in tasks if t.task_type=="offer_channel"]
    if channels:
        ctx["channels"]=set(await session.scalars(select(ConnectedChat.id).where(ConnectedChat.id.in_(channels),
            ConnectedChat.is_active.is_(True),ConnectedChat.type=="channel",ConnectedChat.is_admin.is_(True))))
    daily_ids=[t.chat_id for t in tasks if t.task_type=="morning"]
    if daily_ids:
        from database import AppMeta, ConnectedChat
        from dispatches import eligible
        ctx["daily_enabled"]=await session.scalar(select(AppMeta.value).where(AppMeta.key=="morning_mode"))!="off"
        ctx["morning_allowed"]=set(await session.scalars(select(User.id).where(User.id.in_(daily_ids),*eligible())))
        ctx["morning_allowed"].update(await session.scalars(select(ConnectedChat.id).where(
            ConnectedChat.id.in_(daily_ids),ConnectedChat.type.in_(("group","supergroup")),ConnectedChat.is_active.is_(True))))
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
    if kind=="cart_reminder":
        from desk import follow
        return await follow(bot,task,payload)
    if kind in ("group_post","dm","focus_done"):
        return
    if kind == "inbox":
        from inbox import deliver
        await deliver(bot, task.message_id, retry=True)
    elif kind == "delete_message":
        await bot.delete_message(chat_id=task.chat_id, message_id=task.message_id)
    elif kind == "offer_end":
        await bot.edit_message_text(f"Offer closed · {payload['label']}",chat_id=task.chat_id,message_id=task.message_id,parse_mode=None)
    elif kind in ("copy_dm", "copy_group", "offer_channel"):
        from config import BROADCAST_DELETE_HOURS
        from tgutil import GREEN, btn, get_bot_username, kb
        markup = None
        if kind == "copy_group":
            username = await get_bot_username(bot)
            markup = kb([btn("Open support", url=f"https://t.me/{username}?start=support", style=GREEN)])
        token = no_auto_delete.set(True)
        try:
            campaign=payload.get("campaign")
            if campaign:
                from batches import app_btn
                target=campaign["target"]
                button=(app_btn("🏷 View offer",view="?deal="+target) if kind=="copy_dm" else
                        btn("🏷 View offer",url=campaign["app_url"] or campaign["chat_url"]))
                sent=await bot.send_message(task.chat_id,payload["approved_page"],reply_markup=kb([button]),
                                            parse_mode="HTML",disable_web_page_preview=True)
                ctx.setdefault("expiry",[]).append(ScheduledTask(task_type="offer_end",chat_id=task.chat_id,
                    message_id=sent.message_id,payload=json.dumps({"label":campaign["label"]}),
                    run_at=datetime.utcfromtimestamp(campaign["end"]),dedupe_key=f"offer-end:{payload['dispatch']}:{task.chat_id}"))
                return
            if "approved_page" in payload:
                sent = await bot.send_message(task.chat_id, payload["approved_page"], parse_mode="HTML",
                                              disable_web_page_preview=True, protect_content=True)
            else:
                sent = await bot.copy_message(chat_id=task.chat_id, from_chat_id=int(payload["from_chat"]),
                                              message_id=int(payload["message_id"]), reply_markup=markup)
        finally:
            no_auto_delete.reset(token)
        hours = float(payload.get("delete_after_hours", BROADCAST_DELETE_HOURS) or 0)
        if hours > 0:
            # Write the timer in the worker transaction, not through a second pooled connection.
            ctx.setdefault("expiry", []).append(ScheduledTask(task_type="delete_message",
                chat_id=task.chat_id, message_id=sent.message_id,
                run_at=datetime.utcnow()+timedelta(hours=min(hours,46))))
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
            if task.task_type == "offer_channel" and task.chat_id not in ctx["channels"]:
                return ("skip",None)
            if task.task_type in ("copy_dm","copy_group","offer_channel"):
                campaign=json.loads(task.payload or "{}").get("campaign")
                if campaign and (campaign["end"]<=time.time() or ctx.get("campaigns",{}).get(campaign["key"])!=campaign["version"]):
                    return ("skip",None)
            if task.task_type == "copy_dm" and task.chat_id not in ctx["eligible"]:
                return ("skip", None)
            if task.task_type == "copy_group" and task.chat_id not in ctx["active_groups"]:
                return ("skip", None)
            try:
                if task.task_type=="morning":
                    from morning import deliver
                    if not await deliver(bot,task,ctx):
                        return ("skip",None)
                else:
                    await _execute(bot, task, ctx)
                return ("ok", None)
            except TelegramRetryAfter as exc:
                return ("retry", int(exc.retry_after) + 1)
            except (TelegramAPIError, Exception) as exc:  # noqa: BLE001 - classify below
                if _is_terminal(exc):
                    desc = str(exc).lower()
                    if task.chat_id>0 and task.task_type in ("dm", "copy_dm","morning") and (
                            isinstance(exc, TelegramForbiddenError) or "blocked" in desc or "deactivated" in desc):
                        blocked_users.add(task.chat_id)
                    return ("drop", str(exc))
                return ("fail", str(exc))

    while handled < limit and (time.monotonic() - started) < budget:
        batch_start = time.monotonic()
        async with async_session() as session:
            rows = (await session.execute(
                select(ScheduledTask).where(ScheduledTask.run_at <= datetime.utcnow())
                .order_by(case((ScheduledTask.task_type=="inbox",0),
                    (ScheduledTask.task_type=="morning",1),(ScheduledTask.dedupe_key.like("night:%"),1),else_=2),
                    ScheduledTask.run_at,ScheduledTask.id)
                .with_for_update(skip_locked=True).limit(min(BATCH, limit - handled))
            )).scalars().all()
            if not rows:
                await session.rollback()
                break
            ctx = await _prefetch(session, rows)
            feed_rows = [t for t in rows if t.task_type == "feed"]
            other_rows = [t for t in rows if t.task_type != "feed"]
            outcome = {}
            for t in feed_rows:
                outcome[t.id] = ("skip", None)
            by_chat: dict[int, list] = {}
            for t in other_rows:
                by_chat.setdefault(t.chat_id, []).append(t)

            async def run_in_order(group):          # several messages for one chat keep their order
                return [(t.id, await run(t, ctx)) for t in group]
            for pairs in await asyncio.gather(*[run_in_order(g) for g in by_chat.values()]):
                outcome.update(dict(pairs))
            results = [outcome[t.id] for t in rows]
            session.add_all(ctx.get("expiry", []))
            done_ids = []
            totals = {}
            cleanup = {}
            for task, (status, info) in zip(rows, results):
                if status in ("ok", "drop", "skip"):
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
                if task.id in done_ids and (task.dedupe_key or "").startswith("night:"):
                    ck=json.loads(task.payload or "{}").get("cleanup")
                    if ck:
                        stats=cleanup.setdefault(ck,[0,0,0])
                        stats[1 if status=="ok" or "message to delete not found" in str(info).lower() else 2]+=1
                if task.id in done_ids and task.task_type in ("copy_dm", "copy_group","offer_channel","morning"):
                    key = json.loads(task.payload or "{}").get("dispatch")
                    if key:
                        if task.task_type=="morning" and status=="ok":
                            cleanup.setdefault(10*key,[0,0,0])[0]+=1
                        counts = totals.setdefault(key, [0,0,0])
                        counts[0 if status=="ok" else 2 if status=="skip" else 1] += 1
            for key,(total,removed,failed) in sorted(cleanup.items()):
                await session.execute(update(Dispatch).where(Dispatch.id==key).values(
                    total=Dispatch.total+total,sent=Dispatch.sent+removed,failed=Dispatch.failed+failed))
            for key, (sent, failed, skipped) in sorted(totals.items()):
                await session.execute(update(Dispatch).where(Dispatch.id==key).values(
                    sent=Dispatch.sent+sent, failed=Dispatch.failed+failed, skipped=Dispatch.skipped+skipped))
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
