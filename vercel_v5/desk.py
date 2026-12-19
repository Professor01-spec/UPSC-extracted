"""Private admin tools and verified course enquiries."""
import asyncio, json, re, time, secrets
from datetime import datetime, timedelta
from aiogram import Router, F
from aiogram.filters import Command
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert
import batches, dispatches
from config import ADMIN_ID
from database import (async_session, User, UserActivity, UserCourse, Order, ScheduledTask,
                      CourseInterest, set_meta, claim_throttle)
from tgutil import btn,kb,esc,get_bot_username

router=Router(name="desk")
router.message.filter(F.chat.type=="private", F.from_user.id==ADMIN_ID)
router.callback_query.filter(F.message.chat.id==ADMIN_ID, F.from_user.id==ADMIN_ID)


@router.message(Command("offer","seats"))
async def configure(message,command):
    args=(command.args or "").upper().split()
    offer=command.command=="offer"
    if len(args)!=(3 if offer else 2) or not all(re.fullmatch(r"[0-9]{1,5}",x) for x in args[1:]):
        return await message.answer("/offer CSE-231 20 24 (percent, hours) · 0% cancels\n/seats CSE-231 100 (verified total capacity) · 0 hides")
    row=next((c for c in batches.visible(await batches.catalog()) if c['code']==args[0]),None)
    if not row or not row['price'] or batches.quote(row)['match']=='related':
        return await message.answer("Select a priced, matched batch.")
    val=int(args[1])
    if offer:
        if val>99 or not 1<=int(args[2])<=720:
            return await message.answer("Use 0–99% and 1–720 hours.")
        await set_meta(f"sale:{row['id']}",json.dumps([val,int(time.time())+3600*int(args[2])]))
        return await message.answer(f"{args[0]} · {val}% off for {args[2]}h. Best discount applies." if val else "Sale cancelled")
    await set_meta(f"capacity:{row['id']}",str(val))
    await message.answer(f"{args[0]} · Total capacity {val}" if val else "Capacity hidden")


@router.message(Command("profile","profiles"))
async def profile(message,command):
    arg=(command.args or "").strip()
    async with async_session() as s:
        if not re.fullmatch(r"[1-9]\d{0,17}",arg):
            rows=await s.scalars(select(User).where(User.last_seen_at.isnot(None)).order_by(User.last_seen_at.desc()).limit(20))
            return await message.answer("Recent visitors · /profile TELEGRAM_ID\n"+"\n".join(f"{u.id} · {esc(u.first_name or 'Student')}" for u in rows))
        uid=int(arg)
        u=await s.get(User,uid)
        if not u: return await message.answer("Unknown profile")
        interests=list(await s.scalars(select(CourseInterest.course_id).where(CourseInterest.user_id==uid).order_by(CourseInterest.created_at.desc()).limit(10)))
        count=await s.scalar(select(func.count()).select_from(UserCourse).where(UserCourse.user_id==uid))
    names={c['id']:c['code'] for c in await batches.catalog()}
    await message.answer(f"{esc(u.first_name or 'Student')} · {uid}\nLast visit (UTC) {u.last_seen_at or '—'}\nEnrolled {count}\nRecent enquiries "+", ".join(names.get(i,str(i)) for i in interests))


async def enrolled(s,uid,cid):
    return (await s.scalar(select(UserCourse.id).where(UserCourse.user_id==uid,UserCourse.course_id==cid).limit(1))
            or await s.scalar(select(Order.id).where(Order.user_id==uid,Order.course_id==cid,Order.status.in_(["pending","approved","paid"])).limit(1)))


