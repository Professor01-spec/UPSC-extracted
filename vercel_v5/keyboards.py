import html
import random
import logging

from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from tgutil import btn, kb, GREEN, BLUE, RED

from config import WEBAPP_BASE_URL, PAYMENT_HELP_LINK

logger = logging.getLogger(__name__)

# Telegram Mini Apps refuse to open over anything but https:// — if
# WEBAPP_BASE_URL is ever misconfigured (http://, trailing slash typo, a
# non-URL value), every webapp button in the bot would silently fail to
# open with no error shown to the user. Catch it loudly at import time
# instead, once, so it shows up in the deploy logs immediately.
def _validate_webapp_base_url(url: str) -> str:
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        logger.warning("WEBAPP_BASE_URL is empty — all Mini App buttons will be broken until it's set.")
    elif not cleaned.startswith("https://"):
        logger.warning(
            f"WEBAPP_BASE_URL='{cleaned}' does not start with https:// — Telegram will refuse to "
            "open the Mini App for every button using it. Fix this variable in Vercel Environment Variables."
        )
    return cleaned


WEBAPP_BASE_URL = _validate_webapp_base_url(WEBAPP_BASE_URL)

# ---------------- header tagline ----------------
TAGLINE = "Verified courses. Trusted faculty. Lifetime access."


def get_line() -> str:
    return ""


# ---------------- welcome messages ----------------
# A different short welcome message for (almost) every user — picked
# randomly per /start so the bot doesn't feel copy-pasted. Kept short &
# Hinglish-friendly to match Professor's own tone.
WELCOME_MESSAGES = [
    "Swagat hai, {name}! Aapki UPSC/State PSC journey ke liye sahi jagah pe aa gaye ho.",
    "Namaste {name} 🙏 — Professor ke curated courses ab ek click door hain.",
    "Hello {name}! Tayyari ko next level pe le jaane ka time aa gaya hai.",
    "Welcome {name} — verified faculty, sahi price, lifetime access. Let's begin.",
    "{name}, aapka istaqbaal hai! Neeche se apna section choose karo.",
    "Good to see you, {name}! Course dhoondhna ab bohot easy ho gaya hai.",
    "Namaskar {name} — Professor ki taraf se best courses ka collection yahin hai.",
    "Hey {name}! Ek qadam aur apni manzil ke kareeb — chuno apna course.",
    "{name}, tayyari shuru karte hain — sahi resource, sahi guidance.",
    "Welcome aboard, {name}! Foundation se Test Series tak, sab kuch yahin milega.",
]


def get_welcome_message(name: str) -> str:
    return f"Welcome, {html.escape(name or 'Aspirant')[:40]}."


# ---------------- section titles (for leaf sections that route to Mini App) ----------------
SECTION_TITLES = {
    "upsc_foundation": "UPSC Foundation",
    "upsc_csat": "CSAT",
    "upsc_pyq": "PYQ / Answer Practice",
    "upsc_crash": "UPSC Crash Course",
    "upsc_ca": "Current Affairs",
    "upsc_prelims": "Prelims Specific",
    "upsc_mains": "Mains Specific",
    "upsc_ts_prelims": "Prelims Test Series 2027",
    "upsc_ts_mains": "Mains Test Series 2027",
    "subj_economy": "Economics",
    "subj_geography": "Geography",
    "subj_polity": "Polity & Governance",
    "subj_environment_scitech": "Environment + Sci-Tech",
    "subj_history": "History",
    "subj_ir": "International Relations",
    "subj_public_admin": "Public Administration",
    "upsc_ethics": "Ethics (GS-4)",
    "upsc_essay": "Essay",
    "upsc_subject_specific": "Other Subject Courses",
    "uppsc": "UPPSC",
    "bpsc": "BPSC",
    "rpsc": "RPSC",
    "jpsc": "JPSC",
    "ukpsc": "UKPSC",
    "net_jrf": "NET / JRF",
    "net_jrf_all": "NET / JRF — All Subjects",
    "combo_deals": "Combo Deals & Bundles",
    "other": "Other Courses",
    "other_misc": "Other Courses",
}


# ---------------- FSM states ----------------
class BuyFlow(StatesGroup):
    waiting_for_gift_card = State()


class AdminAddCourse(StatesGroup):
    name = State()
    faculty = State()
    medium = State()
    notes = State()
    price = State()
    section = State()


