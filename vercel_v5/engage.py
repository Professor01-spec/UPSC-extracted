"""Private-chat engagement: countdown, study streak, leaderboard, referrals, privacy tools.

Everything here is automatic - no admin work. Colour code: 🟢 go/positive, 🔵 info,
🟡 caution, 🔴 danger/removal (inline buttons use Telegram's green/blue/red button styles)."""
import logging
import secrets
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

import countdown as cd
from config import ADMIN_ID, BACKUP_CHANNEL
from database import (
    async_session, User, UserActivity, ContactMessage, FSMRecord, StudyCheckin, StudyStreak,
    Referral, QuizAnswer, PromoCode, ScheduledTask, AiMessage, Feedback, CourseInterest,
)
from tgutil import (
    GREEN, BLUE, RED, btn, kb, esc, ist_today, ist_now, mask_name, get_bot_username, notify_admin,
)

log = logging.getLogger(__name__)
router = Router(name="engage")
router.message.filter(F.chat.type == "private")

BADGES = [(3, "🌱 Seedling"), (7, "🔥 Week Warrior"), (15, "⚡ Fortnight Fighter"),
          (30, "🏅 Monthly Master"), (60, "💎 Diamond Mind"), (100, "👑 Century King")]
REFERRAL_REWARDS = {3: 5, 10: 10, 25: 20}   # referrals -> promo discount %


def week_key(day=None) -> str:
    """Kept under its old name: the leaderboard period key is now the MONTH ('YYYY-MM')."""
    day = day or ist_today()
    return day.strftime("%Y-%m")


def flame(n: int) -> str:
    return "🔴" if n >= 30 else "🟠" if n >= 14 else "🟡" if n >= 7 else "🟢" if n >= 1 else "⚪"


# ================================================================ streak
async def do_checkin(user_id: int) -> dict:
    today = ist_today()
    async with async_session() as s:
        res = await s.execute(pg_insert(StudyCheckin).values(user_id=user_id, day=today)
                              .on_conflict_do_nothing())
        is_new = (res.rowcount or 0) == 1
        await s.execute(pg_insert(StudyStreak).values(user_id=user_id, current=0, best=0, total_days=0)
                        .on_conflict_do_nothing())
        st = (await s.execute(select(StudyStreak).where(StudyStreak.user_id == user_id)
                              .with_for_update())).scalar_one()
        badge = None
        saved = False
        if is_new:
            gap = (today - st.last_checkin).days if st.last_checkin else None
            if gap == 1:
                st.current += 1
            elif gap == 2 and st.freezes > 0 and st.current > 0:
                st.freezes -= 1            # one missed day is forgiven automatically
                st.current += 1
                saved = True
            else:
                st.current = 1
            st.last_checkin = today
            st.best = max(st.best, st.current)
            st.total_days += 1
            badge = next((name for n, name in BADGES if n == st.current), None)
            if badge and st.current >= 7:
                st.freezes = min(2, st.freezes + 1)      # every badge from day 7 earns a freeze (max 2)
        out = {"new": is_new, "current": st.current, "best": st.best, "total": st.total_days,
               "badge": badge, "saved": saved, "freezes": st.freezes}
        await s.commit()
    return out


async def streak_info(user_id: int) -> dict:
    today = ist_today()
    monday = today - timedelta(days=6)          # the last 7 days
    async with async_session() as s:
        st = await s.get(StudyStreak, user_id)
        days = {r[0] for r in (await s.execute(
            select(StudyCheckin.day).where(StudyCheckin.user_id == user_id,
                                           StudyCheckin.day >= monday))).all()}
    current = st.current if st else 0
    freezes = st.freezes if st else 0
    if st and st.last_checkin:
        missed = (today - st.last_checkin).days - 1       # days skipped since the last check-in
        if missed >= 2 or (missed == 1 and freezes < 1):
            current = 0  # streak already broken, will restart on next check-in
    return {"current": current, "freezes": freezes, "best": st.best if st else 0, "total": st.total_days if st else 0,
            "week_days": days, "monday": monday, "today": today,
            "done_today": today in days}


