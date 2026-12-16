"""Vercel FastAPI entrypoint for the UPSC Telegram course bot."""
import asyncio
import hashlib
import hmac
import logging
import time
import os
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramNetworkError
from aiogram.client.default import DefaultBotProperties
from aiogram.types import (
    BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeChat, BotCommandScopeDefault, ChatAdministratorRights,
    MenuButtonCommands, Update, BotCommandScopeAllPrivateChats,
)
from fastapi import FastAPI, BackgroundTasks, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select

import shortcuts
import inbox
import legacy_users
import admin_extras
import admin_handlers
import ai_handlers
import audit
import business
import community
import community_extra
import pay
import pyq
import engage
import user_handlers
from community import GroupTrackerMiddleware
from config import (
    ADMIN_ID, BOT_NAME, BOT_TOKEN, CRON_SECRET, DATABASE_URL, WEBAPP_BASE_URL, WEBHOOK_SECRET,
)
from daily import run_due_jobs
from database import (
    Course, Section, async_session, claim_throttle, ensure_ready, get_meta, set_meta,
)
from fsm_storage import DatabaseFSMStorage
from keyboards import get_line
from scheduler import process_scheduled_tasks
from security import (
    CallbackGuardMiddleware, PrivateGuardMiddleware, register_dispatcher_auto_heal,
)
from tgutil import ProtectContentMiddleware, get_bot_username
from webapp_template import render_section_page

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# The placeholder is never used for Telegram API calls; it only permits import/build checks
# when Vercel Environment Variables have not yet been configured.
_PLACEHOLDER_TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ123456789"
bot = Bot(token=BOT_TOKEN or _PLACEHOLDER_TOKEN,
          default=DefaultBotProperties(parse_mode="HTML", link_preview_is_disabled=True))
bot.session.middleware(ProtectContentMiddleware())   # forward/save protection for every user-facing message

dp = Dispatcher(storage=DatabaseFSMStorage())
# Order matters: group tracking first (every group/channel message), then the private-chat guards.
dp.message.outer_middleware(GroupTrackerMiddleware())
dp.channel_post.outer_middleware(GroupTrackerMiddleware())
dp.message.outer_middleware(PrivateGuardMiddleware())
dp.message.outer_middleware(audit.AuditMiddleware())
dp.callback_query.outer_middleware(CallbackGuardMiddleware())
register_dispatcher_auto_heal(dp)
dp.include_router(shortcuts.router)
dp.include_router(inbox.router)
dp.include_router(legacy_users.router)
dp.include_router(admin_handlers.router)
dp.include_router(audit.router)
dp.include_router(admin_extras.router)
dp.include_router(engage.router)
dp.include_router(business.router)
dp.include_router(ai_handlers.router)   # before community: /ask must reach it inside groups
dp.include_router(pay.router)            # before user handlers: UPI flow and join gate override the old flow
dp.include_router(pyq.router)
dp.include_router(community_extra.router)   # group commands before the group catch-all
dp.include_router(community.router)
dp.include_router(user_handlers.router)

ALLOWED_UPDATES = ["message", "callback_query", "my_chat_member", "chat_member", "poll_answer", "chat_join_request",
                   "business_connection", "business_message", "edited_business_message", "message_reaction"]

