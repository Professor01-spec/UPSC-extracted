"""Admin visibility layer.

* Every private message a user sends the bot, plus their logged steps (and button taps in
  'verbose' mode), is delivered to the admin as a compact, batched feed.
* The admin's own activity is tracked so the AI knows when the admin is away.

Batching: events become tiny queue rows and the queue worker merges all pending feed rows into a
few messages, so a busy bot cannot flood the admin chat or hit Telegram flood limits."""
import logging
import re
import time
from datetime import timedelta

import database
from config import ADMIN_FEED_CHAT_ID, ADMIN_ID
from database import get_meta, set_meta
from scheduler import schedule_task
from tgutil import esc, ist_now

log = logging.getLogger(__name__)
FEED_CHAT = ADMIN_FEED_CHAT_ID or ADMIN_ID

_mode_cache: tuple[float, str] = (0.0, "on")
_names: dict[int, str] = {}
_admin_touch = 0.0


async def feed_mode() -> str:
    """'on' (messages + steps) | 'verbose' (also button taps) | 'off'."""
    global _mode_cache
    if time.monotonic() - _mode_cache[0] < 30 and _mode_cache[0] > 0:
        return _mode_cache[1]
    mode = await get_meta("feed_mode", "verbose") or "verbose"
    _mode_cache = (time.monotonic(), mode)
    return mode


async def set_feed_mode(mode: str) -> None:
    global _mode_cache
    await set_meta("feed_mode", mode)
    _mode_cache = (time.monotonic(), mode)


_CODE = re.compile(r"\b(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{14,19}\b|\b\d{12}\b")


def _mask(text: str) -> str:
    """Gift card codes and UPI references never appear in the feed."""
    return _CODE.sub("[code]", text)


def _t() -> str:
    return ist_now().strftime("%H:%M")


def label(user) -> str:
    name = esc(user.full_name or "User")[:30]
    _names[user.id] = name
    if len(_names) > 3000:
        _names.clear()
    return f'<a href="tg://user?id={user.id}">{name}</a> <code>{user.id}</code>'


async def emit(text: str) -> None:
    if not FEED_CHAT:
        return
    await schedule_task("feed", FEED_CHAT, payload={"text": text[:3000]})


async def log_message(message) -> None:
    """One compact line per student message or command (IDs are tap-to-copy)."""
    if await feed_mode() == "off":
        return
    user = message.from_user
    if message.text is not None:
        body = esc(_mask(message.text[:600]))
    else:
        cap = _mask(message.caption[:300]) if message.caption else ""
        body = f"[{message.content_type}] {esc(cap)}".strip()
    await emit(f"{_t()} {label(user)} › {body}")


async def log_tap(call) -> None:
    if await feed_mode() == "verbose":
        await emit(f"{_t()} {label(call.from_user)} · tap <code>{esc((call.data or '')[:60])}</code>")


async def log_ai(user_id: int, user_text: str, ai_text: str, handoff: bool = False) -> None:
    if await feed_mode() == "off":
        return
    await emit(f"{_t()} <code>{user_id}</code> · {'AI handoff' if handoff else 'AI'} › {esc(_mask(ai_text[:300]))}")


async def _step_hook(user_id: int, step: str) -> None:
    if await feed_mode() == "off":
        return
    await emit(f"{_t()} <code>{user_id}</code> · {esc(_mask(step[:160]))}")


database.step_hook = _step_hook


async def touch_admin() -> None:
    """Record admin activity (throttled) so AI mode 'auto' knows when the admin is away."""
    global _admin_touch
    if time.monotonic() - _admin_touch < 60 and _admin_touch > 0:
        return
    _admin_touch = time.monotonic()
    try:
        await set_meta("admin_last_active", str(time.time()))
    except Exception:
        log.exception("touch_admin failed")