def streak_text(info: dict) -> str:
    week = ""
    for i in range(7):
        d = info["monday"] + timedelta(days=i)
        week += "🟩" if d in info["week_days"] else ("🟨" if d == info["today"] else "⬜")
    nxt = next(((n, name) for n, name in BADGES if n > info["current"]), None)
    lines = [
        "🔥 <b>Study Streak</b>",
        "",
        f"{flame(info['current'])} Current: <b>{info['current']} din</b>   🏆 Best: <b>{info['best']}</b>",
        f"📚 Total study days: <b>{info['total']}</b>   🧊 Streak freeze: <b>{info.get('freezes', 0)}</b>",
        "",
        f"Last 7 days: {week}",
        "<i>🟩 padha · 🟨 aaj baaki · ⬜ miss</i>",
    ]
    if nxt:
        lines.append(f"\n🎯 Next badge: <b>{nxt[1]}</b> ({nxt[0] - info['current']} din baaki)")
    lines.append("\n🧊 <i>Har badge (7, 15, 30... din) par ek freeze milta hai: ek din miss hua to streak bach jaati hai.</i>")
    lines.append("✅ Aaj padhai ki? Neeche check-in karo. Streak tootne mat do!")
    return "\n".join(lines)


def streak_kb(done_today: bool):
    first = [btn("✅ Aaj ka check-in ho gaya" if done_today else "✅ Aaj padh liya (Check-in)",
                 "streak:checkin", style=None if done_today else GREEN)]
    return kb(first,
              [btn("🏆 Leaderboard", "lb:open", style=BLUE), btn("📅 Countdown", "cd:refresh", style=BLUE)],
              [btn("⬅ Back", "menu:main")])


async def show_streak(message: Message, user_id: int):
    info = await streak_info(user_id)
    await message.answer(streak_text(info), parse_mode="HTML", reply_markup=streak_kb(info["done_today"]))


@router.message(Command("streak"))
async def cmd_streak(message: Message):
    await show_streak(message, message.from_user.id)


@router.callback_query(F.data == "streak:open")
async def cb_streak_open(call: CallbackQuery):
    info = await streak_info(call.from_user.id)
    await call.message.edit_text(streak_text(info), parse_mode="HTML", reply_markup=streak_kb(info["done_today"]))
    await call.answer()


@router.callback_query(F.data == "streak:checkin")
async def cb_checkin(call: CallbackQuery):
    res = await do_checkin(call.from_user.id)
    if not res["new"]:
        await call.answer("Aaj ka check-in pehle hi ho chuka hai ✅", show_alert=False)
    else:
        msg = f"🔥 Streak {res['current']} din!"
        if res.get("saved"):
            msg = f"🧊 Freeze use hua, streak bach gayi! Ab {res['current']} din."
        if res["badge"]:
            msg = f"🎉 Naya badge: {res['badge']}!"
        await call.answer(msg, show_alert=bool(res["badge"]))
    info = await streak_info(call.from_user.id)
    try:
        if call.message.text and "Study Streak" in call.message.text:
            await call.message.edit_text(streak_text(info), parse_mode="HTML",
                                         reply_markup=streak_kb(info["done_today"]))
        else:
            await call.message.answer(streak_text(info), parse_mode="HTML",
                                      reply_markup=streak_kb(info["done_today"]))
    except Exception:
        pass


# ================================================================ countdown
@router.message(Command("countdown"))
async def cmd_countdown(message: Message):
    info = await streak_info(message.from_user.id)
    await message.answer(cd.countdown_text(message.from_user.first_name, streak=info["current"], greeting=False),
                         parse_mode="HTML", reply_markup=cd.countdown_dm_kb())


@router.callback_query(F.data == "cd:refresh")
async def cb_countdown_refresh(call: CallbackQuery, bot):
    """Works in DMs and in groups: edits the same message with the exact live numbers."""
    in_private = call.message.chat.type == "private"
    if in_private:
        info = await streak_info(call.from_user.id)
        text = cd.countdown_text(call.from_user.first_name, streak=info["current"],
                                 greeting=False)
        markup = cd.countdown_dm_kb()
    else:
        text = cd.countdown_text(None, greeting=False)
        markup = cd.countdown_group_kb(await get_bot_username(bot))
    try:
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=markup,
                                     disable_web_page_preview=True)
        await call.answer("🔄 Updated")
    except Exception:
        await call.answer("Already up to date ✅")


