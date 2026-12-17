"""Private admin audit and explicit mapping of batches to Telegram groups."""
import csv
import io
import re
from collections import Counter
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select, update

from config import ADMIN_ID
from database import async_session, Course, UserCourse
from tgutil import esc, btn, kb
import unicodedata
import time
import batches

router=Router(name="catalog_links")
router.message.filter(F.chat.type=="private",F.from_user.id==ADMIN_ID)
CHAT=re.compile(r"(?:-100[0-9]{5,15}|@[A-Za-z][A-Za-z0-9_]{3,31})")
INVITE=re.compile(r"https://t\.me/(?:\+[\w-]+|joinchat/[\w-]+|[A-Za-z][A-Za-z0-9_]{3,31})/?",re.ASCII)

def status(value):
    value=(value or "").strip()
    if not value:
        return "missing"
    if CHAT.fullmatch(value):
        return "managed"
    if INVITE.fullmatch(value):
        return "static"
    return "review"


async def inspect_catalog():
    items=await batches.catalog()
    async with async_session() as s:
        links=dict((await s.execute(select(Course.id,Course.group_link).where(Course.is_active.is_(True)))).all())
        assigned=set(await s.scalars(select(UserCourse.course_id).distinct()))
    rows=[(item,status(links.get(item["id"])),item["id"] in assigned) for item in items]
    counts=Counter(state for _,state,_ in rows)
    counts["assigned_missing"]=sum(owned and state in ("missing","review") for _,state,owned in rows)
    counts["foundation"]=sum(c["target"]=="2027–28" for c,_,_ in rows)
    counts["standard"]=len(rows)-counts["foundation"]
    counts["unique_codes"]=len(set(c["code"] for c,_,_ in rows))
    return rows,counts


@router.message(Command("links"))
async def report(message):
    rows,c=await inspect_catalog()
    out=io.StringIO()
    writer=csv.writer(out)
    writer.writerow(["Batch code","Preparation target","Title","Original listing","Access reference","Has enrollments"])
    def safe(x):
        return "'"+x if x.lstrip().startswith(("=","+","-","@")) else x
    for item,state,owned in rows:
        writer.writerow([item["code"],item["target"],safe(item["title"]),safe(item["source_name"]),state,"yes" if owned else "no"])
    await message.answer_document(BufferedInputFile(out.getvalue().encode("utf-8-sig"),filename="batch_access.csv"),
        caption=f"<b>Batch access · {len(rows)}</b>\nManaged {c['managed']} · Static {c['static']} · Missing {c['missing']} · Review {c['review']}\n"
                f"Enrolled batches needing a link · {c['assigned_missing']}\n"
                "Static links may have expired. Use /setlink CSE-001 @groupname or a numeric group ID. Check the batch code first.")


@router.message(Command("setlink"))
async def setlink(message,command):
    parts=(command.args or "").split()
    if len(parts)!=2 or not CHAT.fullmatch(parts[1]):
        return await message.answer("Use /setlink CSE-001 @groupname or a -100 group ID. See /links for batch codes.")
    code,ref=parts
    matches=[c for c in await batches.catalog() if c["code"]==code.upper()]
    if len(matches)!=1:
        return await message.answer("Unknown or ambiguous batch code. Check /links.")
    return await assign(message,matches[0],ref)


async def assign(message,item,ref):
    try:
        chat=await message.bot.get_chat(int(ref) if ref.startswith("-") else ref,request_timeout=4)
        if chat.type not in ("supergroup","channel"):
            return await message.answer("Select a Telegram supergroup or channel.")
        from config import BACKUP_CHAT_ID
        if chat.id==BACKUP_CHAT_ID or (chat.username and ("@"+chat.username).lower()==str(BACKUP_CHAT_ID).lower()):
            return await message.answer("Keep the backup channel separate from batch access.")
        member=await message.bot.get_chat_member(chat.id,message.bot.id,request_timeout=4)
        if member.status!="administrator" or not member.can_invite_users:
            return await message.answer("The bot needs admin access with permission to invite users.")
    except TelegramAPIError:
        return await message.answer("Could not verify this group. Nothing was changed.")
    async with async_session.begin() as s:
        changed=await s.scalar(update(Course).where(Course.id==item["id"],Course.is_active.is_(True))
            .values(group_link=str(chat.id)).returning(Course.id))
    if changed:
        await message.answer(f"✓ {esc(item['code'])} · {esc(item['name'])}\nGroup · {esc(chat.title or 'Verified group')}")
    else:
        await message.answer("Batch no longer active. Refresh /links.")

