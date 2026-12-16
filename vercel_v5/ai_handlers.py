"""Telegram handlers for the AI features + admin controls (/aimode, /away, /online, /aiinfo, /feed)."""
import logging
from datetime import timedelta

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.exceptions import TelegramAPIError

import ai
import countdown as cd
import feed
from config import ADMIN_ID, AI_ENABLED
from database import claim_throttle, get_meta, set_meta
from mains_bank import question_for_day
from security import admin_only
from tgutil import GREEN, BLUE, btn, esc, ist_today, kb

log = logging.getLogger(__name__)
router = Router(name="ai")
PRIVATE = F.chat.type == "private"
NOT_ADMIN = F.from_user.id != ADMIN_ID


class EvalFlow(StatesGroup):
    waiting_question = State()
    waiting_answer = State()


def _ai_off_text() -> str:
    return "🤖 AI assistant abhi chalu nahi hai. Aap 💬 Contact Professor se message bhej sakte ho."


# ------------------------------------------------------------------ doubt solver (DM + groups)
@router.message(Command("ask"))
async def cmd_ask(message: Message, command: CommandObject):
    question = (command.args or "").strip()
    in_group = message.chat.type != "private"
    if not question and message.reply_to_message:
        question = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
    if not question:
        return await message.reply("Aise poochho: /ask Article 21 kya hai? (ya kisi message par reply karke /ask)")
    if not AI_ENABLED:
        return await message.reply(_ai_off_text())
    if in_group and not await claim_throttle(f"ask:{message.chat.id}:{message.from_user.id}", 90):
        return          # one answer per user per 90 s keeps groups readable
    if not in_group and not await ai.allowed(message.from_user.id):
        return await message.reply("Aaj ke liye AI limit poori ho gayi, thodi der baad try karo. 🙏")
    try:
        await message.bot.send_chat_action(message.chat.id, "typing")
    except TelegramAPIError:
        pass
    answer = await ai.tutor_answer(question, short=in_group)
    if not answer:
        return await message.reply("AI abhi busy hai, thodi der baad dobara try karo. 🙏")
    if not in_group:
        await ai.save_turn(message.from_user.id, "user", f"/ask {question}")
    await message.reply("🧠 " + ai.to_html(answer) + "\n\n<i>⚠️ AI se mila jawab hai, important facts standard sources se verify karo.</i>",
                        disable_web_page_preview=True)
    await feed.log_ai(message.from_user.id, question, answer)


# ------------------------------------------------------------------ study plan
@router.message(Command("plan"), PRIVATE)
async def cmd_plan(message: Message, command: CommandObject):
    if not AI_ENABLED:
        return await message.answer(_ai_off_text())
    try:
        hours = max(1, min(14, int((command.args or "6").split()[0])))
    except ValueError:
        hours = 6
    if not await claim_throttle(f"plan:{message.from_user.id}", 6 * 3600):
        return await message.answer("Study plan abhi hi bana tha. Kuch ghante baad dobara maango. ⏳")
    p = cd.parts()
    if p["over"]:
        return await message.answer("Prelims ho chuka hai. Mains plan ke liye /ask use karo.")
    await message.bot.send_chat_action(message.chat.id, "typing")
    plan = await ai.study_plan(hours, p["days"])
    if not plan:
        return await message.answer("AI abhi busy hai, thodi der baad try karo. 🙏")
    await message.answer(f"📅 <b>{hours} ghante/din ka plan</b> · {p['days']} din baaki\n\n{ai.to_html(plan)}\n\n"
                         "<i>Format: /plan 8 (ghante badal sakte ho)</i>")
    await feed.log_ai(message.from_user.id, f"/plan {hours}", plan)


