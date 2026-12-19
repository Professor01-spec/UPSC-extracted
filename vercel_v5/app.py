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

import desk
import promotions
from ai import ai_available
import morning
import batches
import catalog_links
import shortcuts
import inbox
import dispatches
import support
import audit
import community
from pay import on_join_request
from community import GroupTrackerMiddleware
from config import (
    BACKUP_CHAT_ID, ADMIN_ID, BOT_NAME, BOT_TOKEN, CRON_SECRET, DATABASE_URL, WEBAPP_BASE_URL, WEBHOOK_SECRET,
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
dp.chat_join_request.register(on_join_request)
dp.include_router(promotions.router)
dp.include_router(desk.router)
dp.include_router(morning.router)
dp.include_router(batches.router)
dp.include_router(catalog_links.directory)
dp.include_router(catalog_links.router)
dp.include_router(shortcuts.router)
dp.include_router(inbox.router)
dp.include_router(dispatches.router)
dp.include_router(support.router)
dp.include_router(community.router)

ALLOWED_UPDATES = ["message", "callback_query", "my_chat_member", "chat_member", "chat_join_request"]
def menu(items):
    return [BotCommand(command=k, description=v) for k,v in items]

USER_COMMANDS = menu([("start","Home and support"), ("batchlist","Browse all batches"),
    ("mycourses","Open my batches"), ("saved","Saved batches"), ("today","Today’s revision plan"), ("community","Open public groups and channels"),("invite","Invite a study partner"), ("help","How to get help"),
    ("contact","Message the admin"), ("verify","Check channel access"),
    ("settings","Account and messages")])
ADMIN_COMMANDS = menu([("admin","Open admin desk"),("promo","Preview a cleaned course announcement"),("offer","Launch and announce an offer"),("offersections","Offer section keys"),("seats","Set actual capacity"),("profiles","Recent visitors"),("profile","Find a Telegram ID"),("aistatus","Check AI routing"),("batchoffer","Set 24h user discount"),("automation","Daily messages and cleanup"),("dailyoff","Pause daily messages"),("dailyon","Resume daily messages"),("catalog","Preview the batch list"),("map","Select a group for a batch"),("matches","Review suggested batch links"),("connections","Check connected groups and channels"),("links","Audit batch group links"),("setlink","Map a batch to a verified group"),("share","Share the community link"),("inbox","Reply to private messages"),
    ("broadcast","Draft an announcement"),("send","Publish the current draft"),
    ("cancel","Discard the draft"),("delivery","Broadcast delivery results"),
    ("stats","Audience and eligibility"),("groups","Connected groups"),
    ("exportall","Download private user CSV"),("ban","Restrict a user"),("unban","Restore access")])
GROUP_COMMANDS = menu([("batchlist","Open the batch list in private"),("help","Get private support"),("verify","Check channel membership")])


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
        if await claim_throttle("support_health_v4", 43200):
            async with async_session() as session:
                total, eligible, imported, blocked, groups = await dispatches.counts(session)
            me, member = await asyncio.gather(bot.get_me(), bot.get_chat_member(
                chat_id=BACKUP_CHAT_ID, user_id=bot.id, request_timeout=4), return_exceptions=True)
            logger.info("Verification channel_admin=%s webhook=%s pending=%d",
                        getattr(member, "status", None) in ("administrator","creator"),
                        current.url == webhook_url, current.pending_update_count)
            logger.info("Support saved=%d eligible=%d imported=%d blocked=%d groups=%d reads_all=%s",
                        total,eligible,imported,blocked,groups,getattr(me,"can_read_all_group_messages",None))
    except Exception as exc:
        logger.warning("Support check failed (%s)", type(exc).__name__)
    csig = hashlib.sha1(repr((ADMIN_ID, USER_COMMANDS, ADMIN_COMMANDS, GROUP_COMMANDS)).encode()).hexdigest()
    try:
        if await get_meta("commands_sig") != csig and await claim_throttle("commands_set", 30):
            await asyncio.gather(
                bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault()),
                bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeAllPrivateChats()),
                bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=ADMIN_ID)),
                bot.set_chat_menu_button(menu_button=MenuButtonCommands()),
                bot.set_chat_menu_button(chat_id=ADMIN_ID, menu_button=MenuButtonCommands()))
            await bot.set_my_commands(GROUP_COMMANDS, scope=BotCommandScopeAllGroupChats())
            group_commands = await bot.get_my_commands(scope=BotCommandScopeAllGroupChats())
            if [c.command for c in group_commands] != [c.command for c in GROUP_COMMANDS]:
                raise RuntimeError("Group commands not updated")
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