@router.message(Command("countdown_off"))
async def cmd_countdown_off(message: Message):
    async with async_session() as s:
        await s.execute(update(User).where(User.id == message.from_user.id).values(daily_optout=True))
        await s.commit()
    await message.answer("🔕 Daily 7 AM countdown band kar diya. Dobara chalu: /countdown_on")


@router.message(Command("countdown_on"))
async def cmd_countdown_on(message: Message):
    async with async_session() as s:
        await s.execute(update(User).where(User.id == message.from_user.id).values(daily_optout=False))
        await s.commit()
    await message.answer("🔔 Daily 7 AM countdown chalu ho gaya. ✅")


# ================================================================ leaderboard
async def monthly_scores(limit: int = 10) -> tuple[list[tuple[int, int, int, int]], dict]:
    """[(user_id, score, quiz_points, study_days)] sorted desc, plus full score map."""
    wk = week_key()
    monday = ist_today().replace(day=1)       # first day of this month
    async with async_session() as s:
        days = dict((await s.execute(
            select(StudyCheckin.user_id, func.count()).where(StudyCheckin.day >= monday)
            .group_by(StudyCheckin.user_id))).all())
        quiz = dict((await s.execute(
            select(QuizAnswer.user_id, func.count()).where(QuizAnswer.week_key == wk,
                                                           QuizAnswer.is_correct.is_(True))
            .group_by(QuizAnswer.user_id))).all())
    scores = {}
    for uid in set(days) | set(quiz):
        scores[uid] = (quiz.get(uid, 0) * 10 + days.get(uid, 0) * 5, quiz.get(uid, 0) * 10, days.get(uid, 0))
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1][0], kv[0]))[:limit]
    return [(uid, v[0], v[1], v[2]) for uid, v in ranked], scores


async def leaderboard_text(viewer_id: int | None = None) -> str:
    top, scores = await monthly_scores(10)
    if not top:
        return ("🏆 <b>Leaderboard · this month</b>\n\nAbhi koi score nahi. Pehla check-in ya quiz jawab "
                "karke #1 ban jao! 🚀")
    ids = [t[0] for t in top]
    async with async_session() as s:
        names = dict((await s.execute(select(QuizAnswer.user_id, QuizAnswer.name)
                                      .where(QuizAnswer.user_id.in_(ids), QuizAnswer.name.isnot(None)))).all())
        names.update(dict((await s.execute(select(User.id, User.first_name)
                                           .where(User.id.in_(ids), User.first_name.isnot(None)))).all()))
    medals = ["🥇", "🥈", "🥉"]
    lines = ["🏆 <b>Leaderboard · this month</b>", "<i>Quiz +10 · Study check-in +5 · Naam privacy ke liye masked hain</i>", ""]
    for i, (uid, score, qp, dy) in enumerate(top):
        mark = medals[i] if i < 3 else f"{i + 1}."
        lines.append(f"{mark} <b>{esc(mask_name(names.get(uid)))}</b> · {score} pts "
                     f"<i>(📝{qp // 10} · 📚{dy})</i>")
    if viewer_id and viewer_id in scores:
        rank = 1 + sum(1 for v in scores.values() if v[0] > scores[viewer_id][0])
        lines.append(f"\n🟢 Aapka rank: <b>#{rank}</b> · {scores[viewer_id][0]} pts")
    elif viewer_id:
        lines.append("\n🟡 Aap abhi list me nahi ho. Check-in karke shuru karo!")
    lines.append("\n<i>Resets on the 1st of every month.</i>")
    return "\n".join(lines)


@router.message(Command("leaderboard"))
async def cmd_leaderboard(message: Message):
    await message.answer(await leaderboard_text(message.from_user.id), parse_mode="HTML",
                         reply_markup=kb([btn("✅ Check-in", "streak:checkin", style=GREEN)],
                                         [btn("⬅ Back", "menu:main")]))


@router.callback_query(F.data == "lb:open")
async def cb_leaderboard(call: CallbackQuery):
    markup = kb([btn("✅ Check-in", "streak:checkin", style=GREEN)], [btn("⬅ Back", "menu:main")])
    text = await leaderboard_text(call.from_user.id)
    try:
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await call.message.answer(text, parse_mode="HTML", reply_markup=markup)
    await call.answer()


