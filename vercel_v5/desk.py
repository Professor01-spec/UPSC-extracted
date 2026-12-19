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


@router.message(Command("offersections"))
async def offer_sections(message):
    from sale_campaigns import targets
    entries = [f"{esc(label)} · <code>{esc(key)}</code>" for key,(label,_,target) in targets(batches.visible(await batches.catalog())).items() if target.startswith("s_")]
    for i in range(0,len(entries),25):
        await message.answer("\n".join(entries[i:i+25]))

@router.message(Command("offer","seats"))
async def configure(message,command):
    args=(command.args or "").upper().split()
    offer=command.command=="offer"
    if offer:
        from sale_campaigns import launch
        return await launch(message,args)
    if len(args)!=2 or not all(re.fullmatch(r"[0-9]{1,5}",x) for x in args[1:]):
        return await message.answer("/offer CSE-231 20 24 (percent, hours) · 0% cancels\n/seats CSE-231 100 (verified total capacity) · 0 hides")
    row=next((c for c in batches.visible(await batches.catalog()) if c['code']==args[0]),None)
    if not row or not row['price'] or batches.quote(row)['match']=='related':
        return await message.answer("Select a priced, matched batch.")
    val=int(args[1])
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
    """Answer from the verified catalog and keep account issues in the private inbox."""
    from course_assistant import search, terms

    async def assistant_reply(content, **options):
        return await message.answer("<b>Course Assistant</b>\n" + content, **options)

    text = message.text or message.caption or ""
    if not text:
        return await assistant_reply("Your attachment reached the admin.")
    words = terms(text)
    hindi = bool(re.search(r"[\u0900-\u097f]", text))
    hinglish = bool(words & {"mujhe","chahiye","kaise","kya","kitna","kitne","karna","batao","lena","namaste"})
    def say(english, hindi_text, roman):
        return hindi_text if hindi else roman if hinglish else english

    if words & {"enrolled","mycourses","joined","login","लॉगिन"}:
        return await assistant_reply(say("Open /mycourses for your enrolled batches. The admin also received your message.",
            "अपने बैच खोलने के लिए /mycourses दबाएँ। आपका संदेश एडमिन तक भी पहुँच गया है।",
            "Apne enrolled batches ke liye /mycourses kholen. Aapka message admin ko bhi mil gaya hai."))
    ask_buy = bool(words & {"buy","purchase","enrol","enroll","खरीदना","खरीद","kharidna","lena"})
    ask_doc = bool(words & {"brochure","syllabus","pdf","coverage","duration","ब्रोशर","सिलेबस","अवधि"})
    rows = batches.visible(await batches.catalog())
    choices = await search(text, rows, message.from_user.id)
    if choices:
        options = await batches.priced(choices[:3], message.from_user.id)
        lines = [say("📚 <b>Matching batches</b>", "📚 <b>आपके लिए बैच</b>", "📚 <b>Matching batches</b>")]
        buttons = []
        for c in options:
            ref = c["match"] == "related"
            priced = c["price"] is not None
            price = "Reference" if ref else f"₹{c['price']:g}" if priced else "Price pending"
            medium = {"Both":"हिंदी + English", "Unknown":"Medium unconfirmed"}.get(c["medium"], c["medium"])
            lines.append(f"<b>{esc(c['source_name'])}</b>\n{esc(c['code'])} · {esc(medium)} · {price}")
            if ask_doc:
                if c["description"]:
                    lines.append(esc(c["description"][:340]))
                docs = [doc['label'] for doc in c["documents"][:2]]
                lines.append("📄 " + esc(" · ".join(docs) if docs else say("Brochure unavailable", "ब्रोशर उपलब्ध नहीं है", "Brochure available nahi hai")))
            actions = [batches.app_btn(c["code"]+" · Details", view=f"?batch={c['id']}")]
            if ask_buy and priced and c["price"]>0 and not ref and c.get("remaining")!=0:
                actions.append(btn(say("Request to buy", "खरीद अनुरोध", "Buy request"), f"enq:{c['id']}:{round(c['price']*100)}"))
            buttons.append(actions)
        return await assistant_reply("\n\n".join(lines), reply_markup=kb(*buttons))
    if words & {"upi","gift","payment","भुगतान","पेमेंट"}:
        answer = say("Each batch shows its current price. Use Request to buy to contact the admin. Digital course checkout in Telegram uses Stars.",
            "बैच खोलकर मौजूदा कीमत देखें। खरीद अनुरोध एडमिन को जाता है। Telegram में डिजिटल कोर्स का भुगतान Stars से होता है।",
            "Batch kholkar current price dekhen. Buy request admin ko jayegi. Telegram mein digital course checkout Stars se hota hai.")
    elif ask_doc:
        answer = say("Open the exact batch and tap its brochure in Details. Available documents are labelled by edition.",
            "संबंधित बैच खोलें। Details में उस संस्करण का उपलब्ध ब्रोशर पढ़ सकते हैं।",
            "Apna batch kholen. Details mein us edition ka available brochure padh sakte hain.")
    elif words & {"hi","hello","namaste","नमस्ते","प्रणाम"}:
        answer = say("Hello! Which batch or subject are you looking for?", "नमस्ते! आपको किस विषय या बैच की जानकारी चाहिए?",
            "Namaste! Kaunsa batch ya subject dekhna chahenge?")
    elif ask_buy or words & {"prelims","mains","current","batch","course","optional","price","fees","कोर्स","बैच","कीमत"}:
        answer = say("Which batch would you like? Send its name or code to check the medium, documents and current price.",
            "बैच का नाम या कोड भेजें। माध्यम, ब्रोशर और मौजूदा कीमत देख सकेंगे।",
            "Batch ka naam ya code bhejen. Medium, brochure aur current price mil jayega.")
    else:
        return await assistant_reply(say("Your message reached the admin. You can continue here.",
            "आपका संदेश एडमिन तक पहुँच गया है। आप यहीं बातचीत जारी रख सकते हैं।",
            "Aapka message admin ko mil gaya hai. Aap isi chat mein baat kar sakte hain."))
    await message.answer("<b>Course Assistant</b>\n" + answer, reply_markup=kb([batches.app_btn("📚 Browse batches")]))
