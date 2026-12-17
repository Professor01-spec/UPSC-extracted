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
from tgutil import esc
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
    item=matches[0]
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
    return " ".join(re.findall(r"[a-z0-9]+",text.casefold()))

def identify(title,items):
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
                tokens=[k for k in keywords if " "+k+" " in " "+norm(title)+" "]
                return dict(kind=chat.type.value if hasattr(chat.type,"value") else chat.type,
                   invite=bool(getattr(me,"can_invite_users",False)),backup=bool(backup),
                   public=bool(user),match=identify(title,items),tags=tokens,
                   title=title,username=user,cid=cid)
            except TelegramAPIError:
                return dict(kind="unverified",cid=cid)
    return await asyncio.gather(*(inspect_chat(cid) for cid in ids))

@router.message(Command("connections"))
async def connections(message):
    chats=await scan(message.bot)
    lines=["<b>Telegram connections</b>"]
    for c in chats:
        role="Backup" if c.get("backup") else "Invite access" if c.get("invite") else "Check access"
        lines.append(f"{esc(c.get('title','Unavailable'))} · {c['kind']} · {role}\n"
            f"<code>{c['cid']}</code> · {', '.join(c.get('match',[])) or 'No exact batch match'}")
    lines.append("Use /links for batch codes. Map only a dedicated batch group with /setlink.")
    for i in range(0,len(lines),8):
        await message.answer("\n\n".join(lines[i:i+8]))
