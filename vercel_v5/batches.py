"""Read-only catalog. Membership is checked by the private guards and Mini App API."""
import re
from datetime import datetime, timedelta
from pricing import visible, quote
from database import Offer, User
import time
from urllib.parse import urlencode
from aiogram import Router, F
from aiogram.filters import Command
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from config import WEBAPP_BASE_URL, ADMIN_ID
from database import SECTION_TREE, async_session, Course, Section, UserCourse, course_sections
from course_seed_data import COURSE_SEED
from editions import display,edition
from tgutil import btn, kb, esc, get_bot_username

router = Router(name="batches")
router.message.filter(F.chat.type=="private")
router.callback_query.filter(F.message.chat.type=="private")
codes={row[0]:row[-1] for row in COURSE_SEED}
seed_tags={row[0]:row[5] for row in COURSE_SEED}
# Keep the catalog navigation stable even on databases with older reparented sections.
canonical={key:[[parent,title],[key,label]]
           for (parent,title,_),children in SECTION_TREE.items() for key,label,_ in children}
_cache = None
GUIDE = ("<b>Batch List · Target 2027</b>\nFoundation · 2027–28\nBrowse by exam and subject. Search by batch code, year or faculty. "
         "Use ★ to save batches on this device. Open My Batches for access already granted to you.")


async def catalog():
    global _cache
    if _cache and time.monotonic()-_cache[0]<60:
        return _cache[1]
    async with async_session() as s:
        sections={r.id:r for r in await s.execute(select(Section.id,Section.key,Section.name,Section.parent_id,
            Section.sort_order).where(Section.is_active.is_(True)).order_by(Section.sort_order,Section.id))}
        links={}
        for cid,sid in await s.execute(select(course_sections.c.course_id,course_sections.c.section_id)):
            if sid in sections:
                links.setdefault(cid,[]).append(sid)
        rows=await s.execute(select(Course.id,Course.name,Course.faculty,Course.medium,Course.notes,
            Course.price,Course.is_trending).where(Course.is_active.is_(True)).order_by(Course.id))
    result=[]
    for c in rows:
        paths=[]
        for sid in sorted(links.get(c.id,[]),key=lambda i:(sections[i].sort_order,i)):
            path=[]
            seen=set()
            while sid in sections and sid not in seen:
                seen.add(sid)
                sec=sections[sid]
                path.insert(0,[sec.key,sec.name])
                sid=sec.parent_id
            leaf=path[-1][0]
            if leaf in canonical:
                path=canonical[leaf]
            paths.append(path)
        # Some seed tags predate the section tree. Preserve their original subject labels.
        for key in seed_tags.get(c.name,[]):
            if any(key==tag for path in paths for tag,_ in path):
                continue
            if key in canonical:
                paths.append(canonical[key])
            elif key.startswith("net_jrf_") and key!="net_jrf_all":
                paths.append([["net_jrf","NET / JRF"],[key,key[8:].replace("_"," ").title()]])
            elif key=="optional_physics":
                paths.append([["upsc_optional","UPSC Optional"],[key,"Physics"]])
        title,target=edition(c.name,paths)
        result.append(dict(id=c.id,name=display(c.name,paths),title=title,target=target,source_name=c.name,code=codes.get(c.name,f"B-{c.id}"),faculty=c.faculty,
            medium=c.medium,notes=c.notes,price=float(c.price) if c.price is not None else None,
            trending=bool(c.is_trending),paths=paths or [[["other","Other batches"]]]))
    if result: _cache=(time.monotonic(),result)
    return result


def app_btn(label="📚 Batch List",key="all",view=""):
    query={"v":"2027d"}
    if key!="all":
        query["category"]=key
    return btn(label,web_app=f"{WEBAPP_BASE_URL}/webapp/section/all?{urlencode(query)}{view.replace('?', '&')}")


