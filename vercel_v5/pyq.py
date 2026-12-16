"""UPSC Prelims PYQ practice 2007-2026: free, English only, and only on demand (student /pyq, /quiz or the
admin's /pyqquiz). Year / subject / topic sets, mistake notebook, saved questions, stats. Answers are
revealed only after finishing. A student never gets the same question twice (until a selection is
exhausted and they choose to reset it). Questions come from the Zite 'PYQ Questions' export (/importpyq)."""
import csv
import io
import json
import logging
import random
import re
import time
from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from config import ADMIN_ID
from database import (
    PyqBookmark, PyqMistake, PyqQuestion, PyqSeen, PyqSession, QuizPoll, async_session, claim_throttle,
)
from security import admin_only
from tgutil import BLUE, GREEN, RED, btn, esc, ist_today, kb, notify_admin

log = logging.getLogger(__name__)
router = Router(name="pyq")
PRIV = F.chat.type == "private"
YEAR_MIN, YEAR_MAX = 2007, 2026
SIZES = (5, 10, 25, 50)


class ImportPyq(StatesGroup):
    waiting_file = State()


# ================================================================== import (admin)
def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (h or "").lower())


_FIELDS = {
    "qid": ("questionid", "qid"), "year": ("year",), "qno": ("questionno", "qno"), "subject": ("subject",),
    "theme": ("microtheme", "theme", "subtopic", "topic"), "text": ("questiontext", "question"),
    "a": ("optiona",), "b": ("optionb",), "c": ("optionc",), "d": ("optiond",),
    "answer": ("correctanswer", "answer"), "explanation": ("explanation",), "difficulty": ("difficulty",),
}


def _row_to_question(row: dict) -> dict | None:
    flat = {_norm(k): (v if v is not None else "") for k, v in row.items()}

    def get(name):
        for key in _FIELDS[name]:
            v = flat.get(key)
            if v not in (None, ""):
                return str(v).strip()
        return ""
    try:
        year = int(float(get("year")))
    except ValueError:
        return None
    m = re.fullmatch(r"\(?([ABCD])\)?[.)]?", get("answer").strip().upper())   # exactly one letter: "Cancelled" is NOT 'C'
    ans = m.group(1) if m else ""
    text, opts = get("text"), [get("a"), get("b"), get("c"), get("d")]
    if not (YEAR_MIN <= year <= YEAR_MAX) or not ans or not text or not all(opts):
        return None
    qno = get("qno")
    theme = get("theme")
    return {"qid": get("qid") or f"Y{year}-{qno}", "year": year, "qno": int(float(qno)) if qno else None,
            "subject": (get("subject") or "General")[:80], "theme": theme[:160] if theme else None,
            "text": text, "opt_a": opts[0], "opt_b": opts[1], "opt_c": opts[2], "opt_d": opts[3],
            "answer": ans, "explanation": get("explanation") or None,
            "difficulty": get("difficulty")[:20] if get("difficulty") else None}


async def import_bytes(data: bytes, filename: str = "") -> tuple[int, int]:
    """Parse a CSV or JSON export and upsert PYQs 2007-2026. Returns (imported, skipped)."""
    text = data.decode("utf-8-sig", errors="replace")
    if filename.lower().endswith(".json") or text.lstrip().startswith(("[", "{")):
        parsed = json.loads(text)
        rows = parsed.get("rows", parsed) if isinstance(parsed, dict) else parsed
    else:
        csv.field_size_limit(10 ** 8)
        rows = list(csv.DictReader(io.StringIO(text)))
    good, skipped = [], 0
    for row in rows:
        q = _row_to_question(row)
        if q:
            good.append(q)
        else:
            skipped += 1
    async with async_session() as s:
        for i in range(0, len(good), 200):
            batch = good[i:i + 200]
            stmt = pg_insert(PyqQuestion).values(batch)
            cols = {c: getattr(stmt.excluded, c) for c in batch[0] if c != "qid"}
            await s.execute(stmt.on_conflict_do_update(index_elements=[PyqQuestion.qid], set_=cols))
        await s.commit()
    _meta_cache[0] = 0
    return len(good), skipped


@router.message(Command("importpyq"), PRIV)
@admin_only
async def cmd_importpyq(message: Message, state: FSMContext):
    await state.set_state(ImportPyq.waiting_file)
    await message.answer("Send the PYQ export file (CSV or JSON from the Zite 'PYQ Questions' table). Years 2007-2026 "
                         "with a valid A-D answer are imported; sending it again updates existing rows.")