def norm(text):
    return " ".join(re.findall(r"[a-z0-9]+",unicodedata.normalize("NFKC",text).casefold()))

def identify(title,items):
    title=unicodedata.normalize("NFKC",title)
    codes=set(re.findall(r"\bCSE[- _]?(\d{3})\b",title,re.I))
    if codes:
        return [c["code"] for c in items if c["code"] in {"CSE-"+n for n in codes}]
    return [c["code"] for c in items if len(norm(c["source_name"]))>=15 and
            norm(c["source_name"])==norm(title)]

async def scan(bot):
    import asyncio
    from config import BACKUP_CHAT_ID
    from database import ConnectedChat
    async with async_session() as s:
        ids=list(await s.scalars(select(ConnectedChat.id).where(ConnectedChat.is_active.is_(True),
                 ConnectedChat.type.in_(("channel","group","supergroup"))).order_by(ConnectedChat.id)))
    items=await batches.catalog()
    sem=asyncio.Semaphore(5)
    async def inspect_chat(cid):
        async with sem:
            try:
                chat,me=await asyncio.gather(bot.get_chat(cid,request_timeout=4),
                    bot.get_chat_member(cid,bot.id,request_timeout=4))
                title=chat.title or ""
                user=chat.username or ""
                backup=cid==BACKUP_CHAT_ID or (user and ("@"+user).lower()==str(BACKUP_CHAT_ID).lower())
                keywords=("upsc","prelims","mains","foundation","optional","current affairs","test series",
                    "net","jrf","csat","bpsc","uppsc","psc","cse","study","group","discussion","batch",
                    "backup","notes","free","community","course","2025","2026","2027","2028","vision",
                    "forum","onlyias","pw","next ias","vajiram","shivin","sarrthi","economy","geography",
                    "history","polity","philosophy","hindi","english","gs","ca","pyq","pdf","support")
                cleaned=norm(title)
                terms=set(cleaned.split())
                known={word for c in items for word in norm(c["source_name"]).split() if len(word)>=4}
                tokens=[k for k in keywords if " "+k+" " in " "+cleaned+" "]
                tokens+=sorted((terms & known)-set(tokens))
                if me.status not in ("administrator","member","creator"):
                    return dict(kind="unverified",cid=cid)
                return dict(kind=chat.type.value if hasattr(chat.type,"value") else chat.type,
                   invite=bool(getattr(me,"can_invite_users",False)),backup=bool(backup),
                   public=bool(user),match=identify(title,items),tags=tokens,
                   title=title,username=user,cid=cid)
            except TelegramAPIError:
                return dict(kind="unverified",cid=cid)
    result=await asyncio.gather(*(inspect_chat(cid) for cid in ids))
    global _public
    _public=(time.monotonic(),[c for c in result if c.get("public") and
        re.fullmatch(r"[a-zA-Z0-9_]{4,32}",c["username"])])
    return result

@router.message(Command("connections"))
async def connections(message):
    chats=await scan(message.bot)
    lines=["<b>Telegram connections</b>"]
    items=await batches.catalog()
    for c in chats:
        role="Backup" if c.get("backup") else "Invite access" if c.get("invite") else "Check access"
        lines.append(f"{esc(c.get('title','Unavailable'))} · {c['kind']} · {role}\n"
            f"<code>{c['cid']}</code> · {', '.join(suggestions(c,items)) or 'No suggestion'}")
    lines.append("Use /matches to review suggestions and /links for codes. Map only a dedicated batch group with /setlink.")
    for i in range(0,len(lines),8):
        await message.answer("\n\n".join(lines[i:i+8]))

_public=None
directory=Router(name="public_directory")

@directory.message(Command("community"),F.chat.type=="private")
@directory.callback_query(F.data=="directory:public",F.message.chat.type=="private")
async def community(event):
    from aiogram.types import CallbackQuery
    if not _public or time.monotonic()-_public[0]>300:
        await scan(event.bot)
    rows=[]
    for c in sorted(_public[1],key=lambda x:not x["backup"]):
        label="Backup" if c["backup"] else "Channel" if c["kind"]=="channel" else "Group"
        rows.append([btn(f"{label} · {c['title'][:44]}",url="https://t.me/"+c["username"])])
    rows.append([batches.app_btn(),btn("Invite friends","library:share")])
    message=event.message if isinstance(event,CallbackQuery) else event
    await message.answer("<b>Public communities</b>\nOpen a connected group or channel. For private study material, use /mycourses.",
                         reply_markup=kb(*rows))