class AdminBroadcast(StatesGroup):
    waiting_message = State()


class ContactFlow(StatesGroup):
    waiting_for_message = State()


class AdminReplyFlow(StatesGroup):
    waiting_for_reply = State()


# ---------------- keyboards ----------------
# Colour code: green = go/buy/confirm, blue = browse/info, red = cancel/remove, none = neutral.
def main_menu_kb() -> InlineKeyboardMarkup:
    return kb(
        [btn("Courses", "courses:open", style=BLUE), btn("PYQ Practice", "pq:home", style=GREEN)],
        [btn("My Courses", "mycourses:open"), btn("Countdown", "cd:refresh", style=BLUE)],
        [btn("Study Streak", "streak:open"), btn("Support", "contact:open")],
        [btn("🔎 Search & favourites", web_app=f"{WEBAPP_BASE_URL}/webapp/section/all", style=BLUE)],

    )


def courses_kb() -> InlineKeyboardMarkup:
    return kb(
        [btn("UPSC", "topsec:upsc", style=BLUE), btn("Prelims & Mains", "topsec:prelims_mains", style=BLUE)],
        [btn("Subject Specific", "topsec:subject_specific", style=BLUE), btn("State PSC", "topsec:state_psc", style=BLUE)],
        [btn("Search", "allcourses:open")],
        [btn("Back", "menu:main")],
    )


def onboarding_stage_kb() -> InlineKeyboardMarkup:
    return kb([btn("Prelims", "ob:stage:prelims"), btn("Mains", "ob:stage:mains")],
              [btn("State PSC", "ob:stage:statepsc"), btn("NET/JRF", "ob:stage:net")])


def onboarding_medium_kb() -> InlineKeyboardMarkup:
    return kb([btn("Hindi", "ob:med:hindi"), btn("English", "ob:med:english")])


def state_psc_kb() -> InlineKeyboardMarkup:
    return kb(
        [btn("UPPSC", "sec:uppsc", style=BLUE)], [btn("BPSC", "sec:bpsc", style=BLUE)],
        [btn("RPSC", "sec:rpsc", style=BLUE)], [btn("JPSC", "sec:jpsc", style=BLUE)],
        [btn("UKPSC", "sec:ukpsc", style=BLUE)], [btn("⬅ Back", "menu:main")],
    )


def upsc_subsections_kb() -> InlineKeyboardMarkup:
    return kb(
        [btn("⌂ Foundation", "sec:upsc_foundation", style=BLUE)],
        [btn("📗 UPSC Optional", "upscopt:open", style=BLUE)],
        [btn("⚡ Crash Course", "sec:upsc_crash", style=BLUE)],
        [btn("📝 Prelims Test Series 2027", "sec:upsc_ts_prelims", style=BLUE)],
        [btn("📝 Mains Test Series 2027", "sec:upsc_ts_mains", style=BLUE)],
        [btn("⬅ Back", "menu:main")],
    )


def optional_subjects_kb() -> InlineKeyboardMarkup:
    from database import OPTIONAL_SUBJECTS, _slug
    rows = [[btn(f"📗 {subj}", f"sec:optional_{_slug(subj)}", style=BLUE)] for subj in OPTIONAL_SUBJECTS]
    rows.append([btn("⬅ Back", "topsec:upsc")])
    return kb(*rows)


def prelims_mains_kb() -> InlineKeyboardMarkup:
    """Opens the Mini App directly (one less navigation step)."""
    return kb(
        [btn("◎ Prelims Specific — Open Courses", web_app=f"{WEBAPP_BASE_URL}/webapp/section/upsc_prelims", style=GREEN)],
        [btn("♛ Mains Specific — Open Courses", web_app=f"{WEBAPP_BASE_URL}/webapp/section/upsc_mains", style=GREEN)],
        [btn("⬅ Back", "menu:main")],
    )


def subject_specific_kb() -> InlineKeyboardMarkup:
    def wa(key, text):
        return [btn(text, web_app=f"{WEBAPP_BASE_URL}/webapp/section/{key}", style=BLUE)]
    return kb(
        wa("subj_economy", "💹 Economics"), wa("subj_geography", "🗺 Geography"),
        wa("subj_polity", "🏛 Polity & Governance"), wa("subj_environment_scitech", "🌱 Environment + Sci-Tech"),
        wa("subj_history", "📜 History"), wa("subj_ir", "🌐 International Relations"),
        wa("subj_public_admin", "🏢 Public Administration"), wa("upsc_ethics", "⚖️ Ethics (GS-4)"),
        wa("upsc_essay", "✍️ Essay"), wa("net_jrf_all", "🎓 NET / JRF"),
        wa("upsc_subject_specific", "📚 Other Subject Courses"),
        [btn("⬅ Back", "menu:main")],
    )


