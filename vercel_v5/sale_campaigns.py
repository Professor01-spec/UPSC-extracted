"""Public catalog offers. Prices and delivery records are committed together."""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
import batches
import dispatches
from database import AppMeta, ScheduledTask, async_session
from tgutil import esc

USAGE = ("Set and announce an offer to users, groups and channels.\n"
         "/offer ALL 20 24\n/offer upsc_prelims 15 12\n/offer CSE-231 10 6\n"
         "Format · target, percent, hours. Use 0% to cancel that target. /offersections lists section keys.")


def targets(rows):
    result = {"all": ("All eligible batches", "sale:all", "all")}
    for row in rows:
        if not row["price"] or batches.quote(row)["match"] == "related":
            continue
        result[row["code"].lower()] = (row["source_name"], f"sale:{row['id']}", f"b{row['id']}")
        for path in row["paths"]:
            for key, name in path:
                result[key] = (name, "sale:section:"+key, "s_"+key)
    return result


async def launch(message, args):
    rows = batches.visible(await batches.catalog())
    options = targets(rows)
    if len(args)!=3 or args[0].lower() not in options or not all(re.fullmatch(r"[0-9]{1,3}", x) for x in args[1:]):
        return await message.answer(USAGE)
    percent, hours = map(int,args[1:])
    if percent>99 or not 1<=hours<=720:
        return await message.answer(USAGE)
    label, key, target = options[args[0].lower()]
    eligible = [r for r in rows if r["price"] and batches.quote(r)["match"]!="related" and (
        target=="all" or target==f"b{r['id']}" or any(target=="s_"+k for path in r["paths"] for k,_ in path))]
    if not eligible:
        return await message.answer("No eligible batches in this selection.")
    end = int(time.time())+hours*3600
    mid = message.message_id
    me = await message.bot.get_me() if percent else None
    app_name = os.getenv("MINI_APP_SHORT_NAME","").strip()
    if app_name and not re.fullmatch(r"[a-zA-Z0-9_]{1,64}",app_name):
        app_name = ""
    stamp = datetime.fromtimestamp(end, timezone(timedelta(hours=5,minutes=30))).strftime("%d %b %Y · %H:%M IST")
    body = (f"🏷 <b>{percent}% off · {esc(label)}</b>\n{len(eligible)} eligible batches\n"
            f'Ends <tg-time unix="{end}" format="r">{stamp}</tg-time>\n{stamp}\n'
            "Open the catalog for your current price. The best applicable discount is used.")
    raw=json.dumps([percent,end,mid])
    async with async_session.begin() as s:
        receipt=await s.scalar(insert(AppMeta).values(key=f"offer-command:{mid}",value=key)
            .on_conflict_do_nothing().returning(AppMeta.key))
        if not receipt:
            return await message.answer("This offer command was already processed.")
        # Serialize changes to the same target across webhook workers.
        await s.execute(insert(AppMeta).values(key=key,value="[0,0]").on_conflict_do_nothing())
        entry=await s.get(AppMeta,key,with_for_update=True)
        prior=json.loads(entry.value)
        if len(prior)>2:
            await s.execute(update(ScheduledTask).where(ScheduledTask.task_type=="offer_end",
                ScheduledTask.dedupe_key.like(f"offer-end:{prior[2]}:%")).values(run_at=datetime.utcnow()))
        entry.value=raw
        n=0
        if percent:
            bot_url=f"https://t.me/{me.username}"
            payload={"key":key,"version":raw,"end":end,"target":target,"label":label,
                     "app_url":f"{bot_url}/{app_name}?startapp=deal_{target}" if app_name else
                               f"{bot_url}?startapp=deal_{target}" if getattr(me,"has_main_web_app",False) else None,
                     "chat_url":f"{bot_url}?start=deal_{target}"}
            n=await dispatches.queue(s,mid,"all",[mid],pages=[body],campaign=payload)
    await message.answer(f"{label} · {percent}% for {hours}h · {len(eligible)} batches\n{n or 0} notifications queued · /delivery"
                         if percent else f"Offer cancelled · {label}")