# ================================================================ referrals
async def register_referrer(user_id: int, referrer_id: int) -> bool:
    """Called from /start for brand-new users only. Reward comes later (after backup join)."""
    if not referrer_id or referrer_id == user_id:
        return False
    async with async_session() as s:
        ref = await s.get(User, referrer_id)
        me = await s.get(User, user_id)
        if not ref or not me or me.referred_by:
            return False
        me.referred_by = referrer_id
        await s.commit()
    return True


async def _make_promo(owner_id: int, pct: int, prefix: str) -> str:
    code = f"{prefix}-{secrets.token_hex(3).upper()}"
    async with async_session() as s:
        s.add(PromoCode(code=code, discount=pct, is_active=True, owner_id=owner_id, uses_left=1))
        await s.commit()
    return code


async def credit_referral(bot, user_id: int) -> None:
    """Idempotent: pays out once the referred user has verified (joined backup channel)."""
    async with async_session() as s:
        me = await s.get(User, user_id)
        if not me or not me.referred_by or me.referred_by == user_id:
            return
        referrer_id = me.referred_by
        res = await s.execute(pg_insert(Referral).values(referrer_id=referrer_id, referred_id=user_id,
                                                         created_at=datetime.utcnow())
                              .on_conflict_do_nothing(index_elements=[Referral.referred_id]))
        if (res.rowcount or 0) == 0:
            return
        count = (await s.execute(select(func.count()).select_from(Referral)
                                 .where(Referral.referrer_id == referrer_id))).scalar_one()
        today_n = (await s.execute(select(func.count()).select_from(Referral).where(
            Referral.referrer_id == referrer_id, Referral.created_at >= datetime.utcnow() - timedelta(days=1)))).scalar_one()
        await s.commit()
    from config import MAX_REFERRALS_PER_DAY
    if today_n > MAX_REFERRALS_PER_DAY:      # abuse guard: rewards pause, admin is told once
        from database import claim_throttle
        if await claim_throttle(f"refabuse:{referrer_id}", 86400):
            await notify_admin(bot, f"Referral spike: user <code>{referrer_id}</code> got {today_n} referrals in 24h. "
                                    "Rewards are paused for this user today.", parse_mode="HTML")
        return
    first_name = me.first_name
    try:
        text = (f"🎉 <b>{esc(mask_name(first_name))}</b> aapke invite link se judh gaya!\n"
                f"Ab tak total: <b>{count}</b> dost 🟢")
        nxt = next((n for n in sorted(REFERRAL_REWARDS) if n > count), None)
        if nxt:
            text += f"\n🎯 Next reward {nxt - count} invite door ({REFERRAL_REWARDS[nxt]}% promo code)."
        await bot.send_message(referrer_id, text, parse_mode="HTML")
        if count in REFERRAL_REWARDS:
            pct = REFERRAL_REWARDS[count]
            code = await _make_promo(referrer_id, pct, "INVITE")
            await bot.send_message(
                referrer_id,
                f"🎁 <b>Reward unlocked!</b> {count} invites ho gaye.\n\n"
                f"Aapka <b>{pct}% off</b> promo code (sirf aapke liye, 1 baar):\n<code>{code}</code>\n\n"
                "Use karne ke liye: /applypromo", parse_mode="HTML", protect_content=False)
        welcome = await _make_promo(user_id, 5, "WELCOME")
        await bot.send_message(
            user_id,
            "🎁 <b>Welcome gift!</b> Dost ke invite se aaye ho, to ye <b>5% off</b> code aapke liye "
            f"(1 baar):\n<code>{welcome}</code>\n\nUse karne ke liye: /applypromo",
            parse_mode="HTML", protect_content=False)
    except Exception:
        log.exception("referral notification failed")


