"""Build a private preview from catalog data and publish only its approved text."""
import json
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass, field

from aiogram import F, Router
from aiogram.filters import Command, StateFilter

import batches
import dispatches
from config import ADMIN_ID, BACKUP_CHANNEL, PROFESSOR_CONTACT_LINK
from database import FSMRecord, async_session
from fsm_storage import DatabaseFSMStorage
from tgutil import btn, esc, get_bot_username, kb

router = Router(name="course_promotions")
router.message.filter(F.chat.type == "private", F.from_user.id == ADMIN_ID)
router.callback_query.filter(F.message.chat.id == ADMIN_ID, F.from_user.id == ADMIN_ID)

CONTACT = re.compile(r"\S*(?:@|://|\.[^\W\d_]{2,}|\d{7})\S*", re.I)
CODE = re.compile(r"\b(cse|b)[\s_-]?(\d{1,9})\b", re.I)
YEAR = re.compile(r"\b20\d{2}\b")
NOISE = {"batch", "classes", "course", "pvt", "and", "ias", "the", "upsc", "many", "more"}
# These short forms can denote a component of a bundle. They need the admin's choice.
PARTS = {"sfg": "CSE-189", "powerup": "CSE-191"}
TTL = 15 * 60


@dataclass
class Matches:
    selected: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    missing: list = field(default_factory=list)