# ------------------------------------------------------------------ answer evaluation
async def begin_evaluation(message: Message, state: FSMContext, question: str | None = None):
    if not AI_ENABLED:
        return await message.answer(_ai_off_text())
    day = ist_today().isoformat()
    quota_ok = False
    for i in range(3):                       # 3 evaluations per user per day
        if await claim_throttle(f"eval:{message.from_user.id}:{day}:{i}", 86400):
            quota_ok = True
            break
    if not quota_ok:
        return await message.answer("Aaj ki 3 evaluations ho chuki hain. Kal phir try karo. 🌙")
    if question:
        await state.set_state(EvalFlow.waiting_answer)
        await state.update_data(question=question)
        return await message.answer(f"✍️ <b>Aaj ka question</b>\n\n{esc(question)}\n\n"
                                    "Ab apna answer yahan bhejo (150-250 words). AI feedback dega.\n"
                                    "Cancel: /cancel")
    await state.set_state(EvalFlow.waiting_question)
    await message.answer("✍️ <b>Answer evaluation</b>\n\nPehle question bhejo (ya /today likho aaj ka question lene ke liye).\nCancel: /cancel")


@router.message(Command("evaluate"), PRIVATE)
async def cmd_evaluate(message: Message, state: FSMContext):
    await begin_evaluation(message, state)