BOT_SHORT = "Browse batches, get support and invite study partners."
BOT_ABOUT = "Send a message or attachment for a private reply. Join the backup channel to verify access and manage your updates."


async def configure_profile() -> None:
    """Apply the support profile and default group rights once per change."""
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
        # Routes perform lazy startup after validating webhook credentials.
        yield
    finally:
        await bot.session.close()


app = FastAPI(title="UPSC Course Bot", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=800)

_bg_lock = asyncio.Lock()
_bg_last = 0.0


async def _background_work(force=False) -> None:
    """Opportunistic worker driven by normal traffic (cron is the regular driver)."""
    global _bg_last
    if not force and (time.monotonic() - _bg_last < 8 or _bg_lock.locked()):
        return
    async with _bg_lock:
        _bg_last = time.monotonic()
        try:
            if morning.in_window(morning.ist_now()):
                await morning.enqueue(bot)
            await process_scheduled_tasks(bot, limit=1200 if force else 300, budget=38 if force else 12)
        except Exception:
            logger.exception("Background work failed")


@app.post("/webhook")
async def telegram_webhook(request: Request, background_tasks: BackgroundTasks):
    if not _is_configured() or _preserve or os.getenv("VERCEL_ENV") == "preview":
        raise HTTPException(status_code=503, detail="Bot unavailable")
    supplied = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not WEBHOOK_SECRET or not hmac.compare_digest(supplied, WEBHOOK_SECRET):
        # Only Telegram knows the secret; this blocks forged updates (e.g. fake admin commands).
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        data = await request.json()
        update = Update.model_validate(data, context={"bot": bot})
        cb = update.callback_query
        early = bool(cb and cb.from_user.id != ADMIN_ID and not _started)
        if early:
            # On cold starts the spinner need not wait for database or menu setup.
            async def ack():
                try:
                    await bot.answer_callback_query(cb.id, request_timeout=2)
                    return True
                except Exception:
                    return False
            ready, early = await asyncio.gather(start_services(), ack())
        else:
            ready = await start_services()
        if not ready:
            return JSONResponse({"ok": False}, status_code=503)
        await dp.feed_update(bot, update, already_answered=early)
        cmd = ((update.message.text or "").split() or [""])[0].split("@")[0].lower() if update.message else ""
        background_tasks.add_task(_background_work, bool(update.message and update.message.chat.id == ADMIN_ID
                                                         and cmd in ("/send","/delivery","/offer")) or bool(cb and ((cb.from_user.id==ADMIN_ID and (cb.data or "").startswith("promo:yes:")) or (cb.data or "").startswith("enq:"))))
        return {"ok": True}
    except Exception:
        logger.exception("Telegram webhook failed")
        return JSONResponse({"ok": False}, status_code=500)