def keys():
    return kb([app_btn("Open all batches")],
              [app_btn("Foundation 2027–28",view="?track=foundation"),app_btn("Current Affairs 2027","upsc_ca")],
              [app_btn("Prelims 2027","upsc_prelims"),app_btn("Mains 2027","upsc_mains")],
              [app_btn("Test series","test_series"),app_btn("Optional","upsc_optional")],
              [app_btn("State PSC","state_psc"),app_btn("NET / JRF","net_jrf")],
              [app_btn("★ Saved",view="?saved=1"),btn("My Batches","library:mine")],
              [btn("Invite friends","library:share"),btn("Home","support:home")])


def share_url(link,text):
    return "https://t.me/share/url?"+urlencode(dict(url=link,text=text))


async def invite(bot,send):
    link=f"https://t.me/{await get_bot_username(bot)}?start=batchlist"
    await send(f"<b>Study together</b>\nInvite a study partner to explore batches and compare notes.\n{link}",
        reply_markup=kb([btn("Share on Telegram",url=share_url(link,"Find your exam and shortlist batches with me."))],
                        [app_btn()]))


async def owned(uid,send):
    async with async_session() as s:
        rows=(await s.execute(select(Course.id,Course.name).join(UserCourse,UserCourse.course_id==Course.id)
            .where(UserCourse.user_id==uid).distinct().order_by(Course.name))).all()
    if not rows:
        return await send("<b>My Batches</b>\nNo batches linked yet. If you expected access, send the batch code to /contact.",reply_markup=kb([app_btn()]))
    items={x["id"]:x for x in await catalog()}
    def label(cid,name):
        c=items.get(cid)
        if not c:
            return name[:60]
        return f"{c['code']} · {c['target']} · {c['title']}"[:62]
    for offset in range(0,len(rows),20):
        await send("<b>My Batches</b>\nChoose a batch to open its group.",reply_markup=kb(
            *[[btn(label(cid,name),f"mc:link:{cid}")] for cid,name in rows[offset:offset+20]],[app_btn()]))


@router.callback_query(F.data.regexp(r"^mc:link:[0-9]{1,9}$"))
async def access(call):
    cid=int(call.data.split(":")[-1])
    async with async_session() as s:
        link=await s.scalar(select(Course.group_link).join(UserCourse,UserCourse.course_id==Course.id)
            .where(UserCourse.user_id==call.from_user.id,Course.id==cid))
    from catalog_links import status
    link=(link or "").strip()
    state=status(link)
    if state=="managed":
        try:
            link=(await call.bot.create_chat_invite_link(chat_id=int(link) if link.startswith("-") else link,
                    creates_join_request=True,name=f"Access_U{call.from_user.id}_C{cid}",
                    expire_date=int(time.time())+86400)).invite_link
        except TelegramAPIError:
            link=None
    if state in ("missing","review") or not link:
        item=next((x for x in await catalog() if x["id"]==cid),None)
        code=item["code"] if item else "this batch"
        return await call.message.answer(f"Group access unavailable. Send <code>Access help {esc(code)}</code> in this chat to contact the admin.",
            reply_markup=kb([app_btn("Batch details",view=f"?batch={cid}")],[btn("Public communities","directory:public")]) if item else None)
    await call.message.answer("Your batch access · If the link has expired, send the batch code here for help.",reply_markup=kb([btn("Open group",url=link)]))


