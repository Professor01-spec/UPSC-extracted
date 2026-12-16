"""One-time transfer from encrypted production settings. Never log input or Telegram URLs."""
import base64
import hashlib
import json
import logging
import os
import re
import zlib

from cryptography.fernet import Fernet
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from database import AppMeta, LegacyProfile, User, async_session, get_meta

log = logging.getLogger(__name__)
MARKER = "legacy_profiles_v1"


def decode_rows(cipher, payload):
    packed = cipher.decrypt(payload.encode())
    rows = json.loads(zlib.decompress(base64.b64decode(packed, validate=True)))
    records = {}
    for uid, username, name, joined, contact in rows:
        if type(uid) is not int or not 0 < uid < 2**52 or uid in records:
            raise ValueError("Invalid or duplicate user ID")
        if joined is not None and type(joined) is not bool:
            raise ValueError("Invalid membership status")
        if contact is not None and not re.fullmatch(r"[1-9][0-9]{6,14}", contact):
            raise ValueError("Invalid contact")
        for value, limit in ((username, 100), (name, 150)):
            if value is not None and (not isinstance(value, str) or len(value) > limit):
                raise ValueError("Invalid profile")
        records[uid] = [uid, username, name, joined, contact]
    if not records:
        raise ValueError("Empty import")
    return records


def fingerprint(bot, url):
    return hashlib.sha256(f"{bot.id}|{url}".encode()).hexdigest()


async def stage(bot, payload):
    cipher = Fernet(os.environ["PROFILE_ARCHIVE_KEY"].encode())
    rows = decode_rows(cipher, payload)
    if await get_meta(MARKER):
        await verify_archive(rows, cipher)
        return
    current = await bot.get_webhook_info()
    from config import BACKUP_CHAT_ID
    try:
        member = await bot.get_chat_member(chat_id=BACKUP_CHAT_ID, user_id=bot.id)
        log.warning("Channel admin verified=%s", member.status in ("administrator", "creator"))
    except Exception as exc:
        log.warning("Channel check failed (%s)", type(exc).__name__)
    async with async_session.begin() as s:
        await s.execute(text("SELECT pg_advisory_xact_lock(7272728)"))
        if await s.get(AppMeta, MARKER):
            return
        profiles = [dict(id=uid, username=r[1], first_name=r[2], legacy_pending=True)
                    for uid, r in rows.items()]
        await s.execute(insert(User).values(profiles).on_conflict_do_nothing(index_elements=[User.id]))
        archived = [dict(user_id=uid, sealed=cipher.encrypt(json.dumps(row).encode()).decode())
                    for uid, row in rows.items()]
        await s.execute(insert(LegacyProfile).values(archived))
        result = (await s.execute(select(User, LegacyProfile.sealed)
                  .join(LegacyProfile, User.id == LegacyProfile.user_id)
                  .where(User.id.in_(rows)))).all()
        if len(result) != len(rows):
            raise RuntimeError("Profile count mismatch")
        for user, sealed in result:
            source = rows[user.id]
            if json.loads(cipher.decrypt(sealed.encode())) != source:
                raise RuntimeError("Profile verification failed")
            if user.first_name != "Deleted user":
                if not user.username and source[1]:
                    user.username = source[1]
                if not user.first_name and source[2]:
                    user.first_name = source[2]
        s.add(AppMeta(key=MARKER, value=fingerprint(bot, current.url)))
    await verify_archive(rows, cipher)


async def verify_archive(rows, cipher):
    async with async_session() as s:
        saved = (await s.execute(select(User.id, LegacyProfile.sealed)
                 .join(LegacyProfile, User.id == LegacyProfile.user_id)
                 .where(User.id.in_(rows)))).all()
        if {uid: json.loads(cipher.decrypt(data.encode())) for uid, data in saved} != rows:
            raise RuntimeError("Committed archive mismatch")
    log.warning("Archive verified users=%d contacts=%d usernames=%d names=%d historical_members=%d",
                len(rows), *(sum(bool(r[i]) for r in rows.values()) for i in (4, 1, 2, 3)))


async def switch_allowed(bot, url):
    return (os.getenv("TELEGRAM_MODE") == "active" and
            await get_meta(MARKER) == fingerprint(bot, url) and
            not await get_meta("webhook_sig"))