@app.get("/")
async def health():
    started = await start_services()
    if started:
        try:
            if await claim_throttle("edition_audit_v2",43200):
                entries,report=await catalog_links.inspect_catalog()
                logger.info("Catalog linked enrollment count %d",sum(owned for _,_,owned in entries))
                logger.info("Edition audit %s",dict(report))
                for i,c in enumerate(await asyncio.wait_for(catalog_links.scan(bot),12)):
                    logger.info("Catalog chat %d %s",i,{k:v for k,v in c.items() if k not in ("cid","title","username")})
            if await claim_throttle("morning_audit_v1",43200):
                async with async_session() as s:
                    users,groups=await dispatches.audience(s,"all")
                logger.info("Morning audit eligible=%d groups=%d secured=%s",len(users),len(groups),bool(CRON_SECRET))
            if await claim_throttle("catalog_verified_v3",43200):
                rows = await batches.catalog()
                logger.info("Catalog active=%d unique=%d categories=%d unclassified=%d",
                    len(rows),len({x["id"] for x in rows}),len({p[0][0] for x in rows for p in x["paths"]}),
                    sum(x["paths"]==[[["other","Other batches"]]] for x in rows))
                logger.info("Batch shortcuts %s",{key:sum(any(k==key for p in x["paths"] for k,_ in p) for x in rows)
                    for key in ("upsc_prelims","upsc_mains","test_series","upsc_optional","state_psc","net_jrf")})
            if await claim_throttle("group_access_check_v1", 43200):
                from collections import Counter
                states = Counter(status for _,status in await asyncio.wait_for(dispatches.check_groups(bot),8))
                logger.info("Group access admin=%d member=%d restricted=%d removed=%d unverified=%d",
                            *(states[k] for k in ("admin","member","restricted","removed","unverified")))
        except Exception as exc:
            logger.warning("Group check failed (%s)",type(exc).__name__)
    return {"status": "ok" if started else ("standby" if _database_ready and _preserve else "degraded"), "bot": BOT_NAME,
            "configured": _is_configured(), "database_configured": async_session is not None,
            "database_ready": _database_ready, "ai_configured": ai_available()}


_section_title_cache: dict[str, tuple[float, str]] = {}
CACHE_SECONDS = 60


@app.get("/webapp/section/{section_key}", response_class=HTMLResponse)
async def webapp_section(section_key: str):
    if not await start_services():
        raise HTTPException(status_code=503, detail="Bot is not configured yet.")
    username = await get_bot_username(bot)
    if section_key == "all":
        title = "Batch List"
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
    if uid!=ADMIN_ID:
        from security import _touch_user
        await _touch_user(auth.user)
    return uid


@app.post("/api/course-search")
async def course_search(request: Request):
    from course_assistant import search
    if not await start_services():
        raise HTTPException(503)
    uid = await authorize_catalog(request.headers.get("x-telegram-init-data", ""))
    import json
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 2048:
            raise HTTPException(413)
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Enter a search term.") from None
    term = body.get("query") if isinstance(body, dict) else None
    if not isinstance(term, str) or not 1 <= len(term.strip()) <= 240:
        raise HTTPException(422, "Use up to 240 characters.")
    matches = await search(term, batches.visible(await batches.catalog()), uid)
    return JSONResponse({"ids": [r["id"] for r in matches]}, headers={"Cache-Control":"private, no-store"})


@app.get("/api/profiles")
async def recent_profiles(request: Request, before: int = 0, user_id: int = 0):
    from database import User, UserCourse, CourseInterest
    from datetime import timedelta
    from sqlalchemy import func

    if not await start_services():
        raise HTTPException(503)
    if await authorize_catalog(request.headers.get("x-telegram-init-data", "")) != ADMIN_ID:
        raise HTTPException(403)
    if not (0 <= before < 2**63 and 0 <= user_id < 2**63):
        raise HTTPException(422)
    query = select(User).where(User.last_seen_at.is_not(None))
    if user_id:
        query = query.where(User.id == user_id)
    if before:
        query = query.where(User.id < before)
    async with async_session() as s:
        users = list(await s.scalars(query.order_by(User.id.desc()).limit(26)))
        data = [dict(id=str(u.id), name=u.first_name or "Student",
                     seen=(u.last_seen_at+timedelta(minutes=330)).strftime("%d %b %Y %H:%M")) for u in users[:25]]
        if user_id and data:
            data[0]["enrolled"] = await s.scalar(select(func.count(func.distinct(UserCourse.course_id))).where(UserCourse.user_id == user_id))
            ids = list(await s.scalars(select(CourseInterest.course_id).where(CourseInterest.user_id == user_id)
                                       .order_by(CourseInterest.created_at.desc()).limit(10)))
            courses = {row["id"]: row["code"] for row in await batches.catalog()}
            data[0]["enquiries"] = [courses[c] for c in ids if c in courses]
    return JSONResponse({"users": data, "next": data[-1]["id"] if len(users)>25 else None},
                        headers={"Cache-Control":"private, no-store", "Vary":"X-Telegram-Init-Data"})


