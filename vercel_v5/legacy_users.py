"""Import only private Telegram IDs, without replacing profiles or granting access."""
import csv
import io
import re

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.dialects.postgresql import insert

from database import User, async_session
from security import admin_only

router = Router(name="legacy_users")


def read_ids(raw: bytes) -> list[int]:
    if len(raw) > 1_000_000:
        raise ValueError
    lines = raw.decode("utf-8-sig").strip().splitlines()
    if not lines:
        raise ValueError
    separator = next((s for s in (",", ";", "\t") if s in lines[0]), ",")
    rows = csv.reader(lines, delimiter=separator, strict=True)
    first = next(rows)
    names = [name.strip().lower().replace(" ", "_") for name in first]
    indexes = [i for i, key in enumerate(names) if key in
               ("telegram_id", "user_id", "telegram_user_id", "chat_id")]
    if len(indexes) == 1:
        column = indexes[0]
    elif len(names) == 1:
        column = 0
        if names != ["id"]:
            rows = csv.reader(lines, delimiter=separator, strict=True)
    else:
        raise ValueError
    ids = set()
    for row in rows:
        if not row:
            continue
        if len(row) != len(first):
            raise ValueError
        value = row[column].strip()
        if not re.fullmatch("[1-9][0-9]{0,15}", value) or int(value) >= 2**52:
            raise ValueError
        ids.add(int(value))
    if not ids or len(ids) > 20000:
        raise ValueError
    return sorted(ids)


async def import_ids(ids):
    added = 0
    async with async_session.begin() as session:
        for offset in range(0, len(ids), 500):
            batch = [{"id": uid, "legacy_pending": True} for uid in ids[offset:offset + 500]]
            stmt = insert(User).values(batch).on_conflict_do_nothing(index_elements=[User.id])
            added += len((await session.execute(stmt.returning(User.id))).all())
    return added


@router.message(Command("importusers"), F.chat.type == "private")
@admin_only
async def import_users(message: Message):
    doc = message.document
    if not doc or not doc.file_size or doc.file_size > 1_000_000:
        await message.answer("Attach a CSV or TXT with caption /importusers. Use one Telegram user_id per row, up to 20,000 IDs and 1 MB.")
        return
    buf = io.BytesIO()
    await message.bot.download(doc, destination=buf, timeout=12)
    try:
        ids = read_ids(buf.getvalue())
    except (ValueError, csv.Error):
        await message.answer("No changes. Check UTF-8 format and the user_id column. Only private Telegram IDs are accepted.")
        return
    added = await import_ids(ids)
    await message.answer(f"Added {added}. Existing IDs preserved: {len(ids)-added}. No broadcasts until users contact this bot.")


async def import_offline(path):
    # For a trusted local machine with DATABASE_URL set. No webhook or Telegram calls.
    from pathlib import Path
    from database import ensure_ready, engine
    try:
        with Path(path).open("rb") as src:
            ids = read_ids(src.read(1_000_001))
        await ensure_ready()
        added = await import_ids(ids)
        print(f"Unique: {len(ids)}, inserted: {added}, already present: {len(ids)-added}")
    finally:
        if engine is not None:
            await engine.dispose()


if __name__ == "__main__":
    import asyncio
    import sys
    asyncio.run(import_offline(sys.argv[1]))