def normal(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[^\w\u0900-\u097f]+|_", " ", text)
    for alias, canonical in (("prelims test series", "pts"), ("preliminary test series", "pts"),
                             ("power up", "powerup"), ("forumias", "forum ias"), ("visionias", "vision ias"),
                             ("सिविल सेवा", "upsc"), ("प्रिलिम्स", "prelims"), ("प्रीलिम्स", "prelims")):
        text = text.replace(alias, canonical)
    return " ".join(text.split())


def analyse(raw, rows):
    by_code = {row["code"]: row for row in rows}
    titles = {row["code"]: normal(row["source_name"]) for row in rows}
    result = Matches()
    header_year = set()

    for number, original in enumerate(unicodedata.normalize("NFKC", raw).splitlines(), 1):
        cleaned = CONTACT.sub(" ", original)
        for fragment in re.split(r"[✅☑✔•]|\s+(?:\+|and|और)\s+(?=ANUSH|SFG|many more)", cleaned, flags=re.I):
            name = normal(fragment)
            if not name or name in ("many more", "and many more"):
                continue
            keywords = set(name.split())
            years = set(YEAR.findall(name))
            if keywords - years <= {"prelims", "test", "series", "pts", "batch", "batches", "2027"}:
                if years:
                    header_year = years
                continue
            if not years:
                years = header_year
            exact = []
            possible = []
            codes = [f"{prefix.upper()}-{n}" for prefix, n in CODE.findall(fragment)]
            if codes:
                exact.extend(code for code in codes if code in by_code)
                if any(code not in by_code for code in codes):
                    result.missing.append(number)
            else:
                for code, title in titles.items():
                    if len(title) < 5:
                        continue
                    stored_years = set(YEAR.findall(title))
                    if years and stored_years and not years & stored_years:
                        continue
                    title_terms = set(title.split())
                    # Full canonical name or the same words in a different order.
                    if f" {title} " in f" {name} " or (
                        title_terms - NOISE == keywords - NOISE and len(title_terms - NOISE) >= 2
                    ):
                        exact.append(code)
                for provider, code in (("forum", "CSE-231"), ("vision", "CSE-232")):
                    if code in by_code and provider in keywords and "pts" in keywords and years in (set(), {"2027"}):
                        (exact if years == {"2027"} else possible).append(code)
                if not exact:
                    possible.extend(code for term, code in PARTS.items() if term in keywords and code in by_code
                                    and (not years or not YEAR.search(titles[code]) or years & set(YEAR.findall(titles[code]))))
                    if len(possible) == 0:
                        # Suggestions never receive a buy link until they are selected.
                        terms = keywords - NOISE - years
                        if len(terms) >= 2:
                            scored = sorted(((len(terms & set(title.split())), code) for code, title in titles.items()
                                             if not years or not YEAR.search(title) or years & set(YEAR.findall(title))),
                                            reverse=True)
                            if scored:
                                possible.extend(code for score, code in scored[:3]
                                                if score >= max(2, len(terms) - 1) and score == scored[0][0])
            exact = list(dict.fromkeys(exact))
            if len(exact) > 1 and not codes:
                possible.extend(exact)
                exact = []
            result.selected.extend(exact)
            result.candidates.extend(possible)
            if not exact and not possible:
                result.missing.append(number)
    result.selected = list(dict.fromkeys(result.selected))
    result.candidates = [c for c in dict.fromkeys(result.candidates) if c not in result.selected]
    result.missing = list(dict.fromkeys(result.missing))
    return result


def owner_link(value, fallback=None):
    value = (value or "").strip()
    if value.startswith("@"):
        value = "https://t.me/" + value[1:]
    if re.fullmatch(r"https://t\.me/(?:joinchat/|\+)?[\w-]+(?:\?start=[\w-]+)?/?", value, re.ASCII):
        return value
    return fallback


def page_text(rows, bot, backup, contact):
    base = f"https://t.me/{bot}?start="
    codes = {row["code"] for row in rows}
    title = "Prelims 2027 · Batches & test series" if codes <= {"CSE-231","CSE-232","CSE-191","CSE-189"} else "Course update"
    heading = f"📚 <b>{title}</b>"
    footer = f'🔔 <a href="{esc(backup)}">Backup group</a>  ·  💬 <a href="{esc(contact)}">Contact Professor</a>'
    blocks = []
    for row in rows:
        q = batches.quote(row)
        buy = q["match"] != "related" and q["price"] is not None and q["price"] > 0
        label = "View price &amp; request to buy" if buy else "View reference" if q["match"] == "related" else "View details"
        link = base + ("buy_" if buy else "batch_") + str(row["id"])
        # No submitted text, sender fields, Telegram entities or seller media are copied.
        name = esc(CONTACT.sub("", row["source_name"]).strip())
        medium = {"Both": "हिंदी + English", "Unknown": "Medium unconfirmed"}.get(q["medium"], q["medium"])
        blocks.append(f'<blockquote><b>🎯 {name}</b>\n{esc(row["code"])} · {esc(medium)}\n<a href="{link}">{label}</a></blockquote>')
    pages = []
    current = [heading]
    for block in blocks:
        if len("\n\n".join(current + [block, footer])) > 3800 and len(current) > 1:
            pages.append("\n\n".join(current + [footer]))
            current = [heading]
        current.append(block)
    if len(current) > 1:
        pages.append("\n\n".join(current + [footer]))
    return pages


async def new_preview(message, state, selected, candidates, missing):
    version = secrets.token_hex(6)
    await state.set_state("promo_editing")
    await state.set_data({"version": version})
    by_code = {r["code"]: r for r in batches.visible(await batches.catalog())}
    selected = [code for code in selected if code in by_code]
    candidates = [code for code in candidates if code in by_code and code not in selected]
    handle = await get_bot_username(message.bot)
    backup = owner_link(BACKUP_CHANNEL)
    contact = owner_link(PROFESSOR_CONTACT_LINK, f"https://t.me/{handle}?start=support")
    if not backup:
        return await message.answer("Set BACKUP_CHANNEL to the public group or invite URL.")
    pages = page_text([by_code[c] for c in selected], handle, backup, contact)
    preview_ids = []
    for body in pages:
        preview_ids.append((await message.answer(body)).message_id)
    async with async_session() as session:
        users, groups = await dispatches.audience(session, "all", promotional=True)
    controls = []
    if pages:
        controls.append([btn("Confirm send", f"promo:yes:{version}", style="success")])
    for code in candidates[:10]:
        controls.append([btn(f"+ {code} · {by_code[code]['source_name'][:43]}", f"promo:add:{version}:{code}")])
    controls.append([btn("Cancel", f"promo:no:{version}")])
    info = [f"Private preview · {len(selected)} selected · {len(users)} users · {len(groups)} groups"]
    if candidates:
        info.append("Possible matches. Add a batch only if its edition and coverage fit. Each addition opens a fresh preview.")
        if len(candidates) > 10:
            info.append("Other suggestions · " + ", ".join(candidates[10:40]))
    if missing:
        info.append("Unmatched input on line(s) " + ", ".join(map(str, missing))[:240])
    info.append("Edit with /promo and batch codes. Preview valid for 15 minutes.")
    data = dict(version=version, until=time.time()+TTL, selected=selected, candidates=candidates,
                missing=missing, pages=pages, ids=preview_ids)
    async with async_session.begin() as session:
        record = await session.get(FSMRecord, DatabaseFSMStorage._key(state.key), with_for_update=True)
        if not record or record.state != "promo_editing" or json.loads(record.data).get("version") != version:
            return
        record.state = "promo_ready"
        record.data = json.dumps(data)
    await message.answer("\n".join(info), reply_markup=kb(*controls))


@router.message(Command("promo"))
async def promo(message, state, command):
    source = message.reply_to_message
    raw = command.args or (source and (source.text or source.caption))
    await state.clear()
    if raw:
        return await receive_text(message, state, raw)
    await state.set_state("promo_input")
    await message.answer("Send or forward a course list, or reply to it with /promo. Example · /promo CSE-231 CSE-232")


@router.message(StateFilter("promo_input"), (F.text == None) | ~F.text.startswith("/"))
async def receive(message, state):
    await receive_text(message, state, message.text or message.caption or "")


async def receive_text(message, state, raw):
    rows = batches.visible(await batches.catalog())
    result = analyse(raw, rows)
    if len(result.candidates) > 1:
        from course_assistant import rank, terms
        candidates = [row for code in result.candidates for row in rows if row["code"] == code]
        vocabulary = set().union(*(terms(row["source_name"]) for row in candidates))
        result.candidates = [row["code"] for row in await rank(terms(raw) & vocabulary, candidates, ADMIN_ID)]
    if not result.selected and not result.candidates:
        await state.set_state("promo_input")
        return await message.answer("No course matched. Send a course name or catalog code. /cancel")
    await new_preview(message, state, result.selected, result.candidates, result.missing)


@router.callback_query(F.data.regexp(r"^promo:(?:yes|no|add):[a-f0-9]{12}(?::[\w-]+)?$"))
async def confirm(call, state):
    _, action, version, *choice = call.data.split(":")
    async with async_session.begin() as session:
        record = await session.get(FSMRecord, DatabaseFSMStorage._key(state.key), with_for_update=True)
        data = json.loads(record.data or "{}") if record else {}
        if not record or record.state != "promo_ready" or data.get("version") != version or data.get("until", 0) < time.time():
            return await call.answer("This preview has expired or was replaced.", show_alert=True)
        if action == "add" and (not choice or choice[0] not in data["candidates"]):
            return await call.answer("Selection unavailable.")
        if action == "yes":
            if not data["ids"]:
                return await call.answer("Select a course first.")
            n = await dispatches.queue(session, data["ids"][0], "all", data["ids"], pages=data["pages"])
            result = "Already queued." if n is None else f"Queued {n} deliveries · /delivery"
        else:
            result = "Cancelled." if action == "no" else "Replaced by the updated preview."
        record.state, record.data = None, "{}"
    await call.answer()
    if action == "add":
        await new_preview(call.message, state, data["selected"] + choice, data["candidates"], data["missing"])
    await call.message.edit_text(result)