@router.message(Command("cancel"), PRIVATE, StateFilter(EvalFlow))
async def cmd_cancel_eval(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Theek hai, evaluation cancel. ✅")


@router.message(EvalFlow.waiting_question, PRIVATE, F.text)
async def eval_got_question(message: Message, state: FSMContext):
    text = message.text.strip()
    question = question_for_day(ist_today()) if text.lower() in ("/today", "today") else text[:500]
    await state.set_state(EvalFlow.waiting_answer)
    await state.update_data(question=question)
    await message.answer(f"👍 Question set:\n<i>{esc(question)}</i>\n\nAb apna answer bhejo (150-250 words).")


@router.message(EvalFlow.waiting_answer, PRIVATE, F.text)
async def eval_got_answer(message: Message, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    if len(message.text.strip()) < 40:
        return await message.answer("Answer bahut chhota hai. /evaluate se dobara shuru karo aur thoda detail me likho.")
    await message.bot.send_chat_action(message.chat.id, "typing")
    result = await ai.evaluate_answer(data.get("question", ""), message.text)
    if not result:
        return await message.answer("AI abhi busy hai, thodi der baad dobara try karo. 🙏")
    await message.answer("📝 <b>Answer Feedback</b>\n\n" + ai.to_html(result) +
                         "\n\n<i>AI feedback guide hai, final judgement apna mentor/test series se milao.</i>",
                         reply_markup=kb([btn("✍️ Ek aur answer", "eval:again", style=GREEN)]))
    await feed.log_ai(message.from_user.id, "answer evaluation", result)


# ------------------------------------------------------------------ free-text sales/support chat
@router.message(StateFilter(None), PRIVATE, NOT_ADMIN, F.text, ~F.text.startswith("/"))
async def free_text_chat(message: Message):
    """Students can just talk. The AI answers while the admin is away; otherwise the normal
    menu hint is shown (SkipHandler lets the old fallback run)."""
    if not ai.ai_available() and ai.faq_fallback(message.text) is None:
        raise SkipHandler()
    if not await ai.admin_offline():
        raise SkipHandler()
    handled = await ai.respond(message.bot, message.chat.id, message.from_user, message.text, via="inbox")
    if not handled:
        raise SkipHandler()


# ------------------------------------------------------------------ admin controls
@router.message(Command("aimode"), PRIVATE)
@admin_only
async def cmd_aimode(message: Message, command: CommandObject):
    arg = (command.args or "").strip().lower()
    if arg in ("auto", "on", "off"):
        await set_meta("ai_mode", arg)
    mode = await get_meta("ai_mode", "auto")
    offline = await ai.admin_offline()
    desc = {"auto": "AI tab bolta hai jab aap offline ho (inactive / /away / raat ke quiet hours)",
            "on": "AI hamesha free-text ka jawab deta hai",
            "off": "AI band, sirf menu aur aapke replies"}[mode]
    await message.answer(
        f"🤖 <b>AI mode: {mode.upper()}</b>\n{desc}\n\nAbhi AI active: <b>{'HAAN' if offline else 'NAHI'}</b>\n"
        f"Providers:\n<code>{esc(ai.pool_status())}</code>\n\n"
        "Badalne ke liye: /aimode auto | on | off")


@router.message(Command("away"), PRIVATE)
@admin_only
async def cmd_away(message: Message):
    await set_meta("admin_away", "on")
    await message.answer("🌙 Away mode ON. AI ab users se baat karega. Wapas aane par /online bhejo.")


@router.message(Command("online"), PRIVATE)
@admin_only
async def cmd_online(message: Message):
    await set_meta("admin_away", "off")
    await feed.touch_admin()
    await message.answer("🟢 Online. AI tab tak chup rahega jab tak aap inactive na ho jao.")


@router.message(Command("aiinfo"), PRIVATE)
@admin_only
async def cmd_aiinfo(message: Message, command: CommandObject):
    """Teach the AI current offers/dates: /aiinfo <text> (replaces) · /aiinfo add <text> · /aiinfo clear."""
    arg = (command.args or "").strip()
    current = await ai.admin_notes()
    if not arg:
        return await message.answer(
            "🧠 <b>AI ko extra jaankari</b> (offers, batch dates, naye course)\n\n"
            f"<code>{esc(current) or 'abhi khali'}</code>\n\n"
            "/aiinfo &lt;text&gt; — replace\n/aiinfo add &lt;text&gt; — jodo\n/aiinfo clear — hatao", parse_mode="HTML")
    if arg.lower() == "clear":
        await set_meta("ai_notes", "")
        return await message.answer("🧹 AI notes clear.")
    if arg.lower().startswith("add "):
        arg = (current + "\n" + arg[4:].strip()).strip()
    await set_meta("ai_notes", arg[:1500])
    await message.answer(f"✅ AI ko yaad ho gaya ({len(arg[:1500])} characters).")


@router.message(Command("feed"), PRIVATE)
@admin_only
async def cmd_feed(message: Message, command: CommandObject):
    arg = (command.args or "").strip().lower()
    if arg in ("on", "off", "verbose"):
        await feed.set_feed_mode(arg)
    mode = await feed.feed_mode()
    where = "aapka chat" if not feed.ADMIN_FEED_CHAT_ID else f"group/channel {feed.ADMIN_FEED_CHAT_ID}"
    await message.answer(
        f"👁 <b>User activity feed: {mode.upper()}</b>\nKahan aa raha hai: {where}\n\n"
        "on = user ke saare messages + steps\nverbose = + button taps\noff = band\n\n"
        "Badalne ke liye: /feed on | verbose | off", parse_mode="HTML")


@router.callback_query(F.data.startswith("hs:"), F.from_user.id == ADMIN_ID)
async def cb_send_suggestion(call: CallbackQuery):
    """One tap: send the AI-drafted reply to the student (through the personal chat if that is where they wrote)."""
    import time
    uid = int(call.data.split(":")[1])
    text = await get_meta(f"sugg:{uid}")
    if not text:
        return await call.answer("The suggestion is no longer available.", show_alert=True)
    biz = await get_meta(f"biz_user:{uid}")
    try:
        if biz:
            await call.bot.send_message(uid, text, business_connection_id=biz)
        else:
            await call.bot.send_message(uid, text)
    except Exception as exc:  # noqa: BLE001
        return await call.answer(f"Could not send: {str(exc)[:120]}", show_alert=True)
    await set_meta(f"adm_reply:{uid}", str(time.time()))
    await set_meta(f"sugg:{uid}", "")
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await call.answer("Sent")


@router.message(Command("aistyle"), PRIVATE)
@admin_only
async def cmd_aistyle(message: Message, command: CommandObject):
    """Teach the AI how you write: /aistyle <description> · /aistyle clear."""
    arg = (command.args or "").strip()
    if arg.lower() == "clear":
        await set_meta("ai_style", "")
        return await message.answer("Writing style cleared.")
    if arg:
        await set_meta("ai_style", arg[:500])
        return await message.answer("Writing style saved. The AI follows it in every reply.")
    current = await get_meta("ai_style", "")
    await message.answer("<b>AI writing style</b>\n" + (f"<code>{esc(current)}</code>" if current else "default (short, professional)") +
                         "\n\n/aistyle <text> to set, /aistyle clear to reset.\nExample: /aistyle Short sentences, polite, call students 'aap', no emojis.",
                         parse_mode="HTML")