async def invite_text(bot, user_id: int) -> str:
    username = await get_bot_username(bot)
    async with async_session() as s:
        count = (await s.execute(select(func.count()).select_from(Referral)
                                 .where(Referral.referrer_id == user_id))).scalar_one()
    nxt = next((n for n in sorted(REFERRAL_REWARDS) if n > count), None)
    ladder = " · ".join(f"{n} → {p}% off" for n, p in REFERRAL_REWARDS.items())
    lines = [
        "🎁 <b>Invite & Earn</b>",
        "",
        "Apne UPSC dosto ko bhejo. Jab wo join karke backup channel verify karenge, "
        "aapko reward mil jayega. Dost ko bhi welcome gift milta hai.",
        "",
        f"🟢 Invites verified: <b>{count}</b>",
        f"🏅 Rewards: {ladder}",
    ]
    if nxt:
        lines.append(f"🎯 Next reward ke liye <b>{nxt - count}</b> aur invite.")
    lines += ["", "🔗 <b>Aapka link</b> (tap karke copy karo):",
              f"<code>https://t.me/{username}?start=ref_{user_id}</code>"]
    return "\n".join(lines)


async def _show_invite(target, bot, user_id: int):
    """Always a NEW unprotected message so the invite link can be copied/shared."""
    text = await invite_text(bot, user_id)
    username = await get_bot_username(bot)
    share = (f"https://t.me/share/url?url=https://t.me/{username}?start=ref_{user_id}"
             "&text=UPSC%20ke%20liye%20best%20courses%20aur%20daily%20quiz")
    markup = kb([btn("📤 Dosto ko bhejo", url=share, style=GREEN)], [btn("⬅ Back", "menu:main")])
    await target.answer(text, parse_mode="HTML", reply_markup=markup, protect_content=False)


@router.message(Command("invite"))
async def cmd_invite(message: Message, bot):
    await _show_invite(message, bot, message.from_user.id)


@router.callback_query(F.data == "ref:open")
async def cb_invite(call: CallbackQuery, bot):
    await _show_invite(call.message, bot, call.from_user.id)
    await call.answer()


# ================================================================ onboarding (stage + medium)
@router.callback_query(F.data.startswith("ob:stage:"))
async def cb_ob_stage(call: CallbackQuery):
    from keyboards import onboarding_medium_kb
    async with async_session() as s:
        await s.execute(update(User).where(User.id == call.from_user.id).values(stage=call.data.split(":")[2]))
        await s.commit()
    await call.message.edit_text("Preferred medium?", reply_markup=onboarding_medium_kb())
    await call.answer()


@router.callback_query(F.data.startswith("ob:med:"))
async def cb_ob_medium(call: CallbackQuery):
    async with async_session() as s:
        await s.execute(update(User).where(User.id == call.from_user.id).values(medium=call.data.split(":")[2]))
        await s.commit()
    await call.message.edit_text("Saved. Use the menu to continue.", reply_markup=kb([btn("Menu", "menu:main", style=GREEN)]))
    await call.answer()


# ================================================================ community hub
@router.callback_query(F.data == "hub:open")
async def cb_hub(call: CallbackQuery):
    text = ("👥 <b>Community & Rewards</b>\n\n"
            "🔥 Daily study streak  ·  🏆 Monthly leaderboard\n"
            "📝 Roz raat 8 baje group quiz  ·  🎁 Invite karo, discount pao\n"
            "📅 Roz subah 7 baje Prelims countdown")
    markup = kb(
        [btn("📅 Countdown", "cd:refresh", style=BLUE), btn("🔥 Streak", "streak:open", style=GREEN)],
        [btn("🏆 Leaderboard", "lb:open", style=BLUE), btn("🎁 Invite & Earn", "ref:open", style=GREEN)],
        [btn("📢 Community Channel", url=BACKUP_CHANNEL if str(BACKUP_CHANNEL).startswith("http")
             else f"https://t.me/{str(BACKUP_CHANNEL).lstrip('@')}")],
        [btn("⬅ Back", "menu:main")],
    )
    try:
        await call.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except Exception:
        await call.message.answer(text, parse_mode="HTML", reply_markup=markup)
    await call.answer()


