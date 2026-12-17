"""Tiny admin audit trail: who-changed-what for sensitive actions (/auditlog)."""
import logging
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy import delete, select

from database import AuditLog, async_session
from security import admin_only
from tgutil import esc

log = logging.getLogger(__name__)
router = Router(name="audit")


async def record(action: str) -> None:
    try:
        async with async_session() as s:
            s.add(AuditLog(action=action[:500]))
            await s.execute(delete(AuditLog).where(AuditLog.created_at < datetime.utcnow() - timedelta(days=90)))
            await s.commit()
    except Exception:
        log.exception("audit failed")


@router.message(Command("auditlog"), F.chat.type == "private")
@admin_only
async def cmd_auditlog(message: Message):
    async with async_session() as s:
        rows = (await s.execute(select(AuditLog).order_by(AuditLog.id.desc()).limit(25))).scalars().all()
    lines = [f"{(r.created_at + timedelta(hours=5, minutes=30)):%d %b %H:%M} · {esc(r.action)}" for r in rows]
    await message.answer("<b>Audit log</b>\n" + ("\n".join(lines) or "Nothing recorded yet."), parse_mode="HTML")


SENSITIVE = ("/exportall", "/exportusers", "/export", "/grant", "/ban", "/unban", "/price", "/removecourse", "/removeuser", "/revoke", 
             "/autoverify", "/autopilot", "/aimode", "/joingate", "/importpyq", "/pyqquiz", "/createpromo", "/setlink", "/movecourse")


from aiogram import BaseMiddleware


class AuditMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        from config import ADMIN_ID
        if (isinstance(event, Message) and event.from_user and event.from_user.id == ADMIN_ID
                and event.text and event.text.split()[0].lower().split("@")[0] in SENSITIVE):
            await record(event.text.split()[0] if event.text.lower().startswith(("/export","/setlink")) else event.text)
        return await handler(event, data)
