"""UPSC Prelims countdown: live numbers, colour-coded phase, daily tip."""
from datetime import datetime, time as dtime

from config import PRELIMS_DATE, EXAM_NAME
from tgutil import IST, ist_now, esc, btn, kb, GREEN, BLUE

EXAM_START = datetime.combine(PRELIMS_DATE, dtime(9, 30), tzinfo=IST)  # GS Paper-I, 9:30 AM IST
PREP_WINDOW_DAYS = 365

TIPS = [
    "Aaj 1 PYQ set solve karke galtiyon ko notebook me likho.",
    "NCERT ka ek chapter dobara padho aur 5 line ka summary banao.",
    "Aaj ka current affairs 30 minute me revise karo, notes short rakho.",
    "CSAT ke 20 questions timer lagake solve karo.",
    "Polity ke 10 Articles yaad karo aur unka use likho.",
    "Map practice: aaj ek region ke rivers, ports aur parks mark karo.",
    "Pichhle dino ke notes ka 15 minute quick revision karo.",
    "Mock test ke baad analysis zaroor karo: galti ka kaaran likho.",
    "Economy ka ek concept apne shabdon me 5 line me samjhao.",
    "Mobile 1 ghante ke liye door rakho aur deep study session karo.",
    "Ek weak topic chuno aur aaj sirf usi par 2 ghante lagao.",
    "Aaj ek answer writing practice karo, 150 words me.",
    "History ka ek timeline banao: 10 dates, 10 events.",
    "Environment: aaj ke 5 national parks ya species yaad karo.",
    "Revision > naya source. Aaj purana material dobara padho.",
    "Sone ka time fix rakho. Neend poori hogi to yaad bhi rahega.",
    "Aaj ka target chhota rakho aur use poora karo. Consistency jeetegi.",
    "Science & Tech ka ek recent topic samjho: kya, kyun, kaise.",
    "Apne notes me ek jagah 'Frequently asked' tag lagao.",
    "10 minute ka walk lo, phir dobara padhai shuru karo.",
    "Ek dost ke saath 15 minute discussion: ek topic ek-doosre ko samjhao.",
    "Governance: aaj ek scheme ka objective, beneficiary aur loophole likho.",
    "Aaj ke 25 MCQs solve karo aur elimination technique practice karo.",
    "Geography: ek jalvayu type ke kaaran aur effects yaad karo.",
    "Ethics: ek case study ko 3 stakeholders ke nazariye se likho.",
    "Aaj ka din shuru karne se pehle 3 priorities likho.",
    "Syllabus ka ek topic tick karo. Chhoti jeet bhi jeet hai.",
    "Flashcards se 20 facts revise karo.",
    "International Relations: ek recent summit ke 3 key outcomes likho.",
    "Hafte ka plan dekho: kya pending hai? Aaj ek pending kaam khatam karo.",
]


def _phase(days: int):
    """(emoji, label, tip, square, button style) based on days left."""
    if days > 180:
        return "🟢", "Foundation Zone", "Concepts clear karo, standard books complete karo.", "🟩"
    if days > 90:
        return "🟡", "Revision Zone", "Notes banao aur 2 revision cycle shuru karo.", "🟨"
    if days > 30:
        return "🟠", "Sprint Zone", "Roz test + PYQ, weak areas par focus.", "🟧"
    return "🔴", "Final Lap", "Sirf revision aur mocks. Naya source mat kholo.", "🟥"


def parts(now: datetime | None = None) -> dict:
    now = now or ist_now()
    delta = EXAM_START - now
    secs = int(delta.total_seconds())
    over = secs <= 0
    secs = max(secs, 0)
    return {
        "over": over,
        "days": secs // 86400,
        "hours": (secs % 86400) // 3600,
        "minutes": (secs % 3600) // 60,
        "seconds": secs,
    }


def progress_bar(days: int, square: str) -> tuple[str, int]:
    done = max(0, min(PREP_WINDOW_DAYS, PREP_WINDOW_DAYS - days))
    pct = round(done * 100 / PREP_WINDOW_DAYS)
    filled = round(pct / 10)
    return square * filled + "⬜" * (10 - filled), pct


def daily_tip(now: datetime | None = None) -> str:
    now = now or ist_now()
    return TIPS[now.timetuple().tm_yday % len(TIPS)]


MILESTONES = (365, 300, 200, 150, 100, 75, 60, 45, 30, 21, 14, 10, 7, 5, 3, 2, 1)


def milestone_line(days: int) -> str:
    if days in MILESTONES:
        return f"🚨 <b>Milestone: {days} din baaki!</b> Apna plan ek baar dobara check karo.\n\n"
    return ""


def exam_label() -> str:
    return PRELIMS_DATE.strftime("%d %B %Y (%A)")


def countdown_text(name: str | None = None, *, streak: int | None = None,
                   greeting: bool = True, now: datetime | None = None) -> str:
    now = now or ist_now()
    p = parts(now)
    head = f"Good morning{', ' + esc(name) if name else ''}.\n" if greeting else ""
    if p["over"]:
        return head + f"<b>{esc(EXAM_NAME)}</b> is over. Focus on Mains."
    emoji, label, tip, square = _phase(p["days"])
    bar, pct = progress_bar(p["days"], square)
    lines = [head + milestone_line(p["days"]) + f"<b>{esc(EXAM_NAME)}</b> · {exam_label()}",
             f"{emoji} <b>{p['days']} days</b> remaining ({p['hours']:02d}h {p['minutes']:02d}m)",
             f"{bar} {pct}%", f"{label}: {tip}"]
    if streak:
        lines.append(f"Study streak: {streak} days")
    return "\n".join(lines)


def countdown_dm_kb(bot_username: str = ""):
    return kb(
        [btn("Study check-in", "streak:checkin", style=GREEN), btn("Refresh", "cd:refresh", style=BLUE)],
        [btn("PYQ Practice", "pq:home", style=GREEN), btn("Menu", "menu:main")],
    )


def countdown_group_kb(bot_username: str):
    return kb(
        [btn("Refresh", "cd:refresh", style=BLUE), btn("Start Bot", url=f"https://t.me/{bot_username}?start=start", style=GREEN)],
    )