# ================================================================ privacy
PRIVACY_TEXT = (
    "🔒 <b>Aapki Privacy</b>\n\n"
    "🟢 <b>Hum kya store karte hain:</b> Telegram ID, naam/username, course orders, support messages, "
    "study streak. Phone number, location ya IP hum nahi lete.\n\n"
    "🟡 <b>Admin ko dikhta hai:</b> bot se ki gayi aapki baatein aur activity Professor ko support aur safety ke liye "
    "dikhti hain. Group messages bhi admin tak pahunch sakte hain.\n\n"
    "🟡 <b>AI assistant:</b> support chat, group moderation and payment-screenshot reading use external AI services "
    "(Google Gemini / xAI Grok). Only the message text (or screenshot) is sent, never your name, ID or username.\n\n"
    "🟡 <b>Personal chats:</b> if you write to the owner's personal account, an automated assistant may reply on his behalf "
    "while he is away.\n\n"
    "Support messages and attachments go to the private admin inbox. Never send passwords or OTPs.\n\n"
    "🟢 <b>Chat auto-delete:</b> bot chat ke messages 24 ghante baad khud delete ho jaate hain. Bot ke messages forward/save "
    "nahi ho sakte (Android par screenshot bhi block).\n\n"
    "🟢 <b>Admin ki pehchaan hidden:</b> support aur group replies bot ke through jaate hain.\n\n"
    "🟡 <b>Payment proof:</b> approve/reject ke baad gift card code database se hata diya jaata hai.\n\n"
    "🔵 <b>Purane logs:</b> 90 din se purani activity khud delete ho jaati hai.\n\n"
    "Imported profile aur contact details encrypted archive se bhi delete honge.\n"
    "🔴 <b>Apna data delete karna ho:</b> /deletemydata"
)


@router.message(Command("privacy"))
async def cmd_privacy(message: Message):
    await message.answer(PRIVACY_TEXT, parse_mode="HTML",
                         reply_markup=kb([btn("🗑 Mera data delete karo", "priv:ask", style=RED)],
                                         [btn("⬅ Back", "menu:main")]))


@router.message(Command("deletemydata"))
async def cmd_delete_my_data(message: Message):
    await _ask_delete(message)


async def _ask_delete(message: Message):
    await message.answer(
        "🔴 <b>Data delete confirm karo</b>\n\n"
        "Ye hata diya jayega: activity log, support chat history, AI chat memory, streak, quiz score, invite record.\n"
        "Ye rahega (hisaab/access ke liye): aapke course orders aur purchased courses.\n\n"
        "Ye action wapas nahi hota.", parse_mode="HTML",
        reply_markup=kb([btn("🗑 Haan, delete karo", "priv:yes", style=RED)],
                        [btn("↩️ Nahi, rehne do", "priv:no", style=GREEN)]))


@router.callback_query(F.data == "priv:ask")
async def cb_priv_ask(call: CallbackQuery):
    await _ask_delete(call.message)
    await call.answer()


@router.callback_query(F.data == "priv:no")
async def cb_priv_no(call: CallbackQuery):
    await call.message.edit_text("👍 Theek hai, kuch delete nahi hua.")
    await call.answer()


@router.callback_query(F.data == "priv:yes")
async def cb_priv_yes(call: CallbackQuery, bot):
    uid = call.from_user.id
    await delete_user_data(uid)
    await call.message.edit_text(
        "✅ Aapka personal data delete ho gaya.\nOrders/purchased courses access ke liye safe rakhe gaye hain.")
    await call.answer()
    await notify_admin(bot, f"🗑 User <code>{uid}</code> ne apna data delete karwaya.", parse_mode="HTML")


async def delete_user_data(uid: int) -> None:
    async with async_session() as s:
        from database import LegacyProfile, InboxItem
        await s.execute(delete(InboxItem).where(InboxItem.user_id == uid))
        await s.execute(delete(LegacyProfile).where(LegacyProfile.user_id == uid))
        for model in (UserActivity, ContactMessage):
            await s.execute(delete(model).where(model.user_id == uid))
        await s.execute(delete(StudyCheckin).where(StudyCheckin.user_id == uid))
        await s.execute(delete(StudyStreak).where(StudyStreak.user_id == uid))
        await s.execute(delete(QuizAnswer).where(QuizAnswer.user_id == uid))
        await s.execute(delete(Referral).where(Referral.referred_id == uid))
        await s.execute(delete(AiMessage).where(AiMessage.user_id == uid))
        await s.execute(delete(Feedback).where(Feedback.user_id == uid))
        await s.execute(delete(CourseInterest).where(CourseInterest.user_id == uid))
        await s.execute(delete(FSMRecord).where(FSMRecord.key.like(f"%:{uid}:{uid}:%")))
        await s.execute(delete(ScheduledTask).where(ScheduledTask.chat_id == uid,
                                                    ScheduledTask.task_type.in_(["dm", "copy_dm", "cart_reminder"])))
        await s.execute(update(PromoCode).where(PromoCode.owner_id == uid).values(is_active=False))
        await s.execute(update(User).where(User.id == uid).values(
            username=None, first_name="Deleted user", daily_optout=True, referred_by=None, last_seen_at=None))
        await s.commit()