USER_COMMANDS = [
    BotCommand(command="start", description="Open the course menu"),
    BotCommand(command="menu", description="Study desk"),
    BotCommand(command="courses", description="Find courses and favourites"),
    BotCommand(command="mycourses", description="My courses and access links"),
    BotCommand(command="cancel", description="Cancel this step and return to the menu"),
    BotCommand(command="countdown", description="UPSC Prelims live countdown"),
    BotCommand(command="rank", description="My rank this month"),
    BotCommand(command="streak", description="Daily study streak"),
    BotCommand(command="leaderboard", description="Leaderboard (this month)"),
    BotCommand(command="invite", description="Invite friends & earn discounts"),
    BotCommand(command="pyq", description="Previous-year questions 2007-2026 (free)"),
    BotCommand(command="quiz", description="One PYQ quiz poll (add a subject if you like)"),
    BotCommand(command="mystats", description="My PYQ progress"),
    BotCommand(command="ask", description="Ask a UPSC study doubt (AI)"),
    BotCommand(command="evaluate", description="Get AI feedback on your answer"),
    BotCommand(command="plan", description="AI study plan for the days left"),
    BotCommand(command="notes", description="Study notes library"),
    BotCommand(command="define", description="Define a term for UPSC"),
    BotCommand(command="inviters", description="Top inviters"),
    BotCommand(command="focus", description="Start a focus timer (counts as study day)"),
    BotCommand(command="trending", description="Trending courses"),
    BotCommand(command="contact", description="Message Professor"),
    BotCommand(command="help", description="Help & FAQ"),
    BotCommand(command="privacy", description="Privacy & my data"),
    BotCommand(command="myid", description="Show my Telegram ID"),
]
ADMIN_COMMANDS = [
    BotCommand(command="admin", description="Admin dashboard"),
    BotCommand(command="inbox", description="Open support requests"),
    BotCommand(command="exportall", description="All users with available contacts · CSV"),
    BotCommand(command="export", description="Basic user CSV without contacts"),
    BotCommand(command="importusers", description="Import previous Telegram IDs"),
    BotCommand(command="adminhelp", description="Full admin command list"),
    BotCommand(command="stats", description="Bot stats & revenue"),
    BotCommand(command="groups", description="Groups the bot is in"),
    BotCommand(command="removeuser", description="Remove/ban a user from groups"),
    BotCommand(command="relay", description="Group messages to admin on/off"),
    BotCommand(command="autopilot", description="Sell automatically while you are away"),
    BotCommand(command="autoverify", description="Payment auto-verification settings"),
    BotCommand(command="revoke", description="Revoke a course access"),
    BotCommand(command="aimode", description="AI assistant: auto / on / off"),
    BotCommand(command="bizmode", description="AI for your personal-account chats"),
    BotCommand(command="aistyle", description="Teach the AI your writing style"),
    BotCommand(command="importpyq", description="Import the PYQ question bank (CSV/JSON)"),
    BotCommand(command="pyqquiz", description="Post PYQ quiz polls to all groups"),
    BotCommand(command="funnel", description="Sales funnel"),
    BotCommand(command="groupstats", description="Group activity"),
    BotCommand(command="aigaps", description="What the AI could not answer"),
    BotCommand(command="auditlog", description="Admin audit log"),
    BotCommand(command="addnote", description="Add a note (reply to a file)"),
    BotCommand(command="schedule", description="Schedule an announcement in all groups"),
    BotCommand(command="away", description="Go away: AI talks to users"),
    BotCommand(command="online", description="Back online"),
    BotCommand(command="aiinfo", description="Teach the AI offers/dates"),
    BotCommand(command="feed", description="User activity feed on/off"),
    BotCommand(command="broadcast", description="Message all users"),
    BotCommand(command="addforall", description="Post an ad in all groups"),
    BotCommand(command="pending", description="Pending orders"),
    BotCommand(command="addcourse", description="Add course (guided)"),
    BotCommand(command="quickadd", description="Add course (one message)"),
    BotCommand(command="price", description="Change a course's price"),
    BotCommand(command="grant", description="Unlock a course for a user"),
    BotCommand(command="userinfo", description="Look up a user"),
    BotCommand(command="ban", description="Block a user"),
    BotCommand(command="unban", description="Unblock a user"),
]


def _is_configured() -> bool:
    return bool(BOT_TOKEN and DATABASE_URL and ADMIN_ID > 0 and WEBAPP_BASE_URL and async_session is not None)


async def read_webhook():
    """Retry transient connection errors without repeating a webhook write."""
    for delay in (0.25, 0.75, None):
        try:
            return await bot.get_webhook_info(request_timeout=3)
        except TelegramNetworkError:
            if delay is None:
                raise
            await asyncio.sleep(delay)