async def priced(rows, uid):
    from database import AppMeta,Feedback
    from sqlalchemy import func,distinct,or_
    import json
    from datetime import timezone
    async with async_session() as session:
        meta=dict((await session.execute(select(AppMeta.key,AppMeta.value).where(or_(
            AppMeta.key.like("sale:%"),AppMeta.key.like("capacity:%"))))).all())
        enrolled=dict((await session.execute(select(UserCourse.course_id,func.count(distinct(UserCourse.user_id))).group_by(UserCourse.course_id))).all())
        from database import Order
        purchased = dict((await session.execute(select(Order.course_id, func.max(Order.id)).where(
            Order.user_id == uid, Order.status.in_(("approved","paid"))).group_by(Order.course_id))).all())
        # One current rating per verified buyer and course, including older feedback
        # rows whose course_id was never filled by the old order-based feedback flow.
        ranked = select(Order.course_id.label("cid"), Feedback.rating.label("rating"),
                        func.row_number().over(partition_by=(Order.course_id, Order.user_id),
                        order_by=(Feedback.created_at.desc(), Feedback.order_id.desc())).label("n")).join(
            Order, Order.id == Feedback.order_id).where(Order.user_id == Feedback.user_id,
            Order.status.in_(("approved","paid")), Feedback.rating.between(1,5)).subquery()
        reviews = {cid: (round(float(avg), 1), count) for cid, avg, count in await session.execute(
            select(ranked.c.cid, func.avg(ranked.c.rating), func.count()).where(ranked.c.n == 1).group_by(ranked.c.cid))}
        offers = await session.execute(select(Offer.course_id, Offer.amount_off, Offer.expires_at).where(
            Offer.user_id == uid, Offer.used.is_(False), Offer.expires_at > datetime.utcnow()))
        discounts={cid:(amount,int(end.replace(tzinfo=timezone.utc).timestamp())) for cid,amount,end in offers}
    result=[]
    for row in rows:
        cid=row["id"]
        keys = {"sale:all",f"sale:{cid}"} | {"sale:section:"+k for path in row["paths"] for k,_ in path}
        live=[json.loads(meta[k])[:2] for k in keys if k in meta]
        pct,expiry=max(((p,e) for p,e in live if e>time.time() and p>0), default=(0,0))
        amount,end=discounts.get(cid,(0,0))
        sale=round((row['price'] or 0)*pct/100,2) if expiry>time.time() else 0
        if sale>amount: amount,end=sale,expiry
        item=quote(row,amount)
        item["can_review"] = cid in purchased
        if item['match']!='related':
            if amount and item['price']:
                item.update(price=round(item['price'],2),expires=end,percent=pct if sale==amount else 0)
            capacity=int(meta.get(f"capacity:{cid}",0))
            if capacity: item['remaining']=max(0,capacity-enrolled.get(cid,0))
            if cid in reviews: item['rating'],item['reviews']=reviews[cid]
        result.append(item)
    return result


@router.message(Command("batchoffer"), F.from_user.id == ADMIN_ID)
async def batch_offer(message):
    parts = message.text.split()
    if len(parts)!=4 or not re.fullmatch(r"[1-9][0-9]{0,17}",parts[1]) or not re.fullmatch(r"[0-9]{1,6}",parts[3]):
        return await message.answer("Use /batchoffer USER_ID CSE-001 RUPEES_OFF (24 hours, 0 cancels)")
    uid, amount = int(parts[1]), int(parts[3])
    row = next((x for x in visible(await catalog()) if x["code"]==parts[2].upper()),None)
    if not row or quote(row)["match"]=="related" or not row["price"] or amount>=row["price"]:
        return await message.answer("Check batch code and discount. The price must stay positive.")
    async with async_session.begin() as session:
        if not await session.get(User,uid):
            return await message.answer("Unknown user")
        offer = await session.get(Offer,(uid,row["id"]),with_for_update=True)
        if offer and offer.used:
            return await message.answer("Offer already used.")
        if not offer:
            offer=Offer(user_id=uid,course_id=row["id"])
            session.add(offer)
        offer.amount_off=amount
        offer.expires_at=datetime.utcnow()+timedelta(hours=24 if amount else 0)
    await message.answer(f"{row['code']} · {uid} · ₹{amount} off for 24h" if amount else "Offer cancelled.")