@app.post("/api/reviews/{cid}")
async def review(cid: int, rating: int, request: Request):
    from database import Order, Feedback
    from sqlalchemy.dialects.postgresql import insert
    from datetime import datetime
    if not await start_services():
        raise HTTPException(503)
    uid = await authorize_catalog(request.headers.get("x-telegram-init-data", ""))
    if not 1 <= rating <= 5:
        raise HTTPException(422, "Choose 1 to 5 stars.")
    async with async_session.begin() as s:
        order = await s.scalar(select(Order.id).where(Order.course_id == cid, Order.user_id == uid,
            Order.status.in_(("approved","paid"))).order_by(Order.id.desc()).limit(1).with_for_update())
        if order is None:
            raise HTTPException(403, "A verified purchase is needed.")
        values = dict(user_id=uid, course_id=cid, rating=rating, created_at=datetime.utcnow())
        await s.execute(insert(Feedback).values(order_id=order, **values)
                        .on_conflict_do_update(index_elements=[Feedback.order_id], set_=values))
    return JSONResponse({"saved": True}, headers={"Cache-Control":"private, no-store"})


@app.post("/api/enquire/{cid}")
async def enquiry(cid:int,price:float,request:Request,background_tasks:BackgroundTasks):
    if not await start_services(): raise HTTPException(503)
    uid=await authorize_catalog(request.headers.get("x-telegram-init-data",""))
    if uid==ADMIN_ID: raise HTTPException(403)
    result=await desk.enquire(uid,cid,price)
    if result.startswith("Request sent"):
        background_tasks.add_task(_background_work,True)
    return JSONResponse({"message":result},headers={"Cache-Control":"no-store"})


@app.get("/api/courses")
async def api_courses(section_key: str, request: Request):
    if not await start_services():
        raise HTTPException(status_code=503, detail="Bot is not configured yet.")
    uid = await authorize_catalog(request.headers.get("x-telegram-init-data", ""))
    headers = {"Cache-Control": "private, no-store", "Vary": "X-Telegram-Init-Data"}
    headers["X-Profile-ID"]=str(uid)
    headers["X-Server-Time-Ms"]=str(round(time.time()*1000))
    if uid==ADMIN_ID: headers["X-Desk"]="admin"
    rows = await batches.catalog()
    if section_key != "all":
        rows = [r for r in rows if any(k==section_key for path in r["paths"] for k,_ in path)]
    return JSONResponse(await batches.priced(batches.visible(rows),uid), headers=headers)


@app.get("/api/brochure/{cid}/{number}")
async def brochure_page(cid: int, number: int, request: Request, variant: int = 0):
    from brochure import preview
    if not await start_services():
        raise HTTPException(503)
    uid = await authorize_catalog(request.headers.get("x-telegram-init-data", ""))
    item = next((x for x in batches.visible(await batches.catalog()) if x["id"]==cid),None)
    if not item:
        raise HTTPException(404)
    return await preview(item["code"],number,uid,variant)


@app.get("/api/cron/morning")
@app.get("/api/cron/recovery")
@app.get("/api/cron/night")
@app.get("/api/cron/maintenance")
async def maintenance(request: Request):
    auth = request.headers.get("authorization", "")
    expected = f"Bearer {CRON_SECRET}" if CRON_SECRET else ""
    if not expected or not hmac.compare_digest(auth, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not await start_services():
        raise HTTPException(status_code=503, detail="Configure BOT_TOKEN and DATABASE_URL first.")
    try:
        queued = await morning.enqueue(bot)
        ran = await run_due_jobs(bot)
        processed = await process_scheduled_tasks(bot, limit=1500, budget=38.0)
        return {"ok": True, "morning_queued":queued, "jobs_started": ran, "processed_tasks": processed}
    except Exception as exc:
        logger.exception("Maintenance run failed")
        raise HTTPException(status_code=500, detail="Maintenance run failed; check Vercel function logs.") from exc