async def configure_telegram() -> bool:
    """Set webhook + commands only when something changed (saves startup time, avoids flood-control)."""
    webhook_url = f"{WEBAPP_BASE_URL}/webhook"
    sig = hashlib.sha1(f"{webhook_url}|{ALLOWED_UPDATES}|{WEBHOOK_SECRET}".encode()).hexdigest()
    current = await read_webhook()
    if current.url and current.url != webhook_url:
        logger.warning("External Telegram webhook preserved. No changes made.")
        return False
    try:
        needs_registration = current.url != webhook_url or await get_meta("webhook_sig") != sig
        if needs_registration and not await claim_throttle("webhook_set", 30):
            # A concurrent cold start may be finishing the exact same registration.
            for delay in (0.25, 0.5, 1, 2):
                await asyncio.sleep(delay)
                if await get_meta("webhook_sig") == sig and (await read_webhook()).url == webhook_url:
                    return True
            return False
        if needs_registration:
            if (await read_webhook()).url not in ("", webhook_url):
                return False
            await bot.set_webhook(webhook_url, secret_token=WEBHOOK_SECRET,
                                  allowed_updates=ALLOWED_UPDATES, drop_pending_updates=False)
            if (await read_webhook()).url != webhook_url:
                raise RuntimeError("Webhook verification failed")
            await set_meta("webhook_sig", sig)
            logger.info("Telegram webhook configured: %s", webhook_url)
    except Exception:
        raise RuntimeError("Webhook setup failed") from None
    try:
        if await claim_throttle("post_migration_check_v1", 86400):
            from database import LegacyProfile, User, PyqQuestion
            from sqlalchemy import func
            async with async_session() as session:
                archive_count, pyq_count = (await session.execute(select(
                    select(func.count()).select_from(LegacyProfile).join(User, User.id == LegacyProfile.user_id).scalar_subquery(),
                    select(func.count()).select_from(PyqQuestion).scalar_subquery()
                ))).one()
            info = await read_webhook()
            logger.info("Webhook matched=%s pending=%d archived_users=%d pyqs=%d",
                        info.url == webhook_url, info.pending_update_count, archive_count, pyq_count)
    except Exception:
        logger.warning("Optional migration check deferred")
    csig = hashlib.sha1(repr((ADMIN_ID, USER_COMMANDS, ADMIN_COMMANDS)).encode()).hexdigest()
    try:
        if await get_meta("commands_sig") != csig and await claim_throttle("commands_set", 30):
            await asyncio.gather(
                bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault()),
                bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeAllPrivateChats()),
                bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=ADMIN_ID)),
                bot.set_chat_menu_button(menu_button=MenuButtonCommands()),
                bot.set_chat_menu_button(chat_id=ADMIN_ID, menu_button=MenuButtonCommands()))
            await bot.set_my_commands([BotCommand(command="countdown", description="UPSC Prelims live countdown"),
                                       BotCommand(command="quiz", description="One PYQ quiz poll"),
                                       BotCommand(command="ask", description="Ask a UPSC study doubt (AI)"),
                                       BotCommand(command="define", description="Define a term"),
                                       BotCommand(command="top", description="Top members"),
                                       BotCommand(command="helpers", description="Top helpers"),
                                       BotCommand(command="rules", description="Group rules"),
                                       BotCommand(command="report", description="Report a message (reply)"),
                                       BotCommand(command="groupinfo", description="Group activity")],
                                      scope=BotCommandScopeAllGroupChats())
            student, admin, menu, private = await asyncio.gather(
                bot.get_my_commands(scope=BotCommandScopeAllPrivateChats()),
                bot.get_my_commands(scope=BotCommandScopeChat(chat_id=ADMIN_ID)),
                bot.get_chat_menu_button(), bot.get_chat_menu_button(chat_id=ADMIN_ID))
            if ([c.command for c in student] != [c.command for c in USER_COMMANDS] or
                [c.command for c in admin] != [c.command for c in ADMIN_COMMANDS] or
                menu.type != "commands" or private.type != "commands"):
                raise RuntimeError("Telegram menu mismatch")
            logger.info("Verified menus users=%d admin=%d", len(student), len(admin))
            await set_meta("commands_sig", csig)
    except Exception as exc:
        logger.warning("Telegram menu setup failed (%s)", type(exc).__name__)
    return True


BOT_SHORT = "UPSC courses, free PYQ practice 2007-2026, daily Prelims countdown."
BOT_ABOUT = ("UPSC Course Zone by Professor\n\nBrowse and buy UPSC / State PSC courses, practise 2007-2026 Prelims PYQs "
             "for free, get the daily countdown and ask study doubts. Tap Start.")


