"""Wake the durable reminder at its due time, including during quiet bot traffic."""
import asyncio
import json
import logging
import os
from datetime import datetime

from sqlalchemy import select
from vercel.queue import send, subscribe

TOPIC = "course-followup"
log = logging.getLogger(__name__)


async def publish(task_id):
    if not task_id or os.environ.get("VERCEL_ENV") != "production":
        return
    try:
        await asyncio.wait_for(send(TOPIC, {"task": int(task_id)}, delay=1800, retention=21600,
                                    idempotency_key=f"course-followup-{task_id}"), timeout=5)
    except Exception as exc:
        # The database row remains eligible for the existing cron and traffic workers.
        log.warning("Reminder wakeup unavailable (%s)", type(exc).__name__)


@subscribe(topic=TOPIC, consumer_group="remind", max_attempts=6, retry_after=30)
async def wake(payload: dict[str, int]):
    if os.environ.get("VERCEL_ENV") != "production":
        return
    from app import bot, start_services
    from database import ScheduledTask, async_session
    from desk import follow
    from aiogram.exceptions import TelegramForbiddenError

    task_id = payload.get("task")
    if type(task_id) is not int or task_id <= 0:
        return
    if not await start_services():
        raise RuntimeError("Production bot unavailable")
    async with async_session.begin() as s:
        task = await s.scalar(select(ScheduledTask).where(
            ScheduledTask.id == task_id, ScheduledTask.task_type == "cart_reminder"
        ).with_for_update())
        if not task:
            return
        if task.run_at > datetime.utcnow():
            raise RuntimeError("Reminder not due yet")
        try:
            await follow(bot, task, json.loads(task.payload))
        except TelegramForbiddenError:
            pass
        await s.delete(task)
