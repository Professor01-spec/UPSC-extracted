"""Daily IST study prompts. Dispatch and queue rows commit together, once per local date."""
import json
from datetime import timezone
from aiogram import Router, F
from aiogram.filters import Command
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert

from config import ADMIN_ID
from database import async_session, Dispatch, ScheduledTask, AppMeta, set_meta
from dispatches import audience
from batches import app_btn, share_url
from tgutil import ist_now, btn, kb, get_bot_username

router=Router(name="morning")
router.message.filter(F.chat.type=="private")
TOPICS = (
    ("Polity","Fundamental rights","Compare the scope of Articles 14 and 19."),
    ("Geography","Monsoon","Sketch how seasonal pressure changes affect wind direction."),
    ("Economy","Inflation","Explain how a supply shock differs from a demand shock."),
    ("Environment","Biodiversity","Contrast in situ and ex situ conservation with one example each."),
    ("Modern history","National movement","Compare the aims and methods of Non-Cooperation and Civil Disobedience."),
    ("Science","Space technology","Draw a polar orbit and a geostationary orbit. Give one use for each."),
    ("Ethics","Public service","Describe a conflict of interest and suggest a fair response."),
    ("Polity","Federalism","Name three ways in which states influence national policy."),
    ("Geography","Indian rivers","Compare two Himalayan and two peninsular drainage features."),
    ("Economy","Public finance","Explain the difference between fiscal deficit and revenue deficit."),
    ("Environment","Ecosystems","Draw a food web and predict the effect of losing a predator."),
    ("History","Art and culture","Compare the layouts of Nagara and Dravida temples."),
    ("International relations","Indian Ocean","Mark three maritime chokepoints and explain why they matter."),
    ("Governance","Accountability","How do social audits improve public service delivery?"),
)
PROMPTS=("Write three keywords from memory.","Draw a quick concept map.","List two common misconceptions.",
         "Explain the idea in plain English.","Find one link with a recent news item.")

def daily_id(now):
    return -int(now.strftime("%Y%m%d"))

def plan(now):
    day=now.date().toordinal()
    subject,topic,task=TOPICS[day%len(TOPICS)]
    return (f"🌤 <b>Good morning · {now:%a, %d %b}</b>\n"
            f"🔵 <b>{subject}</b>  ·  {topic}\n\n"
            f"🟢 <b>10 min · Recall</b>\n{task}\n\n"
            f"🟡 <b>5 min · Review</b>\n{PROMPTS[day%len(PROMPTS)]} Check your notes.\n\n"
            "🟣 <b>Study together</b>\nCompare your answer with a study partner.")

def buttons(handle,group):
    base=f"https://t.me/{handle}"
    share=btn("Invite a friend",url=share_url(base+"?start=batchlist","Join me for a daily UPSC study session."))
    if group:
        return kb([btn("Open Batch List",url=base+"?start=batchlist"),share])
    return kb([app_btn(),share],[btn("Pause updates","support:off")])

def in_window(now):
    return 7<=now.hour<10

async def enqueue(bot):
    now=ist_now()
    if not in_window(now):
        return 0
    key=daily_id(now)
    async with async_session.begin() as s:
        if await s.get(Dispatch,key) or await s.scalar(select(AppMeta.value).where(AppMeta.key=="morning_mode"))=="off":
            return 0
        users,groups=await audience(s,"all")
        dest=list(dict.fromkeys(groups+users))
        if not dest:
            return 0
        claim=await s.scalar(insert(Dispatch).values(id=key,total=len(dest)).on_conflict_do_nothing().returning(Dispatch.id))
        if claim is None:
            return 0
        await s.execute(insert(Dispatch).values(id=10*key,total=0))
        handle=await get_bot_username(bot)
        if not handle:
            raise RuntimeError("Missing bot username")
        payload=json.dumps(dict(dispatch=key,handle=handle))
        stamp=now.astimezone(timezone.utc).replace(tzinfo=None)
        for i in range(0,len(dest),500):
            await s.execute(insert(ScheduledTask).values([dict(task_type="morning",chat_id=uid,
                 payload=payload,run_at=stamp,dedupe_key=f"morning:{key}:{uid}") for uid in dest[i:i+500]]))
        return len(dest)

async def deliver(bot,task,ctx):
    from scheduler import no_auto_delete
    now=ist_now()
    data=json.loads(task.payload)
    if (not in_window(now) or daily_id(now)!=data["dispatch"] or not ctx["daily_enabled"]
            or task.chat_id not in ctx["morning_allowed"]):
        return False
    token=no_auto_delete.set(True)
    try:
        sent=await bot.send_message(task.chat_id,plan(now),reply_markup=buttons(data["handle"],task.chat_id<0),
                                   request_timeout=6)
    finally:
        no_auto_delete.reset(token)
    due=now.replace(hour=22,minute=0,second=0,microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    ctx.setdefault("expiry",[]).append(ScheduledTask(task_type="delete_message",chat_id=task.chat_id,
        message_id=sent.message_id,run_at=due,dedupe_key=f"night:{data['dispatch']}:{task.chat_id}",payload=json.dumps(dict(cleanup=10*data["dispatch"]))))
    return True

@router.message(Command("today"))
async def today(message):
    await message.answer(plan(ist_now()),reply_markup=buttons(await get_bot_username(message.bot),message.from_user.id==ADMIN_ID))

@router.message(Command("automation","dailyon","dailyoff"),F.from_user.id==ADMIN_ID)
async def report(message,command):
    if command.command!="automation":
        await set_meta("morning_mode","on" if command.command=="dailyon" else "off")
    now=ist_now()
    async with async_session() as s:
        active=await s.scalar(select(AppMeta.value).where(AppMeta.key=="morning_mode"))!="off"
        users,groups=await audience(s,"all")
        row=await s.get(Dispatch,daily_id(now))
        clean=await s.get(Dispatch,10*daily_id(now))
        remaining=await s.scalar(select(func.count()).select_from(ScheduledTask).where(
            ScheduledTask.dedupe_key.like(f"night:{daily_id(now)}:%")))
    summary=f"Removed {clean.sent} · Failed {clean.failed} · " if clean else ""
    result=(f"Sent {row.sent} · Failed {row.failed} · Skipped {row.skipped} · Pending {row.total-row.sent-row.failed-row.skipped}"
            if row else "No morning run today yet.")
    await message.answer(f"<b>Daily automation</b>  {'🟢 On' if active else '🔴 Paused'}\n"
        f"🔵 07:00 IST · {len(users)} eligible users · {len(groups)} groups\n{result}\n"
        f"🟡 22:00 IST · {summary}{remaining} pending today\n"
        "Times are targets. Pausing leaves cleanup active.\n/today · Preview\n/dailyoff · Pause\n/dailyon · Resume")
