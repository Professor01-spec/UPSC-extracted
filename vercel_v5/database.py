"""
Database: models, engine, one-time bootstrap (schema + seed) and catalog sync.

Speed note: the schema/seed bootstrap used to run on EVERY serverless cold start.
It now runs only when SCHEMA_VERSION changes (guarded by a Postgres advisory lock so
concurrent cold starts can't race), so a normal cold start costs a single query.
"""
import asyncio
import hashlib
import logging
import time
import uuid
from datetime import datetime, date

from sqlalchemy import (
    Column, Integer, BigInteger, String, Text, Boolean, ForeignKey, Date,
    DateTime, Table, Numeric, select, Index, text, update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import relationship, declarative_base
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateTable, CreateIndex
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.exc import ArgumentError

from config import DATABASE_URL
from course_seed_data import COURSE_SEED

log = logging.getLogger(__name__)
Base = declarative_base()
_FALSE = text("false")

course_sections = Table(
    "course_sections",
    Base.metadata,
    Column("course_id", Integer, ForeignKey("courses.id", ondelete="CASCADE"), primary_key=True),
    Column("section_id", Integer, ForeignKey("sections.id", ondelete="CASCADE"), primary_key=True),
)


class Section(Base):
    __tablename__ = "sections"

    id = Column(Integer, primary_key=True)
    key = Column(String(80), nullable=False, unique=True)
    name = Column(String(120), nullable=False)
    emoji = Column(String(10), default="📘")
    parent_id = Column(Integer, ForeignKey("sections.id"), nullable=True)
    sort_order = Column(Integer, default=0)
    is_active = Column(Boolean, default=True)

    courses = relationship("Course", secondary=course_sections, back_populates="sections", lazy="selectin")


class Course(Base):
    __tablename__ = "courses"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    faculty = Column(String(150), default="")
    medium = Column(String(50), default="")
    notes = Column(Text, default="")
    price = Column(Numeric(10, 2), nullable=True)   # NULL = "Coming Soon"
    group_link = Column(String(300), nullable=True)
    is_trending = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)
    is_custom = Column(Boolean, nullable=False, default=False, server_default=text("false"))  # added by admin, never auto-hidden by seed sync
    created_at = Column(DateTime, default=datetime.utcnow)

    sections = relationship("Section", secondary=course_sections, back_populates="courses", lazy="selectin")




class User(Base):
    __tablename__ = "users"

    id = Column(BigInteger, primary_key=True)
    username = Column(String(100), nullable=True)
    first_name = Column(String(150), nullable=True)
    joined_at = Column(DateTime, default=datetime.utcnow)
    is_banned = Column(Boolean, default=False)
    has_joined_backup_channel = Column(Boolean, default=False)
    # --- community / retention fields ---
    last_seen_at = Column(DateTime, nullable=True)
    referred_by = Column(BigInteger, nullable=True)
    winback_at = Column(DateTime, nullable=True)
    legacy_pending = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    bot_blocked = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    daily_optout = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    backup_checked_at = Column(DateTime, nullable=True)   # last live check of backup-group membership
    stage = Column(String(12), nullable=True)      # prelims / mains / statepsc / net
    medium = Column(String(8), nullable=True)      # hindi / english


class LegacyProfile(Base):
    __tablename__ = "legacy_profiles"
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    sealed = Column(Text, nullable=False)


class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id"), nullable=False)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False)
    status = Column(String(20), default="pending")
    submission_type = Column(String(10), default="text")
    submission_content = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    decided_at = Column(DateTime, nullable=True)
    method = Column(String(12), nullable=False, default="gift", server_default=text("'gift'"))  # gift/upi/online
    expected_amount = Column(Integer, nullable=True)
    verify_note = Column(Text, nullable=True)
    auto_approved = Column(Boolean, nullable=False, default=False, server_default=text("false"))


class UserCourse(Base):
    __tablename__ = "user_courses"

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id"), nullable=False)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False)
    granted_at = Column(DateTime, default=datetime.utcnow)