@router.message(Command("map"))
async def choose_batch(message,command):
    code=(command.args or "").strip().upper()
    if code:
        return await choose_chat(message,code)
    entries,_=await inspect_catalog()
    waiting=[c for c,state,owned in entries if owned and state in ("review","missing")]
    rows=[[btn(f"{c['code']} · {c['source_name'][:42]}",f"map:pick:{c['code']}")] for c in waiting[:20]]
    await message.answer(f"<b>Enrolled batches awaiting access · {len(waiting)}</b>\n"
        "Choose a batch below or type /map CSE-001 with the code from /links.",
        reply_markup=kb(*rows) if rows else None)

async def choose_chat(message,code):
    match=[x for x in await batches.catalog() if x["code"]==code]
    if len(match)!=1:
        return await message.answer("Check the batch code in /links.")
    item=match[0]
    chats=[c for c in await scan(message.bot) if c.get("invite") and not c.get("backup")
           and not c.get("public") and c["kind"] in ("supergroup","channel")]
    items=await batches.catalog()
    chats.sort(key=lambda c:code not in suggestions(c,items))
    if not chats:
        return await message.answer("No eligible private group or channel. Check /connections.")
    for i in range(0,len(chats),25):
        await message.answer(f"<b>{esc(code)}</b> · {esc(item['source_name'])}\nChoose the dedicated private destination. Review before confirming.",
            reply_markup=kb(*[[btn(("Channel" if c["kind"]=="channel" else "Group")+" · "+c["title"][:44],
                                  f"map:review:{code}:{c['cid']}")] for c in chats[i:i+25]]))

@router.callback_query(F.data.startswith("map:"),F.from_user.id==ADMIN_ID,F.message.chat.id==ADMIN_ID)
async def mapping(call):
    _,action,code,*ref=call.data.split(":")
    if action=="pick":
        return await choose_chat(call.message,code)
    if action=="cancel":
        return await call.message.edit_text("No change made.")
    items=[x for x in await batches.catalog() if x["code"]==code]
    if len(items)!=1 or len(ref)!=1 or not CHAT.fullmatch(ref[0]):
        return await call.message.answer("Refresh /map.")
    item=items[0]
    if action=="review":
        chat=await call.bot.get_chat(int(ref[0]))
        return await call.message.edit_text(f"<b>{esc(code)}</b> · {esc(item['source_name'])}\n"
            f"Destination · {esc(chat.title or '')}\nThis will replace any existing link for this batch. Enrolled users can request access.",
            reply_markup=kb([btn("Confirm access",f"map:apply:{code}:{ref[0]}",style="success"),btn("Cancel","map:cancel:x",style="danger")]))
    if action=="apply":
        await assign(call.message,item,ref[0])
        await call.message.edit_reply_markup(reply_markup=None)

def suggestions(chat,items):
    if chat.get("public") or chat.get("backup") or not chat.get("invite"):
        return []
    if chat["match"]:
        return chat["match"]
    # Never grant access from partial matches. These labels only rank admin choices.
    unique_terms={"navigator","prrc","karandeep","dipin","mrunal","awfg","ungist","gsap","satvik","shivin","nishant","magna","qep"}
    words=set(norm(chat["title"]).split()) & unique_terms
    return [c["code"] for c in items if words & set(norm(c["source_name"]).split())]


@router.message(Command("matches"))
async def matches(message):
    items=await batches.catalog()
    chats=await scan(message.bot)
    rows=[]
    for chat in chats:
        for code in suggestions(chat,items):
            rows.append([btn(f"{code} · {chat['title'][:42]}",f"map:review:{code}:{chat['cid']}")])
    if not rows:
        return await message.answer("No suggested matches. Use /map to select a destination manually.")
    for i in range(0,len(rows),15):
        await message.answer("<b>Review private destinations</b>\nSuggestions use title keywords. Check the batch, current year and included material before confirming.",
            reply_markup=kb(*rows[i:i+15]))