@router.message(ImportPyq.waiting_file, PRIV, F.document)
async def got_pyq_file(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return
    await state.clear()
    buf = await message.bot.download(message.document.file_id)
    try:
        ok, skipped = await import_bytes(buf.read(), message.document.file_name or "")
    except Exception as exc:  # noqa: BLE001
        log.exception("PYQ import failed")
        return await message.answer(f"Import failed: {esc(str(exc)[:200])}")
    async with async_session() as s:
        total = (await s.execute(select(func.count()).select_from(PyqQuestion))).scalar_one()
    await message.answer(f"Imported {ok} questions (skipped {skipped}). Question bank now has {total}.")


# ================================================================== metadata
_meta_cache: list = [0, None]


async def meta() -> dict:
    if _meta_cache[1] is not None and time.monotonic() - _meta_cache[0] < 300 and _meta_cache[0] > 0:
        return _meta_cache[1]
    async with async_session() as s:
        years = (await s.execute(select(PyqQuestion.year, func.count()).group_by(PyqQuestion.year)
                                 .order_by(PyqQuestion.year.desc()))).all()
        subjects = (await s.execute(select(PyqQuestion.subject, func.count()).group_by(PyqQuestion.subject)
                                    .order_by(func.count().desc(), PyqQuestion.subject))).all()
        rows = (await s.execute(select(PyqQuestion.subject, PyqQuestion.theme, func.count())
                                .where(PyqQuestion.theme.isnot(None)).group_by(PyqQuestion.subject, PyqQuestion.theme))).all()
    themes: dict[str, list] = {}
    for subj, theme, n in rows:
        if n >= 3:
            themes.setdefault(subj, []).append((theme, n))
    for v in themes.values():
        v.sort(key=lambda x: (-x[1], x[0]))
    data = {"years": years, "subjects": subjects, "themes": themes}
    _meta_cache[0], _meta_cache[1] = time.monotonic(), data
    return data


async def progress(user_id: int) -> tuple[dict, dict, int]:
    """Questions already served to this student: per year, per subject, total."""
    async with async_session() as s:
        by_year = dict((await s.execute(select(PyqQuestion.year, func.count()).join(PyqSeen, PyqSeen.question_id == PyqQuestion.id)
                                        .where(PyqSeen.user_id == user_id).group_by(PyqQuestion.year))).all())
        by_subj = dict((await s.execute(select(PyqQuestion.subject, func.count()).join(PyqSeen, PyqSeen.question_id == PyqQuestion.id)
                                        .where(PyqSeen.user_id == user_id).group_by(PyqQuestion.subject))).all())
    return by_year, by_subj, sum(by_year.values())


# ================================================================== selection (never repeats)
def _selection(kind: str, **f):
    q = select(PyqQuestion.id)
    if kind == "year":
        q = q.where(PyqQuestion.year == f["year"]).order_by(PyqQuestion.qno)
    elif kind == "subject":
        q = q.where(PyqQuestion.subject == f["subject"])
    elif kind == "topic":
        q = q.where(PyqQuestion.subject == f["subject"], PyqQuestion.theme == f["theme"])
    elif kind == "quiz":
        q = q.where(func.length(PyqQuestion.text) < 270, func.length(PyqQuestion.opt_a) < 95, func.length(PyqQuestion.opt_b) < 95,
                    func.length(PyqQuestion.opt_c) < 95, func.length(PyqQuestion.opt_d) < 95)
        if f.get("subject"):
            q = q.where(PyqQuestion.subject == f["subject"])
    return q


async def pick(owner_id: int, kind: str, **f) -> list[int]:
    """Unseen questions only (owner = student id, or the group id for group quizzes).
    Revision modes (mistakes / saved) intentionally repeat."""
    n = f.get("n", 10)
    async with async_session() as s:
        if kind == "mistakes":
            ids = [r[0] for r in (await s.execute(select(PyqMistake.question_id).where(PyqMistake.user_id == owner_id))).all()]
        elif kind == "saved":
            ids = [r[0] for r in (await s.execute(select(PyqBookmark.question_id).where(PyqBookmark.user_id == owner_id))).all()]
        else:
            ids = [r[0] for r in (await s.execute(_selection(kind, **f))).all()]
            seen = {r[0] for r in (await s.execute(select(PyqSeen.question_id).where(
                PyqSeen.user_id == owner_id, PyqSeen.question_id.in_(ids or [0])))).all()}
            ids = [i for i in ids if i not in seen]
    if kind == "year":
        return ids if (not n or n >= len(ids)) else sorted(random.sample(ids, n))
    random.shuffle(ids)
    return ids[:n]


async def mark_seen(owner_id: int, qids: list[int]) -> None:
    if qids:
        async with async_session() as s:
            await s.execute(pg_insert(PyqSeen).values([{"user_id": owner_id, "question_id": i} for i in qids]).on_conflict_do_nothing())
            await s.commit()


async def reset_selection(owner_id: int, kind: str, **f) -> int:
    async with async_session() as s:
        ids = [r[0] for r in (await s.execute(_selection(kind, **f))).all()]
        if ids:
            await s.execute(delete(PyqSeen).where(PyqSeen.user_id == owner_id, PyqSeen.question_id.in_(ids)))
            await s.commit()
    return len(ids)


# ================================================================== sessions
async def start_session(user_id: int, kind: str, label: str, qids: list[int]) -> int:
    async with async_session() as s:
        row = PyqSession(user_id=user_id, kind=kind, label=label[:160], qids=json.dumps(qids), answers="{}")
        s.add(row)
        await s.commit()
        await s.refresh(row)
    if kind not in ("mistakes", "saved"):
        await mark_seen(user_id, qids)          # served = seen, so even an abandoned set never repeats
    return row.id


async def load(sid: int, user_id: int):
    async with async_session() as s:
        sess = await s.get(PyqSession, sid)
        if not sess or sess.user_id != user_id:
            return None, None
        qids = json.loads(sess.qids)
        rows = (await s.execute(select(PyqQuestion).where(PyqQuestion.id.in_(qids)))).scalars().all()
        saved = {r[0] for r in (await s.execute(select(PyqBookmark.question_id).where(
            PyqBookmark.user_id == user_id, PyqBookmark.question_id.in_(qids)))).all()}
    by_id = {q.id: q for q in rows}
    sess.saved_ids = saved                         # transient, only used for rendering
    return sess, [by_id[i] for i in qids if i in by_id]


def question_view(sess: PyqSession, questions: list, idx: int):
    q = questions[idx]
    chosen = json.loads(sess.answers).get(str(q.id))
    lines = [f"Q{idx + 1}/{len(questions)} · {q.year} · {q.subject}", "", q.text[:2200], ""]
    for letter, o in zip("ABCD", (q.opt_a, q.opt_b, q.opt_c, q.opt_d)):
        lines.append(f"{letter}. {o[:400]}")
    sid = sess.id
    row1 = [btn(("✓ " if chosen == L else "") + L, f"pq:a:{sid}:{idx}:{L}", style=GREEN if chosen == L else None) for L in "ABCD"]
    nav = []
    if idx > 0:
        nav.append(btn("◀ Prev", f"pq:g:{sid}:{idx - 1}"))
    if idx < len(questions) - 1:
        nav.append(btn("Next ▶", f"pq:g:{sid}:{idx + 1}"))
    saved = q.id in getattr(sess, "saved_ids", set())
    row3 = [btn("Saved ✓" if saved else "Save", f"pq:b:{sid}:{idx}"), btn("Finish", f"pq:f:{sid}", style=RED)]
    return "\n".join(lines)[:3900], kb(row1, nav or [btn("·", "pq:noop")], row3)


def score_of(correct: int, wrong: int) -> int:
    return round(correct * 100 - wrong * 100 / 3)


async def finalize(sid: int, user_id: int) -> dict | None:
    sess, questions = await load(sid, user_id)
    if not sess:
        return None
    answers = json.loads(sess.answers)
    correct = wrong = 0
    by_subject: dict[str, list[int]] = {}
    wrong_ids, right_ids = [], []
    for q in questions:
        a = answers.get(str(q.id))
        rec = by_subject.setdefault(q.subject, [0, 0])
        if a:
            rec[1] += 1
            if a == q.answer:
                correct += 1; rec[0] += 1; right_ids.append(q.id)
            else:
                wrong += 1; wrong_ids.append(q.id)
    skipped = len(questions) - correct - wrong
    if sess.status != "done":
        async with async_session() as s:
            row = await s.get(PyqSession, sid)
            row.status, row.finished_at = "done", datetime.utcnow()
            row.score, row.correct, row.wrong, row.skipped = score_of(correct, wrong), correct, wrong, skipped
            if wrong_ids:
                await s.execute(pg_insert(PyqMistake).values([{"user_id": user_id, "question_id": i} for i in wrong_ids]).on_conflict_do_nothing())
            if right_ids and sess.kind == "mistakes":
                await s.execute(delete(PyqMistake).where(PyqMistake.user_id == user_id, PyqMistake.question_id.in_(right_ids)))
            await s.commit()
        sess.score = score_of(correct, wrong)
    return {"sess": sess, "questions": questions, "correct": correct, "wrong": wrong, "skipped": skipped,
            "score": sess.score / 100, "by_subject": by_subject, "answers": answers}


async def result_view(res: dict):
    sess = res["sess"]
    n = len(res["questions"])
    attempted = res["correct"] + res["wrong"]
    acc = round(res["correct"] * 100 / attempted) if attempted else 0
    took = ""
    if sess.finished_at and sess.started_at:
        secs = int((sess.finished_at - sess.started_at).total_seconds())
        took = f" · Time {secs // 60}m {secs % 60}s"
    lines = [f"<b>Result: {esc(sess.label or 'Practice')}</b>", f"Score: {res['score']:.2f} / {n}",
             f"Correct {res['correct']} · Wrong {res['wrong']} · Skipped {res['skipped']}", f"Accuracy {acc}%{took}"]
    if len(res["by_subject"]) > 1:
        lines.append("")
        for subj, (c, t) in sorted(res["by_subject"].items(), key=lambda kv: -kv[1][1])[:6]:
            if t:
                lines.append(f"{esc(subj)}: {c}/{t} ({round(c * 100 / t)}%)")
    rows = [[btn("Review answers", f"pq:v:{sess.id}:0", style=BLUE)]]
    weak = [(s, c / t) for s, (c, t) in res["by_subject"].items() if t >= 3 and c / t < 0.6]
    if weak:
        weakest = min(weak, key=lambda x: x[1])[0]
        lines += ["", f"Weak area: {esc(weakest)}"]
        try:
            import ai
            hits = ai.search_courses(await ai.load_catalog(), weakest, 1)
            if hits:
                rows.append([btn(f"Course: {hits[0]['name'][:36]}", f"buy:{hits[0]['id']}", style=GREEN)])
        except Exception:
            pass
    rows.append([btn("Practice again", "pq:home", style=GREEN), btn("Menu", "menu:main")])
    return "\n".join(lines), kb(*rows)


# ================================================================== UI
async def _home(msg: Message, user_id: int, edit: bool):
    async with async_session() as s:
        mist = (await s.execute(select(func.count()).select_from(PyqMistake).where(PyqMistake.user_id == user_id))).scalar_one()
        saved = (await s.execute(select(func.count()).select_from(PyqBookmark).where(PyqBookmark.user_id == user_id))).scalar_one()
        total = (await s.execute(select(func.count()).select_from(PyqQuestion))).scalar_one()
        active = (await s.execute(select(PyqSession.id).where(PyqSession.user_id == user_id, PyqSession.status == "active")
                                  .order_by(PyqSession.id.desc()).limit(1))).scalar()
    _, _, done = await progress(user_id)
    if not total:
        text, markup = "PYQ practice is being set up. Please check back soon.", kb([btn("Back", "menu:main")])
    else:
        text = (f"<b>PYQ Practice</b>\nUPSC Prelims {YEAR_MIN}-{YEAR_MAX} · {total} questions · free\n"
                f"Done {done} of {total}. New sets never repeat a question you have already seen.\n"
                "Answers are shown after you finish.")
        rows = [[btn("By Year", "pq:y", style=BLUE), btn("By Subject", "pq:s", style=BLUE)],
                [btn("By Topic", "pq:t", style=BLUE), btn("Quick quiz", "pq:q", style=GREEN)],
                [btn(f"Mistake Notebook ({mist})", "pq:m"), btn(f"Saved ({saved})", "pq:sv")],
                [btn("My stats", "pq:st")]]
        if active:
            rows.append([btn("Resume last test", f"pq:g:{active}:0", style=GREEN)])
        rows.append([btn("Back", "menu:main")])
        markup = kb(*rows)
    if edit:
        try:
            await msg.edit_text(text, reply_markup=markup)
            return
        except Exception:
            pass
    await msg.answer(text, reply_markup=markup)


@router.message(Command("pyq"), PRIV)
async def cmd_pyq(message: Message):
    await _home(message, message.from_user.id, edit=False)


@router.callback_query(F.data == "pq:home")
async def cb_home(call: CallbackQuery):
    await _home(call.message, call.from_user.id, edit=True)
    await call.answer()


@router.callback_query(F.data == "pq:noop")
async def cb_noop(call: CallbackQuery):
    await call.answer()


def _grid(items, per_row, make):
    rows, cur = [], []
    for it in items:
        cur.append(make(it))
        if len(cur) == per_row:
            rows.append(cur); cur = []
    if cur:
        rows.append(cur)
    return rows


def _sizes(prefix: str, full: bool = False):
    row = [btn(str(n), f"{prefix}:{n}", style=GREEN) for n in SIZES]
    if full:
        row.append(btn("All", f"{prefix}:0", style=GREEN))
    return row


@router.callback_query(F.data == "pq:y")
async def cb_years(call: CallbackQuery):
    m = await meta()
    by_year, _, done = await progress(call.from_user.id)
    rows = _grid(m["years"], 4, lambda yn: btn(("✓ " if by_year.get(yn[0], 0) >= yn[1] else "") + str(yn[0]), f"pq:y:{yn[0]}"))
    rows.append([btn("Back", "pq:home")])
    await call.message.edit_text("Select a year\n✓ = every question of that year is done", reply_markup=kb(*rows))
    await call.answer()


@router.callback_query(F.data.regexp(r"^pq:y:\d{4}$"))
async def cb_year_pick(call: CallbackQuery):
    year = int(call.data.split(":")[2])
    by_year, _, _ = await progress(call.from_user.id)
    total = dict((await meta())["years"]).get(year, 0)
    await call.message.edit_text(f"{year}: {by_year.get(year, 0)} of {total} done. How many questions?",
                                 reply_markup=kb(_sizes(f"pq:yn:{year}", True), [btn("Back", "pq:y")]))
    await call.answer()


@router.callback_query(F.data == "pq:s")
async def cb_subjects(call: CallbackQuery):
    m = await meta()
    _, by_subj, _ = await progress(call.from_user.id)
    rows = [[btn(f"{s[:26]} · {by_subj.get(s, 0)}/{n}", f"pq:s:{i}")] for i, (s, n) in enumerate(m["subjects"][:20])]
    rows.append([btn("Back", "pq:home")])
    await call.message.edit_text("Select a subject (done / total)", reply_markup=kb(*rows))
    await call.answer()


@router.callback_query(F.data.regexp(r"^pq:s:\d+$"))
async def cb_subject_pick(call: CallbackQuery):
    i = int(call.data.split(":")[2])
    name = (await meta())["subjects"][i][0]
    await call.message.edit_text(f"{esc(name)}: how many questions?", reply_markup=kb(_sizes(f"pq:sn:{i}"), [btn("Back", "pq:s")]))
    await call.answer()


@router.callback_query(F.data == "pq:t")
async def cb_topic_subjects(call: CallbackQuery):
    m = await meta()
    rows = [[btn(f"{s[:30]}", f"pq:tp:{i}:0")] for i, (s, n) in enumerate(m["subjects"][:20]) if m["themes"].get(s)]
    rows.append([btn("Back", "pq:home")])
    await call.message.edit_text("Select a subject, then a topic", reply_markup=kb(*rows))
    await call.answer()


@router.callback_query(F.data.regexp(r"^pq:tp:\d+:\d+$"))
async def cb_topic_list(call: CallbackQuery):
    _, _, si, page = call.data.split(":")
    si, page = int(si), int(page)
    m = await meta()
    subject = m["subjects"][si][0]
    themes = m["themes"].get(subject, [])
    chunk = themes[page * 8:(page + 1) * 8]
    rows = [[btn(f"{t[:32]} ({n})", f"pq:tt:{si}:{page * 8 + j}")] for j, (t, n) in enumerate(chunk)]
    nav = []
    if page > 0:
        nav.append(btn("◀", f"pq:tp:{si}:{page - 1}"))
    if (page + 1) * 8 < len(themes):
        nav.append(btn("▶", f"pq:tp:{si}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([btn("Back", "pq:t")])
    await call.message.edit_text(f"{esc(subject)}: select a topic", reply_markup=kb(*rows))
    await call.answer()


@router.callback_query(F.data.regexp(r"^pq:tt:\d+:\d+$"))
async def cb_topic_pick(call: CallbackQuery):
    _, _, si, ti = call.data.split(":")
    m = await meta()
    subject = m["subjects"][int(si)][0]
    theme = m["themes"][subject][int(ti)][0]
    await call.message.edit_text(f"{esc(theme)}: how many questions?", reply_markup=kb(_sizes(f"pq:tn:{si}:{ti}"), [btn("Back", f"pq:tp:{si}:0")]))
    await call.answer()


async def _exhausted(call: CallbackQuery, reset_cb: str):
    await call.message.edit_text(
        "You have already seen every question in this selection.\nChoose another one, or reset it to practise again.",
        reply_markup=kb([btn("Reset this selection", reset_cb, style=RED)], [btn("Choose another", "pq:home", style=GREEN)]))
    await call.answer()


async def _begin(call: CallbackQuery, kind: str, label: str, reset_cb: str | None, **f):
    ids = await pick(call.from_user.id, kind, **f)
    if not ids:
        if kind in ("mistakes", "saved"):
            return await call.answer("Nothing here yet.", show_alert=True)
        return await _exhausted(call, reset_cb or "pq:home")
    sid = await start_session(call.from_user.id, kind, label, ids)
    await _show(call, sid, 0)


@router.callback_query(F.data.regexp(r"^pq:yn:\d{4}:\d+$"))
async def cb_year_go(call: CallbackQuery):
    _, _, year, n = call.data.split(":")
    await _begin(call, "year", f"UPSC Prelims {year}", f"pq:rs:y:{year}", year=int(year), n=int(n))


@router.callback_query(F.data.regexp(r"^pq:sn:\d+:\d+$"))
async def cb_subject_go(call: CallbackQuery):
    _, _, i, n = call.data.split(":")
    name = (await meta())["subjects"][int(i)][0]
    await _begin(call, "subject", name, f"pq:rs:s:{i}", subject=name, n=int(n))


@router.callback_query(F.data.regexp(r"^pq:tn:\d+:\d+:\d+$"))
async def cb_topic_go(call: CallbackQuery):
    _, _, si, ti, n = call.data.split(":")
    m = await meta()
    subject = m["subjects"][int(si)][0]
    theme = m["themes"][subject][int(ti)][0]
    await _begin(call, "topic", f"{subject}: {theme}", f"pq:rs:t:{si}:{ti}", subject=subject, theme=theme, n=int(n))


@router.callback_query(F.data == "pq:m")
async def cb_mistakes(call: CallbackQuery):
    await _begin(call, "mistakes", "Mistake Notebook", None, n=25)


@router.callback_query(F.data == "pq:sv")
async def cb_saved(call: CallbackQuery):
    await _begin(call, "saved", "Saved questions", None, n=25)


@router.callback_query(F.data == "pq:q")
async def cb_quick_quiz(call: CallbackQuery):
    await call.answer()
    await send_quiz(call.bot, call.message.chat.id, call.from_user.id, 1)


@router.callback_query(F.data.regexp(r"^pq:rs:[yst]:"))
async def cb_reset(call: CallbackQuery):
    parts = call.data.split(":")
    m = await meta()
    if parts[2] == "y":
        await reset_selection(call.from_user.id, "year", year=int(parts[3]))
        text, markup = f"{parts[3]} reset. How many questions?", kb(_sizes(f"pq:yn:{parts[3]}", True))
    elif parts[2] == "s":
        name = m["subjects"][int(parts[3])][0]
        await reset_selection(call.from_user.id, "subject", subject=name)
        text, markup = f"{esc(name)} reset. How many questions?", kb(_sizes(f"pq:sn:{parts[3]}"))
    else:
        subject = m["subjects"][int(parts[3])][0]
        theme = m["themes"][subject][int(parts[4])][0]
        await reset_selection(call.from_user.id, "topic", subject=subject, theme=theme)
        text, markup = f"{esc(theme)} reset. How many questions?", kb(_sizes(f"pq:tn:{parts[3]}:{parts[4]}"))
    await call.message.edit_text(text, reply_markup=markup)
    await call.answer("Reset")


async def _show(call: CallbackQuery, sid: int, idx: int):
    sess, questions = await load(sid, call.from_user.id)
    if not sess:
        return await call.answer("This test is no longer available.", show_alert=True)
    if sess.status == "done":
        res = await finalize(sid, call.from_user.id)
        text, markup = await result_view(res)
        await call.message.edit_text(text, reply_markup=markup)
        return await call.answer()
    idx = max(0, min(idx, len(questions) - 1))
    text, markup = question_view(sess, questions, idx)
    try:
        await call.message.edit_text(text, reply_markup=markup)
    except Exception:
        pass
    await call.answer()


@router.callback_query(F.data.regexp(r"^pq:g:\d+:\d+$"))
async def cb_goto(call: CallbackQuery):
    _, _, sid, idx = call.data.split(":")
    await _show(call, int(sid), int(idx))


@router.callback_query(F.data.regexp(r"^pq:a:\d+:\d+:[ABCD]$"))
async def cb_answer(call: CallbackQuery):
    _, _, sid, idx, opt = call.data.split(":")
    sid, idx = int(sid), int(idx)
    sess, questions = await load(sid, call.from_user.id)
    if not sess or sess.status != "active":
        return await call.answer("This test is finished.", show_alert=True)
    q = questions[idx]
    async with async_session() as s:
        row = await s.get(PyqSession, sid)
        answers = json.loads(row.answers)
        if answers.get(str(q.id)) == opt:
            answers.pop(str(q.id))             # tapping the chosen option again clears it
        else:
            answers[str(q.id)] = opt
        row.answers = json.dumps(answers)
        await s.commit()
    nxt = idx + 1 if idx < len(questions) - 1 and str(q.id) in answers else idx
    await _show(call, sid, nxt)


@router.callback_query(F.data.regexp(r"^pq:b:\d+:\d+$"))
async def cb_bookmark(call: CallbackQuery):
    _, _, sid, idx = call.data.split(":")
    sess, questions = await load(int(sid), call.from_user.id)
    if not sess:
        return await call.answer()
    qid = questions[int(idx)].id
    async with async_session() as s:
        have = (await s.execute(select(PyqBookmark).where(PyqBookmark.user_id == call.from_user.id, PyqBookmark.question_id == qid))).first()
        if have:
            await s.execute(delete(PyqBookmark).where(PyqBookmark.user_id == call.from_user.id, PyqBookmark.question_id == qid))
        else:
            s.add(PyqBookmark(user_id=call.from_user.id, question_id=qid))
        await s.commit()
    await _show(call, int(sid), int(idx))


@router.callback_query(F.data.regexp(r"^pq:f:\d+$"))
async def cb_finish_ask(call: CallbackQuery):
    sid = int(call.data.split(":")[2])
    sess, questions = await load(sid, call.from_user.id)
    if not sess:
        return await call.answer()
    done = len(json.loads(sess.answers))
    await call.message.edit_text(f"Submit now?\nAnswered {done} of {len(questions)}.",
                                 reply_markup=kb([btn("Submit", f"pq:ff:{sid}", style=GREEN), btn("Continue", f"pq:g:{sid}:0")]))
    await call.answer()


@router.callback_query(F.data.regexp(r"^pq:ff:\d+$"))
async def cb_finish(call: CallbackQuery):
    res = await finalize(int(call.data.split(":")[2]), call.from_user.id)
    if not res:
        return await call.answer()
    text, markup = await result_view(res)
    try:
        await call.message.edit_text(text, reply_markup=markup)
    except Exception:
        await call.message.answer(text, reply_markup=markup)
    await call.answer()


# ---- review (answers + explanations, only after finishing)
@router.callback_query(F.data.regexp(r"^pq:v:\d+:\d+$"))
async def cb_review(call: CallbackQuery):
    _, _, sid, idx = call.data.split(":")
    sid, idx = int(sid), int(idx)
    sess, questions = await load(sid, call.from_user.id)
    if not sess or sess.status != "done":
        return await call.answer("Finish the test to see answers.", show_alert=True)
    idx = max(0, min(idx, len(questions) - 1))
    q, answers = questions[idx], json.loads(sess.answers)
    mine = answers.get(str(q.id))
    verdict = "Not attempted" if not mine else ("Correct" if mine == q.answer else "Wrong")
    lines = [f"Review {idx + 1}/{len(questions)} · {q.year} · {esc(q.subject)}", f"{verdict}. Your answer: {mine or '-'} · Correct: {q.answer}", "",
             esc(q.text[:900]), ""]
    for L, o in zip("ABCD", (q.opt_a, q.opt_b, q.opt_c, q.opt_d)):
        mark = "✓ " if L == q.answer else ("✗ " if L == mine else "")
        lines.append(f"{mark}{L}. {esc(o[:200])}")
    if q.explanation:
        lines += ["", "<b>Explanation</b>", esc(q.explanation[:900])]
    nav = []
    if idx > 0:
        nav.append(btn("◀", f"pq:v:{sid}:{idx - 1}"))
    nav.append(btn("Summary", f"pq:sum:{sid}"))
    if idx < len(questions) - 1:
        nav.append(btn("▶", f"pq:v:{sid}:{idx + 1}"))
    await call.message.edit_text("\n".join(lines)[:4000], reply_markup=kb(nav, [btn("Report an issue", f"pq:rp:{sid}:{idx}")]))
    await call.answer()


@router.callback_query(F.data.regexp(r"^pq:rp:\d+:\d+$"))
async def cb_report(call: CallbackQuery):
    _, _, sid, idx = call.data.split(":")
    sess, questions = await load(int(sid), call.from_user.id)
    if not sess:
        return await call.answer()
    q = questions[int(idx)]
    if await claim_throttle(f"pqreport:{call.from_user.id}:{q.id}", 86400):
        await notify_admin(call.bot, f"PYQ issue reported\n{q.qid} · {q.year} Q{q.qno} · {esc(q.subject)}\n"
                                     f"Key: {q.answer}\n{esc(q.text[:200])}\nUser ID: <code>{call.from_user.id}</code>", parse_mode="HTML")
    await call.answer("Thanks, the team will check this question.", show_alert=True)


@router.callback_query(F.data.regexp(r"^pq:sum:\d+$"))
async def cb_summary(call: CallbackQuery):
    res = await finalize(int(call.data.split(":")[2]), call.from_user.id)
    if res:
        text, markup = await result_view(res)
        await call.message.edit_text(text, reply_markup=markup)
    await call.answer()


# ---- stats
@router.message(Command("mystats"), PRIV)
async def cmd_mystats(message: Message):
    await _stats(message, message.from_user.id)


@router.callback_query(F.data == "pq:st")
async def cb_stats(call: CallbackQuery):
    await _stats(call.message, call.from_user.id)
    await call.answer()


async def _stats(msg: Message, user_id: int):
    async with async_session() as s:
        sessions = (await s.execute(select(PyqSession).where(PyqSession.user_id == user_id, PyqSession.status == "done")
                                    .order_by(PyqSession.id.desc()).limit(60))).scalars().all()
        total = (await s.execute(select(func.count()).select_from(PyqQuestion))).scalar_one()
        mist = (await s.execute(select(func.count()).select_from(PyqMistake).where(PyqMistake.user_id == user_id))).scalar_one()
        qids = {i for sess in sessions for i in json.loads(sess.qids)}
        qs = {q.id: q for q in (await s.execute(select(PyqQuestion).where(PyqQuestion.id.in_(qids or [0])))).scalars().all()}
    _, _, done = await progress(user_id)
    c = sum(x.correct or 0 for x in sessions)
    w = sum(x.wrong or 0 for x in sessions)
    subj: dict[str, list[int]] = {}
    for sess in sessions:
        ans = json.loads(sess.answers)
        for qid in json.loads(sess.qids):
            q, a = qs.get(qid), ans.get(str(qid))
            if q and a:
                rec = subj.setdefault(q.subject, [0, 0])
                rec[1] += 1
                rec[0] += int(a == q.answer)
    lines = ["<b>My PYQ stats</b>", f"Questions seen: {done} of {total}", f"Tests finished: {len(sessions)}",
             f"Accuracy: {round(c * 100 / (c + w)) if c + w else 0}% ({c} correct, {w} wrong)", f"In mistake notebook: {mist}"]
    rated = [(s_, a / t) for s_, (a, t) in subj.items() if t >= 5]
    if rated:
        best, worst = max(rated, key=lambda x: x[1]), min(rated, key=lambda x: x[1])
        lines += ["", f"Strongest: {esc(best[0])} ({round(best[1] * 100)}%)", f"Needs work: {esc(worst[0])} ({round(worst[1] * 100)}%)"]
    await msg.answer("\n".join(lines), reply_markup=kb([btn("PYQ Practice", "pq:home", style=GREEN)]))


# ================================================================== quiz polls (on demand only)
def poll_payload(q: PyqQuestion) -> dict:
    expl = (q.explanation or "").replace("\n", " ")
    expl = expl[:195] + ("..." if len(expl) > 195 else "")
    return {"question": f"PYQ {q.year} · {q.subject}\n\n{q.text}"[:300], "options": [q.opt_a, q.opt_b, q.opt_c, q.opt_d],
            "correct": "ABCD".index(q.answer), "explanation": expl or f"Correct answer: {q.answer}"}


async def send_quiz(bot, chat_id: int, owner_id: int, count: int = 1, subject: str | None = None, markup=None) -> int:
    """Post PYQ quiz polls the owner (student or group) has not seen before. Returns how many were sent."""
    import asyncio
    sent = 0
    for _ in range(count):
        ids = await pick(owner_id, "quiz", n=1, subject=subject)
        if not ids:
            if sent == 0:
                await bot.send_message(chat_id, "No new quiz questions are left" + (f" for {subject}" if subject else "") + ". Try /pyq for other sets.")
            break
        async with async_session() as s:
            q = await s.get(PyqQuestion, ids[0])
        await mark_seen(owner_id, ids)
        p = poll_payload(q)
        try:
            msg = await bot.send_poll(chat_id, p["question"], p["options"], type="quiz", correct_option_id=p["correct"],
                                      explanation=p["explanation"], is_anonymous=False, reply_markup=markup)
        except Exception:
            msg = await bot.send_poll(chat_id, p["question"], p["options"], type="quiz", correct_option_id=p["correct"],
                                      explanation=p["explanation"], is_anonymous=False)
        async with async_session() as s:
            s.add(QuizPoll(poll_id=msg.poll.id, chat_id=chat_id, correct_option=p["correct"], day_key=ist_today().isoformat()))
            await s.commit()
        sent += 1
        if count > 1:
            await asyncio.sleep(1.2)
    return sent


async def _subject_arg(arg: str | None) -> str | None:
    if not arg:
        return None
    import ai
    m = await meta()
    names = [s for s, _ in m["subjects"]]
    low = arg.lower()
    for n in names:
        if low in n.lower() or n.lower() in low:
            return n
    close = [n for n in names if ai._tok_score(low, n.lower().split()[0], 1.0) > 0]
    return close[0] if close else None


@router.message(Command("quiz"))
async def cmd_quiz(message: Message, command: CommandObject):
    """/quiz [count 1-5] [subject]: on request only. Works in DMs and groups."""
    in_group = message.chat.type != "private"
    parts = (command.args or "").split()
    count = 1
    if parts and parts[0].isdigit():
        count, parts = max(1, min(5, int(parts[0]))), parts[1:]
    subject = await _subject_arg(" ".join(parts)) if parts else None
    if in_group:
        if not await claim_throttle(f"quiz:{message.chat.id}", 60):
            return
        count = 1
        from tgutil import get_bot_username
        username = await get_bot_username(message.bot)
        markup = kb([btn("Start Bot", url=f"https://t.me/{username}?start=start", style=GREEN)])
        await send_quiz(message.bot, message.chat.id, message.chat.id, 1, subject, markup)
    else:
        await send_quiz(message.bot, message.chat.id, message.from_user.id, count, subject)


@router.message(Command("pyqquiz"), PRIV)
@admin_only
async def cmd_pyqquiz(message: Message, command: CommandObject):
    """/pyqquiz [count 1-10] [subject]: admin posts PYQ quiz polls to every connected group (fresh per group)."""
    from community import active_chat_ids
    from scheduler import enqueue_many
    parts = (command.args or "").split()
    count = 1
    if parts and parts[0].isdigit():
        count, parts = max(1, min(10, int(parts[0]))), parts[1:]
    subject = await _subject_arg(" ".join(parts)) if parts else None
    groups = await active_chat_ids(True)
    if not groups:
        return await message.answer("No groups are connected.")
    for i in range(count):
        await enqueue_many("group_post", groups, payload={"kind": "pyq_quiz", "subject": subject},
                           delay_seconds=i * 20)
    await message.answer(f"Queued {count} PYQ quiz poll(s) for {len(groups)} group(s)" + (f" · subject {subject}" if subject else "") +
                         ". Each group gets questions it has not had before.")
