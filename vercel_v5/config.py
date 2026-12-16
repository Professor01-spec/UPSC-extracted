"""Runtime configuration for local development and Vercel deployment."""
import hashlib
import os
from aiogram.utils.token import validate_token, TokenValidationError
from datetime import date

from dotenv import load_dotenv

load_dotenv()


def _flag(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
try:
    validate_token(BOT_TOKEN)
except TokenValidationError:
    BOT_TOKEN = ""
try:
    ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
except ValueError:
    ADMIN_ID = 0
BACKUP_CHANNEL = os.environ.get("BACKUP_CHANNEL", "https://t.me/upscse27").strip()
def _backup_id(channel, raw):
    if raw.startswith("-100") and raw[1:].isdigit():
        return int(raw)
    name = channel.removeprefix("https://t.me/").removeprefix("http://t.me/").strip("/").lstrip("@")
    return "@" + name if name and name.replace("_", "").isalnum() else None


BACKUP_CHAT_ID = _backup_id(BACKUP_CHANNEL, os.environ.get("BACKUP_CHAT_ID", "").strip())
PAYMENT_HELP_LINK = os.environ.get("PAYMENT_HELP_LINK", "https://t.me/paymentformenti").strip()
CRON_SECRET = os.environ.get("CRON_SECRET", "").strip()

# Kept only so old environments don't break. The bot no longer shows the admin's
# personal link/username anywhere (admin identity is hidden); all contact goes
# through the in-bot relay.
PROFESSOR_CONTACT_LINK = os.environ.get("PROFESSOR_CONTACT_LINK", "").strip()
HELP_BOT_USERNAME = os.environ.get("HELP_BOT_USERNAME", "").strip()

_raw_webapp_url = os.environ.get("WEBAPP_BASE_URL", "").strip()
if not _raw_webapp_url:
    production_url = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
    deployment_url = os.environ.get("VERCEL_URL", "").strip()
    _raw_webapp_url = ("https://" + production_url) if production_url else (
        ("https://" + deployment_url) if deployment_url else "")
WEBAPP_BASE_URL = _raw_webapp_url.rstrip("/") if _raw_webapp_url.startswith("https://") else ""
PORT = int(os.environ.get("PORT", "8080"))
BOT_NAME = "UPSC Course Zone by Professor"

# ---- Privacy / community switches (all can be changed from Vercel env vars) ----
# Telegram "protected content": blocks forwarding + saving of every bot message sent
# to users (Android also blocks screenshots in that chat). Messages that must stay
# copyable (user ID, promo codes) are sent with protect_content=False explicitly.
PROTECT_CONTENT = _flag("PROTECT_CONTENT", True)
GROUP_MODERATION = _flag("GROUP_MODERATION", True)

# UPSC Prelims date used by the daily 7 AM countdown. Change PRELIMS_DATE (YYYY-MM-DD)
# in Vercel env vars if UPSC ever reschedules the exam.
PRELIMS_DATE = date.fromisoformat(os.environ.get("PRELIMS_DATE", "2027-05-23").strip())
EXAM_NAME = os.environ.get("EXAM_NAME", "UPSC Prelims 2027").strip()

# Secret Telegram sends back in X-Telegram-Bot-Api-Secret-Token so that nobody except
# Telegram can post fake updates (e.g. pretending to be the admin) to /webhook.
WEBHOOK_SECRET = hashlib.sha256(("wh:" + BOT_TOKEN).encode()).hexdigest() if BOT_TOKEN else ""

# ---- AI assistant: several providers and several keys, so one quota limit never stops the bot ----
def _keys(*names: str) -> list[str]:
    out: list[str] = []
    for n in names:
        for k in os.environ.get(n, "").replace("\n", ",").split(","):
            k = k.strip()
            if k and k not in out:
                out.append(k)
    return out


GEMINI_KEYS = _keys("GEMINI_API_KEYS", "GEMINI_API_KEY", "GOOGLE_API_KEY")
GROK_KEYS = _keys("GROK_API_KEYS", "GROK_API_KEY", "XAI_API_KEYS", "XAI_API_KEY")       # xAI Grok
GROQ_KEYS = _keys("GROQ_API_KEYS", "GROQ_API_KEY")                                      # optional extra (groq.com)
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
GROK_MODEL = os.environ.get("GROK_MODEL", "grok-4").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
GROK_VISION = _flag("GROK_VISION", False)       # set true only if your Grok model accepts images
# Anything else OpenAI-compatible (or Anthropic) can still be added with the old single-provider variables.
AI_PROVIDER = os.environ.get("AI_PROVIDER", "openai").strip().lower()      # openai | anthropic
CUSTOM_KEYS = _keys("AI_API_KEYS", "AI_API_KEY")
AI_MODEL = os.environ.get("AI_MODEL", "").strip()
AI_BASE_URL = os.environ.get("AI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
AI_ORDER = [x.strip().lower() for x in os.environ.get("AI_ORDER", "gemini,grok,groq,custom").split(",") if x.strip()]
AI_STRATEGY = os.environ.get("AI_STRATEGY", "failover").strip().lower()   # failover | spread (round-robin all keys)
AI_ENABLED = bool(GEMINI_KEYS or GROK_KEYS or GROQ_KEYS or (CUSTOM_KEYS and AI_MODEL))
AI_NAME = os.environ.get("AI_NAME", "Professor AI").strip()
# Admin counts as "offline" when no activity in the bot for this many minutes (AI mode = auto).
ADMIN_OFFLINE_MINUTES = int(os.environ.get("ADMIN_OFFLINE_MINUTES", "15") or 15)
# Quiet hours (IST, 24h) during which the AI answers even if the admin was recently active.
QUIET_START_HOUR = int(os.environ.get("QUIET_START_HOUR", "23") or 23)
QUIET_END_HOUR = int(os.environ.get("QUIET_END_HOUR", "8") or 8)

# ---- Auto-delete + admin activity feed ----
# Telegram only lets a bot delete messages younger than 48h, so "48h" deletion is done at 46h.
DM_DELETE_HOURS = float(os.environ.get("DM_DELETE_HOURS", "24") or 24)
BROADCAST_DELETE_HOURS = min(float(os.environ.get("BROADCAST_DELETE_HOURS", "24") or 24), 46.0)
# Optional private group/channel (bot must be admin) that receives the user activity feed
# instead of your personal chat. Leave empty to receive the feed in your own chat with the bot.
ADMIN_FEED_CHAT_ID = int(os.environ.get("ADMIN_FEED_CHAT_ID", "0") or 0)

# ---- Payments ----
# Main method: Amazon Pay Gift Card (manual review, optional opt-in auto check). UPI: screenshot checked by AI.
# UPI: screenshot checked by AI, with an extra charge.
UPI_ID = os.environ.get("UPI_ID", "").strip()                 # e.g. name@bank - enables the UPI screenshot flow
UPI_NAME = os.environ.get("UPI_NAME", "").strip()             # receiver name printed in UPI apps
UPI_EXTRA = int(os.environ.get("UPI_EXTRA", "20") or 0)       # extra charge for UPI payments (Rs 20)
AUTOVERIFY_DAILY_CAP = int(os.environ.get("AUTOVERIFY_DAILY_CAP", "30") or 30)
AUTOVERIFY_MAX_AMOUNT = int(os.environ.get("AUTOVERIFY_MAX_AMOUNT", "2000") or 2000)


# ---- Community safety ----
MAX_REFERRALS_PER_DAY = int(os.environ.get("MAX_REFERRALS_PER_DAY", "10") or 10)