async def configure_profile() -> None:
    """Modern Telegram surface, set once per change: Courses Mini App as the menu button, profile texts and
    the default admin rights requested when the bot is added to a group."""
    sig = hashlib.sha1(f"{WEBAPP_BASE_URL}|{BOT_SHORT}|{BOT_ABOUT}|v2".encode()).hexdigest()
    try:
        if await get_meta("profile_sig") == sig or not await claim_throttle("profile_set", 60):
            return
        await bot.set_my_short_description(short_description=BOT_SHORT)
        await bot.set_my_description(description=BOT_ABOUT)
        await bot.set_my_default_administrator_rights(rights=ChatAdministratorRights(
            is_anonymous=False, can_manage_chat=True, can_delete_messages=True, can_manage_video_chats=False,
            can_restrict_members=True, can_promote_members=False, can_change_info=False, can_invite_users=True,
            can_post_stories=False, can_edit_stories=False, can_delete_stories=False, can_pin_messages=True,
            can_manage_topics=False, can_send_welcome_messages=False), for_channels=False)
        await set_meta("profile_sig", sig)
    except Exception:
        logger.exception("Could not update the bot profile")


_preserve = os.getenv("TELEGRAM_MODE", "preserve").strip().lower() != "active"
_started = False
_database_ready = False
_retry_at = 0.0
_start_lock = asyncio.Lock()


async def start_services() -> bool:
    global _started, _retry_at, _database_ready
    if async_session is None or os.getenv("VERCEL_ENV") == "preview":
        return False
    async with _start_lock:
        if _started or time.monotonic() < _retry_at:
            return _started
        try:
            await asyncio.wait_for(ensure_ready(), timeout=25)
            if not _database_ready:
                logger.warning("Database schema and seed verified")
                _database_ready = True
            if _preserve:
                # Database-only standby. No Telegram mutations, jobs or outbound messages.
                _retry_at = float("inf")
                return False
            missing = [name for name, valid in (("ADMIN_ID", ADMIN_ID > 0),
                       ("BOT_TOKEN", BOT_TOKEN), ("WEBAPP_BASE_URL", WEBAPP_BASE_URL)) if not valid]
            if not _is_configured():
                logger.warning("Missing or invalid settings: %s", ", ".join(missing))
                _retry_at = float("inf")
                return False
            if not await asyncio.wait_for(configure_telegram(), timeout=18):
                _retry_at = time.monotonic() + 60
                return False
            try:
                await asyncio.wait_for(configure_profile(), timeout=8)
            except TimeoutError:
                logger.warning("Profile update deferred")
        except Exception as exc:
            logger.error("Service startup failed (%s / %s)", type(exc).__name__, type(exc.__cause__).__name__)
            _retry_at = time.monotonic() + 30
            return False
        _started = True
        return True


@asynccontextmanager
async def lifespan(application: FastAPI):
    try:
        await start_services()
        yield
    finally:
        await bot.session.close()


app = FastAPI(title="UPSC Course Bot", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=800)

_bg_lock = asyncio.Lock()
_bg_last = 0.0


async def _background_work() -> None:
    """Opportunistic worker driven by normal traffic (cron is the regular driver)."""
    global _bg_last
    if time.monotonic() - _bg_last < 20 or _bg_lock.locked():
        return
    async with _bg_lock:
        _bg_last = time.monotonic()
        try:
            await run_due_jobs(bot)
            await process_scheduled_tasks(bot, limit=150, budget=5.0)
        except Exception:
            logger.exception("Background work failed")


@app.post("/webhook")
async def telegram_webhook(request: Request, background_tasks: BackgroundTasks):
    if not await start_services():
        raise HTTPException(status_code=503, detail="Configure BOT_TOKEN and DATABASE_URL in Vercel Environment Variables.")
    supplied = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not WEBHOOK_SECRET or not hmac.compare_digest(supplied, WEBHOOK_SECRET):
        # Only Telegram knows the secret; this blocks forged updates (e.g. fake admin commands).
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        data = await request.json()
        update = Update.model_validate(data, context={"bot": bot})
        await dp.feed_update(bot, update)
        background_tasks.add_task(_background_work)
        return {"ok": True}
    except Exception:
        logger.exception("Telegram webhook failed")
        return JSONResponse({"ok": False}, status_code=500)


@app.get("/")
async def health():
    started = await start_services()
    return {"status": "ok" if started else ("standby" if _database_ready and _preserve else "degraded"), "bot": BOT_NAME,
            "configured": _is_configured(), "database_configured": async_session is not None,
            "database_ready": _database_ready}