# ================================================================ focus timer
@router.message(Command("focus"))
async def cmd_focus(message: Message):
    """/focus [minutes] - the bot pings you when the session ends and counts it as a study day."""
    from scheduler import schedule_task
    parts = (message.text or "").split()
    try:
        minutes = max(10, min(120, int(parts[1]))) if len(parts) > 1 else 25
    except ValueError:
        minutes = 25
    uid = message.from_user.id
    if not await claim_throttle_focus(uid):
        return await message.answer("⏱ Ek focus session pehle se chal raha hai. Use poora karo! 💪")
    await schedule_task("focus_done", uid, payload={"minutes": minutes}, delay_seconds=minutes * 60)
    await message.answer(f"🎯 <b>Focus mode ON — {minutes} minute</b>\nMobile door rakho, padhai shuru. "
                         "Khatam hote hi main yaad dilaunga aur aaj ka study day count kar dunga. ✅")


async def claim_throttle_focus(uid: int) -> bool:
    from database import claim_throttle
    return await claim_throttle(f"focus:{uid}", 10 * 60)


async def complete_focus(bot, user_id: int, minutes: int) -> None:
    res = await do_checkin(user_id)
    extra = f"🔥 Streak: <b>{res['current']} din</b>" if res["new"] else "✅ Aaj ka study day pehle hi count ho chuka tha."
    await bot.send_message(
        user_id, f"⏰ <b>{minutes} minute ka focus session complete!</b> 🎉\n{extra}\n\nThoda break lo, phir ek aur round?",
        reply_markup=kb([btn("🎯 Dobara 25 min", "focus:again", style=GREEN)]))


@router.callback_query(F.data == "focus:again")
async def cb_focus_again(call: CallbackQuery):
    from scheduler import schedule_task
    if not await claim_throttle_focus(call.from_user.id):
        return await call.answer("Session pehle se chal raha hai.", show_alert=True)
    await schedule_task("focus_done", call.from_user.id, payload={"minutes": 25}, delay_seconds=25 * 60)
    await call.answer("🎯 25 minute focus shuru!")


# ================================================================ post-purchase feedback
@router.callback_query(F.data.startswith("fb:"))
async def cb_feedback(call: CallbackQuery, bot):
    _, order_id, rating = call.data.split(":")
    order_id, rating = int(order_id), int(rating)
    async with async_session() as s:
        res = await s.execute(pg_insert(Feedback).values(order_id=order_id, user_id=call.from_user.id,
                                                         rating=rating, created_at=datetime.utcnow())
                              .on_conflict_do_nothing())
        stored = (res.rowcount or 0) > 0
        await s.commit()
    if not stored:
        return await call.answer("Aapka feedback pehle hi mil chuka hai. 🙏", show_alert=True)
    if rating >= 4:
        await call.message.edit_text(
            "🙏 <b>Shukriya!</b> Aapka feedback mil gaya.\nDost ko bhi batao to unhe welcome gift milega aur aapko reward:",
            reply_markup=kb([btn("🎁 Invite & Earn", "ref:open", style=GREEN)]))
    else:
        await call.message.edit_text("🙏 Feedback ke liye shukriya. Professor aapse is par khud baat karenge.")
        await notify_admin(bot, f"⚠️ <b>Low rating {rating}/5</b>\n🆔 User ID: <code>{call.from_user.id}</code>\n"
                                f"Order #{order_id}. Is message par reply karke user se baat karo.", parse_mode="HTML")
    await call.answer()


@router.callback_query(F.data == "eval:again")
async def cb_eval_again(call: CallbackQuery, state):
    from ai_handlers import begin_evaluation
    await begin_evaluation(call.message, state)
    await call.answer()