class UserActivity(Base):
    __tablename__ = "user_activity"

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id"), nullable=False)
    step = Column(String(200), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class InboxItem(Base):
    __tablename__ = "support_inbox"
    __table_args__ = (Index("uq_support_source", "user_id", "source_id", unique=True),)
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source_id = Column(BigInteger, nullable=False)
    label = Column(String(100), nullable=False)
    username = Column(String(100))
    body = Column(Text, nullable=False)
    kind = Column(String(40), nullable=False)
    header_id = Column(BigInteger, unique=True)
    copy_id = Column(BigInteger, unique=True)
    delivered = Column(Boolean, nullable=False, default=False)
    closed = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ContactMessage(Base):
    __tablename__ = "contact_messages"

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id"), nullable=False)
    direction = Column(String(10), nullable=False)  # "in" (user->admin) or "out" (admin->user)
    content = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ConnectedChat(Base):
    """Every group / supergroup / channel the bot knows about (auto-synced)."""
    __tablename__ = "connected_chats"

    id = Column(BigInteger, primary_key=True)
    type = Column(String(50))  # 'group', 'supergroup' or 'channel'
    added_at = Column(DateTime, default=datetime.utcnow)
    title = Column(String(255), nullable=True)
    is_admin = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    is_active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    invite_link = Column(String(300), nullable=True)
    updated_at = Column(DateTime, nullable=True)


class Dispatch(Base):
    __tablename__ = "broadcast_runs"
    id = Column(BigInteger, primary_key=True, autoincrement=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    total = Column(Integer, nullable=False)
    sent = Column(Integer, default=0, nullable=False)
    failed = Column(Integer, default=0, nullable=False)
    skipped = Column(Integer, default=0, nullable=False)


class ScheduledTask(Base):
    """Durable timer queue; safe across stateless/serverless function instances."""
    __tablename__ = "scheduled_tasks"
    __table_args__ = (Index("ix_scheduled_tasks_run_at", "run_at"),)
    id = Column(Integer, primary_key=True, autoincrement=True)
    task_type = Column(String(40), nullable=False)
    chat_id = Column(BigInteger, nullable=False)
    message_id = Column(BigInteger, nullable=True)
    payload = Column(Text, nullable=True)
    run_at = Column(DateTime, nullable=False)
    dedupe_key = Column(String(240), nullable=True, unique=True)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class FSMRecord(Base):
    """Persistent aiogram FSM state shared across Vercel cold starts."""
    __tablename__ = "fsm_records"
    key = Column(String(240), primary_key=True)
    state = Column(Text, nullable=True)
    data = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class PromoCode(Base):
    """Persistent promo codes. owner_id / uses_left make referral rewards single-use."""
    __tablename__ = "promo_codes"
    code = Column(String(80), primary_key=True)
    discount = Column(Integer, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    owner_id = Column(BigInteger, nullable=True)
    uses_left = Column(Integer, nullable=True)  # NULL = unlimited


class DailyTaskRun(Base):
    """One-run-per-day lease/idempotency record for scheduled broadcasts and backups."""
    __tablename__ = "daily_task_runs"
    task_name = Column(String(80), primary_key=True)
    run_date = Column(String(10), nullable=True)
    status = Column(String(20), nullable=False, default="pending")
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)


class AppMeta(Base):
    """Tiny key/value store: schema version, webhook signature, toggles, throttles."""
    __tablename__ = "app_meta"
    key = Column(String(120), primary_key=True)
    value = Column(Text, nullable=True)


class StudyCheckin(Base):
    """One row per user per IST day the user pressed 'Aaj padha'."""
    __tablename__ = "study_checkins"
    user_id = Column(BigInteger, primary_key=True)
    day = Column(Date, primary_key=True)


class StudyStreak(Base):
    __tablename__ = "study_streaks"
    user_id = Column(BigInteger, primary_key=True)
    current = Column(Integer, nullable=False, default=0)
    best = Column(Integer, nullable=False, default=0)
    total_days = Column(Integer, nullable=False, default=0)
    last_checkin = Column(Date, nullable=True)
    freezes = Column(Integer, nullable=False, default=0, server_default=text("0"))  # missed-day savers


class Referral(Base):
    __tablename__ = "referrals"
    id = Column(Integer, primary_key=True)
    referrer_id = Column(BigInteger, nullable=False, index=True)
    referred_id = Column(BigInteger, nullable=False, unique=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class GroupEvent(Base):
    """Join / leave / strike log used for admin alerts and spam strikes."""
    __tablename__ = "group_events"
    __table_args__ = (Index("ix_group_events_chat_time", "chat_id", "created_at"),)
    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False)
    user_id = Column(BigInteger, nullable=True)
    event = Column(String(20), nullable=False)  # join / leave / removed / strike
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Offer(Base):
    """Discount the AI granted to one student for one course (enforced caps, expires, single use)."""
    __tablename__ = "offers"
    user_id = Column(BigInteger, primary_key=True)
    course_id = Column(Integer, primary_key=True)
    amount_off = Column(Integer, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class PaymentFingerprint(Base):
    """Hashes of codes / UTRs / screenshots so the same proof can never be used twice."""
    __tablename__ = "payment_fingerprints"
    key = Column(String(100), primary_key=True)
    order_id = Column(Integer, nullable=True)
    user_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class PyqQuestion(Base):
    __tablename__ = "pyq_questions"
    id = Column(Integer, primary_key=True)
    qid = Column(String(60), unique=True, nullable=False)
    year = Column(Integer, nullable=False, index=True)
    qno = Column(Integer, nullable=True)
    subject = Column(String(80), nullable=False, index=True)
    theme = Column(String(160), nullable=True, index=True)
    text = Column(Text, nullable=False)
    opt_a = Column(Text, nullable=False)
    opt_b = Column(Text, nullable=False)
    opt_c = Column(Text, nullable=False)
    opt_d = Column(Text, nullable=False)
    answer = Column(String(1), nullable=False)       # A-D (cancelled questions are not imported)
    explanation = Column(Text, nullable=True)
    hindi = Column(Text, nullable=True)              # JSON {"q","a","b","c","d"} from the Hindi Translation column
    difficulty = Column(String(20), nullable=True)


class PyqSession(Base):
    """One practice attempt."""
    __tablename__ = "pyq_sessions"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    kind = Column(String(12), nullable=False)        # year/subject/topic/mistakes/saved
    label = Column(String(160), nullable=True)
    qids = Column(Text, nullable=False)              # JSON list of PyqQuestion.id
    answers = Column(Text, nullable=False, default="{}")   # JSON {question id: "A"}
    status = Column(String(10), nullable=False, default="active")   # active / done
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    deadline = Column(DateTime, nullable=True)
    score = Column(Integer, nullable=True)            # stored x100 (e.g. 133 = 1.33 marks) to avoid floats
    correct = Column(Integer, nullable=True)
    wrong = Column(Integer, nullable=True)
    skipped = Column(Integer, nullable=True)
    mock_id = Column(Integer, nullable=True, index=True)


class PyqSeen(Base):
    """Questions a student has already attempted (new practice sets prefer unseen questions)."""
    __tablename__ = "pyq_seen"
    user_id = Column(BigInteger, primary_key=True)
    question_id = Column(Integer, primary_key=True)


class PyqBookmark(Base):
    __tablename__ = "pyq_bookmarks"
    user_id = Column(BigInteger, primary_key=True)
    question_id = Column(Integer, primary_key=True)


class PyqMistake(Base):
    __tablename__ = "pyq_mistakes"
    user_id = Column(BigInteger, primary_key=True)
    question_id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Note(Base):
    __tablename__ = "notes"
    id = Column(Integer, primary_key=True)
    tag = Column(String(40), nullable=False, index=True)
    title = Column(String(160), nullable=False)
    file_id = Column(String(300), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id = Column(Integer, primary_key=True)
    action = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class GroupDay(Base):
    """Per-group daily activity counters for /groupstats."""
    __tablename__ = "group_days"
    chat_id = Column(BigInteger, primary_key=True)
    day = Column(Date, primary_key=True)
    messages = Column(Integer, nullable=False, default=0)
    relevant = Column(Integer, nullable=False, default=0)
    offtopic = Column(Integer, nullable=False, default=0)
    flagged = Column(Integer, nullable=False, default=0)


class CourseRequest(Base):
    """A student asked for something the catalogue does not have. The admin is told; the student is
    notified automatically when a matching course is added."""
    __tablename__ = "course_requests"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    text = Column(Text, nullable=False)
    notified = Column(Boolean, nullable=False, default=False, server_default=_FALSE)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class GroupSetting(Base):
    """Per-group rules, focus (used by AI moderation), join captcha and link policy."""
    __tablename__ = "group_settings"
    chat_id = Column(BigInteger, primary_key=True)
    rules = Column(Text, nullable=True)
    focus = Column(Text, nullable=True)
    captcha = Column(Boolean, nullable=False, default=False, server_default=_FALSE)
    linkpolicy = Column(String(10), nullable=False, default="normal", server_default=text("'normal'"))


class HelperPoint(Base):
    """+1 when a member reacts positively to another member's helpful message."""
    __tablename__ = "helper_points"
    chat_id = Column(BigInteger, primary_key=True)
    user_id = Column(BigInteger, primary_key=True)
    day = Column(Date, primary_key=True)
    points = Column(Integer, nullable=False, default=0)


class MsgAuthor(Base):
    """Who wrote a recent group message (Telegram's reaction update does not say), kept for 3 days."""
    __tablename__ = "msg_authors"
    chat_id = Column(BigInteger, primary_key=True)
    message_id = Column(BigInteger, primary_key=True)
    user_id = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class GroupWarn(Base):
    __tablename__ = "group_warns"
    chat_id = Column(BigInteger, primary_key=True)
    user_id = Column(BigInteger, primary_key=True)
    count = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class PayIntent(Base):
    """A student chose gift card / UPI but has not finished: they get one reminder."""
    __tablename__ = "pay_intents"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    course_id = Column(Integer, nullable=False)
    method = Column(String(10), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    reminded = Column(Boolean, nullable=False, default=False, server_default=_FALSE)


class AiGap(Base):
    """Questions the AI could not answer (shown by /aigaps so the admin can teach it)."""
    __tablename__ = "ai_gaps"
    id = Column(Integer, primary_key=True)
    text = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AiMessage(Base):
    """Short rolling memory of each user's chat with the AI assistant."""
    __tablename__ = "ai_messages"
    __table_args__ = (Index("ix_ai_messages_user_time", "user_id", "created_at"),)
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False)
    role = Column(String(12), nullable=False)          # user / assistant
    content = Column(Text, nullable=False)
    handoff = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Feedback(Base):
    __tablename__ = "feedback"
    order_id = Column(Integer, primary_key=True, autoincrement=False)
    user_id = Column(BigInteger, nullable=False)
    course_id = Column(Integer, nullable=True)
    rating = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CourseInterest(Base):
    """Who opened which course's buy screen (used for price-drop alerts)."""
    __tablename__ = "course_interest"
    user_id = Column(BigInteger, primary_key=True)
    course_id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class QuizPoll(Base):
    __tablename__ = "quiz_polls"
    poll_id = Column(String(64), primary_key=True)
    chat_id = Column(BigInteger, nullable=False)
    correct_option = Column(Integer, nullable=False)
    day_key = Column(String(10), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class QuizAnswer(Base):
    __tablename__ = "quiz_answers"
    poll_id = Column(String(64), primary_key=True)
    user_id = Column(BigInteger, primary_key=True)
    is_correct = Column(Boolean, nullable=False, default=False)
    week_key = Column(String(10), nullable=False, index=True)
    name = Column(String(60), nullable=True)


# ---------------- engine / session ----------------
def _normalise_database_url(url: str) -> tuple[str, dict]:
    """Return (SQLAlchemy asyncpg URL, connect_args). Handles Neon/Supabase/Railway URLs."""
    if not url:
        return "", {}
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]
    parsed = make_url(url)
    if parsed.drivername != "postgresql+asyncpg" or not parsed.host or not parsed.database:
        raise ValueError("Expected a PostgreSQL connection URL")
    query = dict(parsed.query)
    connect_args: dict = {}
    # asyncpg does not understand these libpq-only options (Neon adds channel_binding).
    for bad in ("channel_binding", "options", "target_session_attrs"):
        query.pop(bad, None)
    sslmode = query.pop("sslmode", None)
    if sslmode and sslmode != "disable" and "ssl" not in query:
        connect_args["ssl"] = True
    parsed = parsed.difference_update_query(set(parsed.query) - set(query))
    host = (parsed.host or "").lower()
    # PgBouncer / pooler endpoints (Supabase 6543, Neon -pooler) break prepared statements.
    if "pooler" in host or parsed.port == 6543:
        connect_args["statement_cache_size"] = 0
        connect_args["prepared_statement_name_func"] = lambda: f"__asyncpg_{uuid.uuid4()}__"
    return parsed.render_as_string(hide_password=False), connect_args


try:
    _db_url, _connect_args = _normalise_database_url(DATABASE_URL)
    engine = (
        create_async_engine(
            _db_url,
            hide_parameters=True,
            pool_size=3,
            max_overflow=2,
            pool_pre_ping=True,
            pool_recycle=240,
            connect_args=_connect_args,
        )
        if _db_url else None
    )
except (ArgumentError, ValueError):
    # SQLAlchemy parse exceptions may contain the password. Never log them.
    logging.error("Invalid DATABASE_URL. Set a PostgreSQL connection URI.")
    engine = None
async_session = async_sessionmaker(engine, expire_on_commit=False) if engine else None


step_hook = None   # set by feed.py: async callable(user_id, step)


async def log_step(user_id: int, step: str):
    try:
        async with async_session() as session:
            session.add(UserActivity(user_id=user_id, step=step))
            await session.commit()
    except Exception:
        pass
    if step_hook is not None:
        try:
            await step_hook(user_id, step)
        except Exception:
            pass


# ---------------- app_meta helpers ----------------
async def get_meta(key: str, default: str | None = None) -> str | None:
    async with async_session() as session:
        row = await session.get(AppMeta, key)
        return row.value if row and row.value is not None else default


async def set_meta(key: str, value: str) -> None:
    stmt = pg_insert(AppMeta).values(key=key, value=value)
    stmt = stmt.on_conflict_do_update(index_elements=[AppMeta.key], set_={"value": value})
    async with async_session() as session:
        await session.execute(stmt)
        await session.commit()


async def claim_throttle(key: str, seconds: int) -> bool:
    """True only if `key` has not been claimed in the last `seconds` (cross-instance)."""
    now = time.time()
    stmt = text(
        "INSERT INTO app_meta (key, value) VALUES (:k, :now) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value "
        "WHERE CAST(app_meta.value AS DOUBLE PRECISION) < :cutoff RETURNING key"
    )
    async with async_session() as session:
        res = await session.execute(stmt, {"k": f"thr:{key}"[:120], "now": str(now), "cutoff": now - seconds})
        claimed = res.first() is not None
        await session.commit()
        return claimed



_ALTERS = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS legacy_pending BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS winback_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS bot_blocked BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS daily_optout BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE courses ADD COLUMN IF NOT EXISTS is_custom BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS stage VARCHAR(12)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS backup_checked_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS medium VARCHAR(8)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS method VARCHAR(12) NOT NULL DEFAULT 'gift'",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS expected_amount INTEGER",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS verify_note TEXT",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS auto_approved BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE connected_chats ADD COLUMN IF NOT EXISTS title VARCHAR(255)",
    "ALTER TABLE connected_chats ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE connected_chats ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE connected_chats ADD COLUMN IF NOT EXISTS invite_link VARCHAR(300)",
    "ALTER TABLE connected_chats ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP",
    "ALTER TABLE study_streaks ADD COLUMN IF NOT EXISTS freezes INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE promo_codes ADD COLUMN IF NOT EXISTS owner_id BIGINT",
    "ALTER TABLE promo_codes ADD COLUMN IF NOT EXISTS uses_left INTEGER",
    "CREATE INDEX IF NOT EXISTS ix_users_last_seen ON users (last_seen_at)",
]

_seed_hash = hashlib.sha1(repr(COURSE_SEED).encode()).hexdigest()[:10]
SCHEMA_VERSION = "v17"          # bump when tables/columns change
SEED_VERSION = _seed_hash      # changes only when course_seed_data.py changes
_ready = False
_ready_lock = asyncio.Lock()


async def ensure_ready() -> None:
    """Fast path: one query. Slow path (schema/seed changed): runs once under an advisory lock."""
    global _ready
    if _ready:
        return
    async with _ready_lock:
        if _ready:
            return
        if engine is None:
            raise RuntimeError("DATABASE_URL is missing; configure it in Vercel Environment Variables.")
        schema, seed = None, None
        try:
            async with async_session() as session:
                versions = dict((await session.execute(
                    select(AppMeta.key, AppMeta.value).where(AppMeta.key.in_(["schema_version", "seed_version"]))
                )).all())
                schema, seed = versions.get("schema_version"), versions.get("seed_version")
        except ProgrammingError as exc:
            if getattr(exc.orig, "sqlstate", None) != "42P01":
                raise  # only a missing app_meta table means a fresh database
        if schema != SCHEMA_VERSION or seed != SEED_VERSION:
            await _bootstrap()
        _ready = True


PREMIUM_NAME = "Premium Pass: PYQ Practice + Live Mocks (30 days)"   # retired product: hidden if an old deploy created it


async def retire_premium_course() -> None:
    async with async_session() as session:
        await session.execute(update(Course).where(Course.name == PREMIUM_NAME).values(is_active=False))
        await session.commit()


async def _bootstrap() -> None:
    # A transaction-scoped lock is released even on serverless cancellation.
    async with engine.begin() as lock_conn:
        await lock_conn.execute(text("SELECT pg_advisory_xact_lock(7272727)"))
        # Batch static metadata DDL in one asyncpg round trip. No user input.
        tables = Base.metadata.sorted_tables
        statements = [CreateTable(t, if_not_exists=True) for t in tables]
        indexes = [CreateIndex(idx, if_not_exists=True) for t in tables for idx in t.indexes]
        ddl = [str(stmt.compile(dialect=engine.dialect)) for stmt in statements]
        ddl.extend(_ALTERS)
        ddl.extend(str(idx.compile(dialect=engine.dialect)) for idx in indexes)
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))  # start the DB transaction before driver access
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(";".join(ddl))
        await set_meta("schema_version", SCHEMA_VERSION)
        if await get_meta("seed_version") != SEED_VERSION:
            await seed_sections()
            await seed_courses()
            await sync_catalog()
            await migrate_v3()
            await set_meta("seed_version", SEED_VERSION)
        await retire_premium_course()
        log.info("Database bootstrap finished (%s / %s)", SCHEMA_VERSION, SEED_VERSION)


# ---------------- initial section tree ----------------
def _slug(s: str) -> str:
    return s.lower().replace(" ", "_").replace("&", "and").replace("/", "_")


OPTIONAL_SUBJECTS = [
    "Anthropology", "PSIR", "Sociology", "History", "Geography", "Philosophy",
    "Public Administration", "Psychology", "Commerce & Accountancy",
    "Hindi Literature", "Mathematics", "Economics", "Law", "Forestry",
    "Geology", "Agriculture",
]

SECTION_TREE = {
    ("upsc", "UPSC", "🏛"): [
        ("upsc_foundation", "Foundation", "⌂"),
        ("upsc_csat", "CSAT", "🧮"),
        ("upsc_pyq", "PYQ / Answer Practice", "🗂"),
        ("upsc_crash", "Crash Course", "⚡"),
        ("upsc_ca", "Current Affairs", "📰"),
    ],
    ("prelims_mains", "Prelims & Mains Course", "♛"): [
        ("upsc_prelims", "Prelims Specific", "◎"),
        ("upsc_mains", "Mains Specific", "♛"),
    ],
    ("test_series", "Test Series", "📝"): [
        ("upsc_ts_prelims", "Prelims Test Series", "📝"),
        ("upsc_ts_mains", "Mains Test Series", "📝"),
    ],
    ("subject_specific", "Subject Specific Course", "🧑‍🏫"): [
        ("subj_economy", "Economics (incl. Mrunal)", "💹"),
        ("subj_geography", "Geography (incl. Sudarshan Gujjar)", "🗺"),
        ("subj_polity", "Polity & Governance (incl. Jatin Gupta)", "🏛"),
        ("subj_environment_scitech", "Environment + Sci-Tech", "🌱"),
        ("subj_history", "History", "📜"),
        ("subj_ir", "International Relations", "🌐"),
        ("subj_public_admin", "Public Administration", "🏢"),
        ("upsc_ethics", "Ethics (GS-4)", "⚖️"),
        ("upsc_essay", "Essay", "✍️"),
        ("upsc_subject_specific", "Other Subject Courses", "📚"),
    ],
    ("upsc_optional", "UPSC Optional", "📗"): [
        (f"optional_{_slug(s)}", s, "📗") for s in OPTIONAL_SUBJECTS
    ],
    ("state_psc", "All State PSC", "🏢"): [
        ("uppsc", "UPPSC", "🏢"),
        ("bpsc", "BPSC", "🏢"),
        ("rpsc", "RPSC", "🏢"),
        ("jpsc", "JPSC", "🏢"),
        ("ukpsc", "UKPSC", "🏢"),
    ],
    ("net_jrf", "NET / JRF", "🎓"): [
        ("net_jrf_all", "All Subjects", "🎓"),
    ],
    ("combo", "Combo Deals & Bundles", "🎁"): [
        ("combo_deals", "Combo Deals", "🎁"),
    ],
    ("other", "Other Courses", "📦"): [
        ("other_misc", "Miscellaneous", "📦"),
    ],
}


async def seed_sections():
    async with async_session() as session:
        existing = (await session.execute(select(Section))).scalars().first()
        if existing:
            return
        parents = [Section(key=k, name=n, emoji=e) for k, n, e in SECTION_TREE]
        session.add_all(parents)
        await session.flush()
        for top, children in zip(parents, SECTION_TREE.values()):
            for key, name, emoji in children:
                session.add(Section(key=key, name=name, emoji=emoji, parent_id=top.id))
        await session.commit()


async def seed_courses():
    async with async_session() as session:
        existing = (await session.execute(select(Course))).scalars().first()
        if existing:
            return
        result = await session.execute(select(Section))
        sections_by_key = {s.key: s for s in result.scalars().all()}

        for name, faculty, medium, notes, price, section_keys, batch_id in COURSE_SEED:
            course = Course(name=name, faculty=faculty, medium=medium, notes=notes, price=price)
            for key in section_keys:
                sec = sections_by_key.get(key)
                if sec:
                    course.sections.append(sec)
            session.add(course)
        await session.commit()



# ---------------- v2 migration (safe on existing/deployed DBs) ----------------
NEW_TOP_SECTIONS = [
    ("prelims_mains", "Prelims & Mains Course", "♛"),
    ("test_series", "Test Series", "📝"),
    ("subject_specific", "Subject Specific Course", "🧑‍🏫"),
]

NEW_SUBJECT_CHILDREN = [
    ("subj_economy", "Economics (incl. Mrunal)", "💹"),
    ("subj_geography", "Geography (incl. Sudarshan Gujjar)", "🗺"),
    ("subj_polity", "Polity & Governance (incl. Jatin Gupta)", "🏛"),
    ("subj_environment_scitech", "Environment + Sci-Tech", "🌱"),
    ("subj_history", "History", "📜"),
    ("subj_ir", "International Relations", "🌐"),
    ("subj_public_admin", "Public Administration", "🏢"),
]

REPARENT = [
    ("upsc_prelims", "prelims_mains"),
    ("upsc_mains", "prelims_mains"),
    ("upsc_ts_prelims", "test_series"),
    ("upsc_ts_mains", "test_series"),
    ("upsc_ethics", "subject_specific"),
    ("upsc_essay", "subject_specific"),
    ("upsc_subject_specific", "subject_specific"),
]

KEYWORD_SECTION_MAP = [
    (["mrunal", "economy", "economics", "pcb", "shivin", "jayant", "aditya kaliya",
      "basava", "rishi jain", "bookstawa"], "subj_economy"),
    (["geography", "gujjar", "gurjar", "thapa", "himanshu"], "subj_geography"),
    (["polity", "governance", "jatin gupta", "sidharth arora", "laxmikanth"], "subj_polity"),
    (["environment", "sci-tech", "sci & tech", "science", "ecology", "pmf",
      "cp kaushik", "ravi agrahari"], "subj_environment_scitech"),
    (["history"], "subj_history"),
    (["international relations", "ir ", "chetan"], "subj_ir"),
    (["public administration", "pub ad"], "subj_public_admin"),
]

EXPLICIT_NEW_COURSES = [
    ("Polity & Governance — Jatin Gupta", "Jatin Gupta", "", "", None, ["subj_polity"]),
]



async def sync_catalog():
    """Structure fixes + seed sync. Runs only when the schema/seed version changes.

    Unlike the old per-cold-start migration this never un-hides courses an admin hid and
    never hides courses an admin created (is_custom)."""
    async with async_session() as session:
        result = await session.execute(select(Section))
        sections = {s.key: s for s in result.scalars().all()}
        if not sections:
            return

        changed = False
        for key, name, emoji in NEW_TOP_SECTIONS:
            if key not in sections:
                sec = Section(key=key, name=name, emoji=emoji, parent_id=None)
                session.add(sec)
                await session.flush()
                sections[key] = sec
                changed = True

        for key, name, emoji in NEW_SUBJECT_CHILDREN:
            if key not in sections:
                parent = sections["subject_specific"]
                sec = Section(key=key, name=name, emoji=emoji, parent_id=parent.id)
                session.add(sec)
                await session.flush()
                sections[key] = sec
                changed = True

        for child_key, new_parent_key in REPARENT:
            child = sections.get(child_key)
            parent = sections.get(new_parent_key)
            if child and parent and child.parent_id != parent.id:
                child.parent_id = parent.id
                changed = True
        if changed:
            await session.commit()

        result = await session.execute(select(Course))
        db_courses = result.scalars().all()

        catchall = sections.get("upsc_subject_specific")
        if catchall:
            for course in db_courses:
                if not any(s.key == "upsc_subject_specific" for s in course.sections):
                    continue
                haystack = f"{course.name} {course.faculty}".lower()
                existing_keys = {s.key for s in course.sections}
                for keywords, target_key in KEYWORD_SECTION_MAP:
                    if target_key in existing_keys:
                        continue
                    if any(kw in haystack for kw in keywords):
                        target_sec = sections.get(target_key)
                        if target_sec:
                            course.sections.append(target_sec)
            await session.commit()

        existing_names = {c.name for c in db_courses}
        for name, faculty, medium, notes, price, section_keys in EXPLICIT_NEW_COURSES:
            if name in existing_names:
                continue
            course = Course(name=name, faculty=faculty, medium=medium, notes=notes, price=price)
            for key in section_keys:
                sec = sections.get(key)
                if sec:
                    course.sections.append(sec)
            session.add(course)
            existing_names.add(name)
        await session.commit()

        result = await session.execute(select(Course))
        db_courses = result.scalars().all()
        seed_dict = {}
        for name, faculty, medium, notes, price, section_keys, batch_id in COURSE_SEED:
            seed_dict[name] = {"faculty": faculty, "medium": medium, "notes": notes,
                               "price": price, "section_keys": section_keys}
        explicit_names = {row[0] for row in EXPLICIT_NEW_COURSES}

        for course in db_courses:
            data = seed_dict.pop(course.name, None)
            if data is not None:
                course.price = data["price"]
                course.faculty = data["faculty"]
                course.medium = data["medium"]
                course.notes = data["notes"]
            elif course.is_active and not course.is_custom and course.name not in explicit_names:
                course.is_active = False  # stale catalog entry that is no longer in the seed

        for name, data in seed_dict.items():
            new_course = Course(name=name, faculty=data["faculty"], medium=data["medium"],
                                notes=data["notes"], price=data["price"], is_active=True)
            for key in data["section_keys"]:
                sec = sections.get(key)
                if sec:
                    new_course.sections.append(sec)
            session.add(new_course)
        await session.commit()



# ---------------- v3 migration: simplified home screen ----------------
V3_REPARENT = [
    ("upsc_optional", "upsc"),
    ("upsc_ts_prelims", "upsc"),
    ("upsc_ts_mains", "upsc"),
    ("net_jrf_all", "subject_specific"),
    ("combo_deals", "subject_specific"),
    ("other_misc", "subject_specific"),
]

V3_ADDITIVE_TAGS = [
    ("upsc_csat", "upsc_prelims"),
    ("upsc_pyq", "upsc_prelims"),
    ("upsc_pyq", "upsc_mains"),
    ("upsc_ca", "upsc_foundation"),
]

V3_RENAME = {
    "upsc_ts_prelims": "Prelims Test Series 2027",
    "upsc_ts_mains": "Mains Test Series 2027",
}


async def migrate_v3():
    async with async_session() as session:
        result = await session.execute(select(Section))
        sections = {s.key: s for s in result.scalars().all()}
        if not sections:
            return

        changed = False
        for child_key, new_parent_key in V3_REPARENT:
            child = sections.get(child_key)
            parent = sections.get(new_parent_key)
            if child and parent and child.parent_id != parent.id:
                child.parent_id = parent.id
                changed = True

        for key, new_name in V3_RENAME.items():
            sec = sections.get(key)
            if sec and sec.name != new_name:
                sec.name = new_name
                changed = True

        if changed:
            await session.commit()

        result = await session.execute(select(Course))
        all_courses = result.scalars().all()
        for source_key, target_key in V3_ADDITIVE_TAGS:
            source_sec = sections.get(source_key)
            target_sec = sections.get(target_key)
            if not source_sec or not target_sec:
                continue
            tagged = [c for c in all_courses if any(s.key == source_key for s in c.sections)]
            for course in tagged:
                existing_keys = {s.key for s in course.sections}
                if target_key not in existing_keys:
                    course.sections.append(target_sec)
        await session.commit()