def section_webapp_kb(section_key: str, section_title: str) -> InlineKeyboardMarkup:
    return kb([btn(f"📂 Open {section_title} Courses",
                   web_app=f"{WEBAPP_BASE_URL}/webapp/section/{section_key}", style=GREEN)],
              [btn("⬅ Back", "menu:back")])


def all_courses_webapp_kb() -> InlineKeyboardMarkup:
    return kb([btn("🔍 Open Full Course Catalog", web_app=f"{WEBAPP_BASE_URL}/webapp/section/all", style=GREEN)],
              [btn("⬅ Back", "menu:main")])


def empty_section_kb() -> InlineKeyboardMarkup:
    """Shown instead of the Mini-App button when a section has no listed courses."""
    return kb([btn("💬 Contact Professor for this", "contact:open", style=GREEN)],
              [btn("⬅ Back", "menu:back")])


def payment_method_kb(course_id: int) -> InlineKeyboardMarkup:
    from config import UPI_EXTRA
    rows = [[btn("Amazon Pay Gift Card", f"paym:amazon:{course_id}", style=GREEN)]]
    rows.append([btn(f"UPI (+Rs {UPI_EXTRA})", f"paym:upi:{course_id}", style=BLUE)])
    rows.append([btn("Cancel", "menu:main", style=RED)])
    return kb(*rows)


def amazon_gift_intro_kb(course_id: int) -> InlineKeyboardMarkup:
    return kb(
        [btn("🎁 How to buy Amazon Pay Gift Card (any UPI app)", url=PAYMENT_HELP_LINK, style=BLUE)],
        [btn("📤 Send Amazon Pay Gift Card", f"sendgc:{course_id}", style=GREEN)],
        [btn("❌ Cancel", "menu:main", style=RED)],
    )


def gift_card_collect_kb() -> InlineKeyboardMarkup:
    return kb(
        [btn("🎁 How to buy Amazon Pay Gift Card (any UPI app)", url=PAYMENT_HELP_LINK, style=BLUE)],
        [btn("✅ Done — I've sent everything", "gcdone", style=GREEN)],
    )


def upi_contact_kb() -> InlineKeyboardMarkup:
    # Identity-safe: UPI requests go through the in-bot relay, never a personal link.
    return kb(
        [btn("💬 Request UPI payment details", "contact:open", style=GREEN)],
        [btn("🎁 Use Amazon Pay Gift Card instead", "menu:main", style=BLUE)],
    )


def admin_order_decision_kb(order_id: int) -> InlineKeyboardMarkup:
    return kb([btn("✅ Approve", f"adm_ok:{order_id}", style=GREEN),
               btn("❌ Reject", f"adm_no:{order_id}", style=RED)])


def join_channel_kb(channel_username: str) -> InlineKeyboardMarkup:
    link = channel_username if str(channel_username).startswith("http") else f"https://t.me/{str(channel_username).lstrip('@')}"
    return kb([btn("📢 Join Backup Channel", url=link, style=BLUE)],
              [btn("✅ I've Joined — Continue", "checkjoin", style=GREEN)])


def help_kb() -> InlineKeyboardMarkup:
    return kb(
        [btn("💬 Contact Professor (in this bot)", "contact:open", style=GREEN)],
        [btn("❓ FAQ", "faq:open", style=BLUE), btn("🔒 Privacy", "priv:ask", style=BLUE)],
        [btn("⬅ Back", "menu:main")],
    )


def contact_cancel_kb() -> InlineKeyboardMarkup:
    return kb([btn("❌ Cancel", "menu:main", style=RED)])


def group_broadcast_kb(bot_username: str, label: str = "🤖 Open Bot") -> InlineKeyboardMarkup:
    """Every group message the bot posts carries this button (opens the bot via ?start=start)."""
    return kb([btn(label, url=f"https://t.me/{bot_username}?start=start", style=GREEN)])