_section_title_cache: dict[str, tuple[float, str]] = {}
_courses_cache: dict[str, tuple[float, list]] = {}
CACHE_SECONDS = 60


@app.get("/webapp/section/{section_key}", response_class=HTMLResponse)
async def webapp_section(section_key: str):
    if not await start_services():
        raise HTTPException(status_code=503, detail="Bot is not configured yet.")
    username = await get_bot_username(bot)
    if section_key == "all":
        title = "All Courses"
    else:
        cached = _section_title_cache.get(section_key)
        if cached and time.monotonic() - cached[0] < 300:
            title = cached[1]
        else:
            async with async_session() as session:
                section = (await session.execute(select(Section).where(Section.key == section_key))).scalar_one_or_none()
            title = section.name if section else section_key.replace("_", " ").title()
            _section_title_cache[section_key] = (time.monotonic(), title)
    html = render_section_page(section_key, title, get_line(), username)
    return HTMLResponse(html, headers={"Cache-Control": "public, s-maxage=300, stale-while-revalidate=600"})


async def authorize_catalog(raw):
    from aiogram.utils.web_app import safe_parse_webapp_init_data
    from security import live_member, _is_banned
    try:
        if not raw or len(raw) > 8192:
            raise ValueError
        auth = safe_parse_webapp_init_data(BOT_TOKEN, raw)
        if not auth.user or not -30 <= time.time() - auth.auth_date.timestamp() <= 3600:
            raise ValueError
    except (TypeError, ValueError, KeyError, OverflowError):
        raise HTTPException(401, "Open this page again from Telegram") from None
    uid = auth.user.id
    if uid != ADMIN_ID:
        banned, member = await asyncio.gather(_is_banned(uid), live_member(bot, uid))
        if banned or not member:
            raise HTTPException(403, "Check your backup channel membership")
    return uid


@app.get("/api/courses")
async def api_courses(section_key: str, request: Request):
    if not await start_services():
        raise HTTPException(status_code=503, detail="Bot is not configured yet.")
    await authorize_catalog(request.headers.get("x-telegram-init-data", ""))
    headers = {"Cache-Control": "private, no-store", "Vary": "X-Telegram-Init-Data"}
    cached = _courses_cache.get(section_key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return JSONResponse(cached[1], headers=headers)
    async with async_session() as session:
        if section_key == "all":
            from sqlalchemy.orm import noload
            courses = (await session.scalars(select(Course).options(noload(Course.sections))
                       .where(Course.is_active.is_(True)).order_by(Course.id))).all()
        else:
            section = (await session.execute(select(Section).where(Section.key == section_key))).scalar_one_or_none()
            if not section:
                return JSONResponse([], headers=headers)
            all_sections = (await session.execute(select(Section))).scalars().all()
            children: dict = {}
            for row in all_sections:
                children.setdefault(row.parent_id, []).append(row)

            def collect_ids(root_id):
                ids = [root_id]
                for child in children.get(root_id, []):
                    ids.extend(collect_ids(child.id))
                return ids
            wanted = set(collect_ids(section.id))
            seen = {}
            for row in all_sections:
                if row.id in wanted:
                    for course in row.courses:
                        if course.is_active:
                            seen[course.id] = course
            courses = list(seen.values())
        payload = [{"id": c.id, "name": c.name, "faculty": c.faculty, "medium": c.medium,
                    "notes": c.notes, "price": float(c.price) if c.price is not None else None}
                   for c in courses]
    if len(_courses_cache) > 200:
        _courses_cache.clear()
    _courses_cache[section_key] = (time.monotonic(), payload)
    return JSONResponse(payload, headers=headers)


@app.get("/api/cron/maintenance")
async def maintenance(request: Request):
    auth = request.headers.get("authorization", "")
    expected = f"Bearer {CRON_SECRET}" if CRON_SECRET else ""
    if not expected or not hmac.compare_digest(auth, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not await start_services():
        raise HTTPException(status_code=503, detail="Configure BOT_TOKEN and DATABASE_URL first.")
    try:
        ran = await run_due_jobs(bot)
        processed = await process_scheduled_tasks(bot, limit=1500, budget=48.0)
        return {"ok": True, "jobs_started": ran, "processed_tasks": processed}
    except Exception as exc:
        logger.exception("Maintenance run failed")
        raise HTTPException(status_code=500, detail="Maintenance run failed; check Vercel function logs.") from exc