async def enquire(uid,cid,expected):
    row=next((r for r in batches.visible(await batches.catalog()) if r['id']==cid),None)
    if not row: return "Unavailable"
    q=(await batches.priced([row],uid))[0]
    if q["match"]=="related" or not q["price"] or q.get("remaining")==0: return "Unavailable"
    if q["price"]!=expected: return "Price changed. Reopen this batch."
    now=datetime.utcnow()
    reminder_id = None
    async with async_session.begin() as s:
        u=await s.get(User,uid,with_for_update=True)
        if not u or u.is_banned or u.bot_blocked: return "Open /start first."
        if await enrolled(s,uid,cid): return "Already enrolled or pending. Check /mycourses."
        old=await s.get(CourseInterest,(uid,cid))
        if old and old.created_at>now-timedelta(hours=24): return "Request already sent."
        recent=await s.scalar(select(func.count()).select_from(CourseInterest).where(CourseInterest.user_id==uid,CourseInterest.created_at>now-timedelta(hours=1)))
        if recent>=5: return "Please contact support for more batches."
        if old: old.created_at=now
        else: s.add(CourseInterest(user_id=uid,course_id=cid,created_at=now))
        data=json.dumps(dict(cid=cid,price=q['price'],code=q['code'],uid=uid))
        from database import InboxItem
        ticket=InboxItem(user_id=uid,source_id=-(secrets.randbits(60)+1),kind="text",
            label=u.first_name or "Student",username=u.username,
            body=f"🛍 Buy request · {q['code']} · ₹{q['price']:g}\n{q['source_name']}\n/profile {uid}")
        s.add(ticket)
        await s.flush()
        s.add(ScheduledTask(task_type="inbox",chat_id=ADMIN_ID,message_id=ticket.id,
                            payload="{}",run_at=now,dedupe_key=f"inbox:{ticket.id}"))
        if not u.daily_optout:
            reminder_id = await s.scalar(insert(ScheduledTask).values(
                task_type="cart_reminder", chat_id=uid, payload=data, run_at=now+timedelta(minutes=30),
                dedupe_key=f"follow:{uid}:{cid}").on_conflict_do_nothing().returning(ScheduledTask.id))
    from reminder_worker import publish
    await publish(reminder_id)
    return "Request sent to admin. No payment taken."


async def follow(bot,task,p):
    if not (task.dedupe_key or "").startswith("follow:") or datetime.utcnow()>task.run_at+timedelta(hours=6): return
    uid,cid=task.chat_id,p['cid']
    async with async_session() as s:
        if not await s.scalar(select(User.id).where(User.id==uid,*dispatches.eligible())) or await enrolled(s,uid,cid): return
    row=next((r for r in batches.visible(await batches.catalog()) if r['id']==cid),None)
    if row:
        q=(await batches.priced([row],uid))[0]
        if q["match"]!="related" and q["price"] and q.get("remaining")!=0:
            await bot.send_message(uid,f"📚 {esc(q['source_name'])}\nStill interested? Current price ₹{q['price']:g}.",
                reply_markup=kb([batches.app_btn("Review batch",view=f"?batch={cid}")]))


@router.message(Command("aistatus"))
async def status(message):
    import ai
    if ai.ai_available() and message.text.endswith(" test"):
        try:
            value=await asyncio.wait_for(ai.call_llm("Reply OK.",[{"role":"user","content":"Connection check"}],max_tokens=15),8)
        except Exception:
            value=None
        return await message.answer("AI provider responded" if value else "AI unavailable · check model, quota and credentials in Vercel.")
    await message.answer("AI routing configured · /aistatus test to check connectivity" if ai.ai_available()
                         else "Local replies only · configure AI_API_KEY and AI_MODEL in Vercel, then redeploy.")


async def auto_reply(message):
    """Only send public catalog tokens to the model. Render answers from local data."""
    from course_assistant import search, terms
    text = message.text or message.caption or ""
    if not text:
        return await message.answer("Your attachment reached the admin.")
    rows = batches.visible(await batches.catalog())
    choices = await search(text, rows, message.from_user.id)
    tokens = terms(text)
    topics = {"prelims":"upsc_prelims","mains":"upsc_mains","current":"upsc_ca","optional":"upsc_optional"}
    if choices:
        options=await batches.priced(choices[:3],message.from_user.id)
        lines=["📚 <b>Matching batches</b>"]
        buttons=[]
        for c in options:
            price="Reference" if c['match']=="related" else f"₹{c['price']:g}" if c['price'] else "Unpriced"
            lines.append(f"{esc(c['source_name'])} · {price}")
            buttons.append([batches.app_btn(c['code']+" · Details",view=f"?batch={c['id']}")])
        return await message.answer("\n".join(lines),reply_markup=kb(*buttons))
    key=next((v for k,v in topics.items() if k in tokens),"all")
    if tokens & {"access","joined","enrolled","खरीदा"}:
        return await message.answer("Check /mycourses for access. Your message has also reached support.")
    if key!="all" or tokens & {"batch","courses","course","buy","price","fees","कोर्स","बैच","कीमत"}:
        return await message.answer("Select a batch to see its medium, price and available brochures.",
                                    reply_markup=kb([batches.app_btn("Browse batches",key)]))
    await message.answer("Your message reached the admin. You can continue here.")