async def show(send,bot,arg,uid):
    if re.fullmatch(r"deal_(?:all|b[0-9]+|s_[a-z0-9_]{1,45})",arg):
        return await send("🏷 Current offers · Check available batches, final prices and expiry times.",
                          reply_markup=kb([app_btn("Open offer catalog",view="?deal="+arg[5:])]))
    if arg=="invite":
        return await invite(bot,send)
    if arg in ("mycourses","mybatches"):
        return await owned(uid,send)
    match=re.fullmatch(r"(?:buy|batch)_([0-9]{1,9})",arg)
    if match:
        cid=int(match[1])
        item=next((x for x in visible(await catalog()) if x["id"]==cid),None)
        if not item:
            return await send("This batch is no longer listed. Existing access is under My Batches.",reply_markup=keys())
        item=(await priced([item],uid))[0]
        price=f"₹{item['price']:g}" if item["price"] is not None else "Unpriced"
        if item["match"] == "related":
            price = "Reference only · other intake or partial coverage"
        buttons = [[app_btn("View batch details",view=f"?batch={cid}")]]
        if arg.startswith("buy_") and item["match"]!="related" and item["price"] and item.get("remaining")!=0:
            buttons.append([btn(f"Request to buy · ₹{item['price']:g}", f"enq:{cid}:{round(item['price']*100)}")])
        medium = {"Both":"Hindi + English","Unknown":"Unconfirmed"}.get(item["medium"],item["medium"])
        lines = [f"<b>{esc(item['source_name'])}</b>",f"{esc(item['code'])} · {esc(medium)}", price]
        if item["match"] != "related" and item["price"] is not None and item["price"] < item["list_price"]:
            lines[-1] = f"<s>₹{item['list_price']:g}</s>  <b>{price}</b> · Offer"
            if item.get("expires"):
                from datetime import timezone
                end = datetime.fromtimestamp(item["expires"], timezone(timedelta(hours=5, minutes=30)))
                lines.append("Offer ends " + end.strftime("%d %b %Y, %H:%M IST"))
        lines.append(esc((item["description"] or item["notes"] or "")[:1900]))
        if item.get("documents"):
            lines.append("Documents · " + esc(", ".join(d["label"] for d in item["documents"][:3])[:300]))
        if item.get("remaining") is not None:
            lines.append(f"Available seats · {item['remaining']}")
        if len(buttons)>1:
            lines.append("Request to buy sends this batch and its current price to the admin. No payment is collected.")
        await send("\n".join(lines), reply_markup=kb(*buttons,[app_btn()]))
        return
    await send(GUIDE,reply_markup=keys())


@router.callback_query(F.data.regexp(r"^enq:[0-9]{1,9}:[0-9]{1,12}$"))
async def request_batch(call):
    from desk import enquire
    if call.from_user.id == ADMIN_ID:
        return await call.message.answer("Student purchase requests appear in your private inbox.")
    _, cid, cents = call.data.split(":")
    result = await enquire(call.from_user.id, int(cid), int(cents)/100)
    await call.message.answer(result, reply_markup=kb([app_btn("View current price",view=f"?batch={cid}")]))


@router.message(Command("batchlist","batches","courses","search","catalog","invite","share","mycourses","mybatches","saved"))
@router.message(F.text.regexp(r"(?i)^/start(?:@\w+)?\s+(?:courses|batchlist|invite|mycourses|deal_(?:all|b[0-9]+|s_[a-z0-9_]{1,45})|(?:batch|buy)_[0-9]{1,9})$"))
async def entry(message):
    parts=message.text.split()
    arg=parts[0].split("@")[0][1:].lower()
    if arg=="saved":
        return await message.answer("Your shortlist on this device",reply_markup=kb([app_btn("★ Saved batches",view="?saved=1")]))
    await show(message.answer,message.bot,parts[-1] if arg=="start" else "invite" if arg=="share" else arg,message.from_user.id)


@router.callback_query(F.data.regexp(r"^(?:(?:sec|topsec):[a-z0-9_]{1,55}|upscopt:open)$"))
async def legacy_section(call):
    key="upsc_optional" if call.data=="upscopt:open" else call.data.split(":")[-1]
    await call.message.edit_text(GUIDE,reply_markup=kb([app_btn("Open this category",key)],[app_btn("All batches")]))


@router.callback_query(F.data.startswith("library:") | F.data.in_({"courses:open","allcourses:open","mycourses:open","invite:open"}))
async def navigate(call):
    if call.data in ("library:mine","mycourses:open"):
        return await owned(call.from_user.id,call.message.answer)
    if call.data in ("library:share","invite:open"):
        return await invite(call.bot,call.message.answer)
    await show(call.message.edit_text,call.bot,call.data.split(":")[-1],call.from_user.id)