# ================================================================ queued DM builders
def build_dm(kind: str, user_id: int, payload: dict, ctx: dict):
    """Return (html_text, markup) for a queued DM, or None to skip it."""
    if kind == "cart_nudge":
        return (esc(str(payload.get("text", ""))),
                kb([btn(f"Buy · Rs {payload.get('price')}", f"buy:{payload.get('course_id')}", style=GREEN)]))
    name = ctx["names"].get(user_id)
    streak_cur, last = ctx["streaks"].get(user_id, (0, None))
    today = ist_today()
    alive = bool(last and last >= today - timedelta(days=1))
    shown_streak = streak_cur if alive else 0

    if kind == "countdown":
        return cd.countdown_text(name, streak=shown_streak), cd.countdown_dm_kb()

    if kind == "streak_nudge":
        if not (alive and last == today - timedelta(days=1)):
            return None  # already checked in today or no streak to protect
        text = (f"{flame(shown_streak)} <b>{esc(name or 'Aspirant')}</b>, aapka <b>{shown_streak} din</b> ka "
                "streak khatre me hai!\n\nAaj ka check-in abhi bhi baaki hai. Ek tap me bachao 👇\n\n"
                f"⏳ Prelims me <b>{cd.parts()['days']} din</b> baaki.")
        return text, kb([btn("✅ Aaj padh liya (Check-in)", "streak:checkin", style=GREEN)],
                        [btn("🔕 Reminder band", "priv:mute", style=None)])

    if kind == "winback":
        p = cd.parts()
        emoji = cd._phase(p["days"])[0] if not p["over"] else "🏁"
        text = (f"👋 <b>{esc(name or 'Aspirant')}</b>, kaafi din ho gaye!\n\n"
                f"{emoji} Prelims me sirf <b>{p['days']} din</b> baaki hain. Ek chhota step aaj hi lo:\n"
                "📝 Group me roz ka quiz  ·  🔥 Streak  ·  🏆 Monthly leaderboard\n\n"
                "Wapas aao, hum yahin hain. 💪")
        return text, kb([btn("📚 Courses dekho", "menu:main", style=GREEN),
                         btn("🔥 Streak shuru karo", "streak:open", style=BLUE)])
    if kind == "link_updated":
        return (f"The group access link for <b>{esc(str(payload.get('course', 'your course'))[:80])}</b> was updated.\n"
                "Open My Courses to get the new link.", kb([btn("My Courses", "mycourses:open", style=GREEN)]))

    if kind == "onboard":
        text = (f"🎉 <b>{esc(name or 'Aspirant')}</b>, <b>{esc(str(payload.get('course', 'aapka course'))[:80])}</b> ke saath "
                "padhai shuru ho gayi? Chhoti tips:\n\n"
                "🟢 Roz ek fixed time par padho\n🔵 Notes ko apne shabdon me summarise karo\n"
                "🟡 Har hafte ek revision slot rakho\n\n"
                "Koi dikkat ho to bas yahan likho. 🙂")
        return text, kb([btn("🔥 Study streak shuru karo", "streak:open", style=GREEN),
                         btn("💬 Madad chahiye", "contact:open", style=BLUE)])

    if kind == "feedback":
        oid = payload.get("order_id", 0)
        text = (f"⭐ <b>{esc(name or 'Aspirant')}</b>, <b>{esc(str(payload.get('course', 'course'))[:80])}</b> kaisa laga?\n"
                "Ek tap me rating do, isse hum behtar bante hain.")
        return text, kb([btn(f"{n} ⭐", f"fb:{oid}:{n}", style=(GREEN if n >= 4 else None)) for n in (1, 2, 3, 4, 5)])

    if kind == "price_drop":
        text = (f"🔻 <b>Price drop!</b>\n\n<b>{esc(str(payload.get('course', ''))[:90])}</b>\n"
                f"Pehle: <s>₹{payload.get('old')}</s> → Ab: <b>₹{payload.get('new')}</b>\n\n"
                "Aapne ye course dekha tha, isliye bata rahe hain.")
        return text, kb([btn("🛒 Course kholo", f"buy:{payload.get('course_id')}", style=GREEN)])

    return None


@router.callback_query(F.data == "priv:mute")
async def cb_mute_reminders(call: CallbackQuery):
    async with async_session() as s:
        await s.execute(update(User).where(User.id == call.from_user.id).values(daily_optout=True))
        await s.commit()
    await call.answer("🔕 Daily reminders band. /countdown_on se wapas chalu.", show_alert=True)
