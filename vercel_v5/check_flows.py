"""Run separately with aiosqlite installed. No Telegram or production DB traffic."""
import os
os.environ.update(ADMIN_ID="101", BOT_TOKEN="11111:test", DATABASE_URL="", WEBAPP_BASE_URL="https://example.org", BACKUP_CHAT_ID="-100444")
import sys, asyncio, json, time, hmac, hashlib
from urllib.parse import urlencode
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace as NS
from aiogram.types import Message, Update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
import app, database, security, shortcuts, inbox, ai

async def run():
    db=create_async_engine("sqlite+aiosqlite://")
    async with db.begin() as conn:
        await conn.run_sync(database.Base.metadata.create_all)
    sessions=async_sessionmaker(db,expire_on_commit=False)
    for mod in list(sys.modules.values()):
        if getattr(mod,"__file__",None) and os.path.dirname(os.path.abspath(mod.__file__))==os.path.dirname(os.path.abspath(__file__)) and hasattr(mod,"async_session"):
            mod.async_session=sessions
    database.step_hook=None
    ai.admin_offline=AsyncMock(return_value=False)
    log=[]
    status="member"
    async def fake(bot,method,**kw):
        name=type(method).__name__
        log.append(method)
        if name=="GetChatMember":
            return NS(status=status)
        if name=="GetMe":
            return NS(id=bot.id,username="test_bot")
        return NS(message_id=500+len(log))
    def msg(uid,mid,txt):
        return {"message_id":mid,"from":{"id":uid,"is_bot":False,"first_name":"Student"},"date":int(time.time()),
                "chat":{"id":uid,"type":"private"},"text":txt}
    async def send(uid,mid,txt,**kw):
        m=msg(uid,mid,txt)
        m.update(kw)
        since=len(log)
        await app.dp.feed_update(app.bot,Update.model_validate({"update_id":mid,"message":m},context={"bot":app.bot}))
        return log[since:]
    def sent(calls,uid):
        return [m for m in calls if getattr(m,"chat_id",None)==uid and type(m).__name__=="SendMessage"]
    def auth(uid):
        d={"auth_date":str(int(time.time())),"user":json.dumps({"id":uid,"first_name":"Test"})}
        secret=hmac.digest(b"WebAppData",app.BOT_TOKEN.encode(),"sha256")
        d["hash"]=hmac.digest(secret,"\n".join(f"{k}={v}" for k,v in sorted(d.items())).encode(),"sha256").hex()
        return urlencode(d)
    assert not set(c.command for c in app.USER_COMMANDS)&set(c.command for c in app.ADMIN_COMMANDS)
    with patch.object(app.bot.session,"make_request",fake):
        assert "Admin desk" in sent(await send(101,1,"/start"),101)[0].text
        assert "Professor · Support" in str(sent(await send(202,2,"/start"),202)[0].text)
        assert not any(type(m).__name__=="SendDocument" for m in await send(202,3,"/exportall"))
        assert any(type(m).__name__=="SendDocument" for m in await send(101,4,"/exportall"))
        normal=await send(202,5,"Hello <test> & question")
        assert "202" not in sent(normal,101)[0].text and len(sent(normal,101))==1 and "Hello <test>" in sent(normal,101)[0].text
        duplicate=await send(202,5,"Hello <test> & question")
        assert not sent(duplicate,101)
        async with sessions() as s:
            t=await s.get(database.InboxItem,1)
            assert t.delivered and not t.closed
        parent=msg(101,t.header_id,"Reply here")
        parent["from"].update(id=app.bot.id,is_bot=True)
        reply=await send(101,6,"Response",reply_to_message=parent)
        assert any(type(m).__name__=="CopyMessage" and m.chat_id==202 for m in reply)
        assert "clear" in sent(await send(101,7,"/inbox"),101)[0].text
        media=await send(202,8,None,photo=[{"file_id":"xyz","file_unique_id":"file1","width":20,"height":30}],caption="question")
        assert any(type(m).__name__=="CopyMessage" and m.chat_id==101 for m in media)
        assert "Professor · Support" in sent(await send(202,9,"/help"),202)[0].text
        assert await app.authorize_catalog(auth(202))==202
        async def callback(value, index):
            parent=msg(202,401,"Menu")
            parent["from"].update(id=app.bot.id,is_bot=True)
            cb={"id":str(index),"from":msg(202,index,"")["from"],"chat_instance":"fake","data":value,"message":parent}
            since=len(log)
            await app.dp.feed_update(app.bot, Update.model_validate({"update_id":index,"callback_query":cb},context={"bot":app.bot}))
            return [type(m).__name__ for m in log[since:]]
        before=len(log)
        calls=await callback("support:help",21)
        assert calls.index("AnswerCallbackQuery") < calls.index("EditMessageText")
        assert not sent(log[before:],101)
        with patch.object(app.bot,"get_chat_member",AsyncMock(side_effect=[TimeoutError(),NS(status="member")])):
            assert await security.live_member(app.bot,202)
        status="left"
        assert "EditMessageText" not in await callback("support:help",22)
        assert "EditMessageText" not in await callback("checkjoin",23)
        assert "Backup channel" in sent(await send(202,10,"/courses"),202)[0].text
        for token,expected in [(auth(202),403),("bad",401)]:
            try:
                await app.authorize_catalog(token)
                raise AssertionError("gate missing")
            except app.HTTPException as err:
                assert err.status_code==expected
        assert await app.authorize_catalog(auth(101))==101
        status="member"
        assert "EditMessageText" in await callback("checkjoin",24)
        assert not sent(await send(202,25,"/help"),101)
        assert "student" in sent(await send(303,26,"Hi", **{"from":dict(id=303,is_bot=False,first_name="Test",username="student")}),101)[0].text
        import community, scheduler
        with patch.object(community,"GROUP_MODERATION",False):
            for index, content in enumerate([dict(text="hello"),dict(text=None,photo=[dict(file_id="a",file_unique_id="b",width=9,height=9)])]):
                out=await send(202,31+index,content.pop("text"),chat=dict(id=-123,type="supergroup",title="Group"),**content)
                assert sent(out,-123) and not sent(out,101)
        assert "Group · member" in sent(await send(101,34,"/groups"),101)[0].text
        async with sessions.begin() as s:
            for uid in (202,303):
                (await s.get(database.User,uid)).daily_optout=True
            s.add_all([database.User(id=1000+i,legacy_pending=True) for i in range(129)])
            s.add_all([database.User(id=404,is_banned=True),database.User(id=505,bot_blocked=True)])
        assert "129 users" in sent(await send(101,41,"/broadcast"),101)[0].text
        assert "1 message" in sent(await send(101,42,None,photo=[dict(file_id="a",file_unique_id="b",width=9,height=9)]),101)[0].text
        assert "129 deliveries" in sent(await send(101,43,"/send"),101)[0].text
        await send(101,43,"/send")
        await scheduler.process_scheduled_tasks(app.bot,limit=200,budget=25)
        copies=[m.chat_id for m in log if type(m).__name__=="CopyMessage" and m.chat_id>=1000]
        assert sorted(copies)==list(range(1000,1129)),len(copies)
        assert "Sent 129 · Failed 0 · Skipped 0 · Pending 0" in sent(await send(101,44,"/delivery"),101)[0].text
        print("129 unique imported recipients, opt-outs, exclusions, delivery metrics and group replies passed")
        from fastapi import BackgroundTasks
        signed=NS(headers={"x-telegram-bot-api-secret-token":"test"},json=AsyncMock(return_value={
            "update_id":52, "callback_query":{"id":"52","chat_instance":"fake","data":"support:help",
                "from":msg(202,52,"")["from"],"message":msg(202,51,"Menu")}}))
        async def cold():
            await asyncio.sleep(.03)
            assert type(log[-1]).__name__=="AnswerCallbackQuery"
            return True
        with patch.multiple(app,_is_configured=lambda:True,_started=False,_preserve=False,WEBHOOK_SECRET="test",start_services=cold):
            start=len(log)
            assert await app.telegram_webhook(signed,BackgroundTasks())=={"ok":True}
            assert sum(type(m).__name__=="AnswerCallbackQuery" for m in log[start:])==1
            assert any(type(m).__name__=="EditMessageText" for m in log[start:])
            signed.headers={}
            try:
                await app.telegram_webhook(signed,BackgroundTasks())
                raise AssertionError("accepted forged request")
            except app.HTTPException as exc:
                assert exc.status_code==403
        print("Cold click acknowledged once before startup completed, invalid secret rejected")
        import batches
        await database.seed_sections()
        await database.seed_courses()
        await database.migrate_v3()
        rows=await batches.catalog()
        assert len(rows)==len(set(c["id"] for c in rows))==233
        assert all(c["paths"][0][0][1]!="Other batches" for c in rows)
        assert all("group_link" not in c for c in rows)
        for key in ("test_series","upsc_optional","state_psc","net_jrf","upsc","prelims_mains","subject_specific"):
            assert any(p[0][0]==key for c in rows for p in c["paths"]),key
        # Test target-year and group access mappings.
        import catalog_links
        assert sum(x["target"]=="2027–28" for x in rows)==15
        assert all("2027" in x["name"] and "2026" not in x["name"] for x in rows)
        assert all(x["target"]=="2027" for x in rows if any(p[-1][0]=="upsc_ca" for p in x["paths"]))
        assert len(set(x["code"] for x in rows))==233
        assert catalog_links.identify("UPSC 2027",rows)==[]
        assert catalog_links.identify("CSE-001",rows)==["CSE-001"]
        candidate=dict(invite=True,match=[],title="Navigator 2026",public=False)
        assert catalog_links.suggestions(candidate,rows)==["CSE-187"]
        assert catalog_links.suggestions(dict(candidate,public=True),rows)==[]
        assert catalog_links.suggestions(dict(candidate,title="Dipin"),rows)==["CSE-121","CSE-122"]
        assert any(type(m).__name__=="SendDocument" for m in await send(101,104,"/links"))
        assert not any(type(m).__name__=="SendDocument" for m in await send(2020,105,"/links"))
        with patch.object(app.bot,"get_chat",AsyncMock(return_value=NS(id=-10012345678,type="supergroup",title="CSE-001",username=None))),patch.object(app.bot,"get_chat_member",AsyncMock(return_value=NS(status="administrator",can_invite_users=True))):
            assert "CSE-001" in sent(await send(101,106,"/setlink CSE-001 -10012345678"),101)[0].text
        assert "CreateChatInviteLink" not in await callback("mc:link:1",107)
        async with sessions.begin() as s:
            s.add(database.UserCourse(user_id=202,course_id=1))
        with patch.object(app.bot,"create_chat_invite_link",AsyncMock(return_value=NS(invite_link="https://t.me/+TestOnly"))) as issue:
            assert "SendMessage" in await callback("mc:link:1",108)
            issue.assert_awaited_once()
        print("Target, source year, authorization, link audit, group mapping and access controls passed")
        assert "Enrolled batches" in sent(await send(101,109,"/map"),101)[0].text
        from pay import on_join_request
        req=NS(bot=app.bot,chat=NS(id=-10012345678,username=None),from_user=NS(id=202),
               invite_link=NS(creator=NS(id=app.bot.id),name="Access_U202_C1"),approve=AsyncMock(),decline=AsyncMock())
        await on_join_request(req)
        req.approve.assert_awaited_once()
        req.from_user.id=303
        await on_join_request(req)
        req.decline.assert_awaited_once()
        req.invite_link=None
        await on_join_request(req)
        req.decline.assert_awaited_once()
        with patch.object(app.bot,"get_chat",AsyncMock(return_value=NS(id=-123,type="supergroup",title="Study",username="StudyExample"))),patch.object(app.bot,"get_chat_member",AsyncMock(return_value=NS(status="administrator",can_invite_users=True))):
            assert await catalog_links.scan(app.bot)
            pub=sent(await send(900,111,"/community"),900)[0]
            assert pub.reply_markup.inline_keyboard[0][0].url=="https://t.me/StudyExample"
        print("Access isolation, public links and unrelated join requests passed")
        with open("../fixture.json","w") as fp:
            json.dump(rows,fp)
        for command in ("/batchlist","/courses","/start batchlist","/catalog","/saved","/start buy_1"):
            panel=sent(await send(333+len(command),80,command),333+len(command))[0]
            assert panel.reply_markup.inline_keyboard[0][0].web_app.url.startswith("https://example.org/webapp/section/")
        assert "No batches" in sent(await send(610,85,"/mycourses"),610)[0].text
        assert "share/url" in sent(await send(611,86,"/invite"),611)[0].reply_markup.inline_keyboard[0][0].url
        status="left"
        locked=sent(await send(612,87,"/start batch_1"),612)[0]
        assert locked.reply_markup.inline_keyboard[-1][0].callback_data=="library:batch_1"
        status="member"
        assert "EditMessageText" in await callback("library:batch_1",88)
        with patch.object(app,"start_services",AsyncMock(return_value=True)):
            result=await app.api_courses("net_jrf",NS(headers={"x-telegram-init-data":auth(202)}))
            assert len(json.loads(result.body))==len([r for r in batches.visible(rows) if any(k=="net_jrf" for path in r["paths"] for k,_ in path)])
            assert (await app.webapp_section("all")).status_code==200
        public=batches.visible(rows)
        from verified_catalog import REVIEWED, HIDDEN
        assert len(public)==len(REVIEWED)>=180
        assert set(REVIEWED).isdisjoint(HIDDEN)
        assert set(REVIEWED).union(HIDDEN)=={r["code"] for r in rows}
        for row in public:
            item=batches.quote(row)
            assert item["medium"] in {"Hindi","English","Hinglish","Both","Unknown"}
            assert item["description"] and not any("url" in d or "sha" in d for d in item["documents"])
            assert item["brochure"]==any(d["kind"] in ("brochure","combined") for d in item["documents"])
        item=next(x for x in public if x["code"]=="CSE-001")
        for amount,fee in [(299,None),(300,30),(499,30),(500,50),(1000,50),(1001,None)]:
            assert batches.quote(dict(item,price=amount))["upi_fee"]==fee
        await send(101,501,"/batchoffer 202 CSE-001 50")
        assert (await batches.priced([item],202))[0]["price"]==item["price"]-50
        assert (await batches.priced([item],303))[0]["price"]==item["price"]
        await send(101,502,"/batchoffer 202 CSE-001 0")
        assert (await batches.priced([item],202))[0]["price"]==item["price"]
        print("Catalog, discount isolation, cancellation, fee boundaries and legacy access passed")
        from datetime import datetime,timezone
        from sqlalchemy import select,delete
        import morning,feed
        from tgutil import IST
        from aiogram.types import InlineKeyboardButton
        assert "style" in InlineKeyboardButton.model_fields
        assert not sent(normal,202)
        since=len(log)
        await callback("support:today",91)
        await callback("support:updates",92)
        await callback("support:off",93)
        await feed.log_tap(None)
        assert not sent(log[since:],101)
        assert "Daily automation" in sent(await send(101,94,"/automation"),101)[0].text
        async with sessions.begin() as s:
            await s.execute(delete(database.ScheduledTask))
            s.add_all([database.ConnectedChat(id=-400-i,type="supergroup",is_active=True) for i in range(6)])
            s.add(database.ConnectedChat(id=-800,type="group",is_active=False))
            s.add(database.ConnectedChat(id=-801,type="channel",is_active=True))
        local=datetime(2026,12,18,7,1,tzinfo=IST)
        class Clock(datetime):
            @classmethod
            def utcnow(cls):
                return local.astimezone(timezone.utc).replace(tzinfo=None)
        with patch.object(morning,"ist_now",lambda:local),patch.object(scheduler,"datetime",Clock):
            await send(101,95,"/dailyoff")
            assert await morning.enqueue(app.bot)==0
            await send(101,96,"/dailyon")
            n=await morning.enqueue(app.bot)
            assert n>129 and await morning.enqueue(app.bot)==0
            async with sessions.begin() as s:
                (await s.get(database.User,1000)).daily_optout=True
            since=len(log)
            await scheduler.process_scheduled_tasks(app.bot,limit=500,budget=25)
            outgoing=[m for m in log[since:] if type(m).__name__=="SendMessage"]
            recipients={m.chat_id for m in outgoing}
            assert len(outgoing)==len(recipients)==n-1,(n,len(outgoing))
            assert len([x for x in recipients if x<0])==7
            assert not recipients.intersection({101,202,303,404,505,1000,-800,-801})
            assert all(b.style for m in outgoing for row in m.reply_markup.inline_keyboard for b in row)
            async with sessions() as s:
                job=await s.get(database.Dispatch,morning.daily_id(local))
                assert job.sent==n-1 and job.skipped==1
                timers=list(await s.scalars(select(database.ScheduledTask)))
                assert len(timers)==n-1 and all(t.run_at==datetime(2026,12,18,16,30) for t in timers)
            assert await morning.enqueue(app.bot)==0
            local=local.replace(hour=21,minute=59)
            assert await scheduler.process_scheduled_tasks(app.bot)==0
            local=local.replace(hour=22,minute=0)
            assert await scheduler.process_scheduled_tasks(app.bot,limit=500)==n-1
            assert len([m for m in log[since:] if type(m).__name__=="DeleteMessage"])==n-1
            assert await morning.enqueue(app.bot)==0
            async with sessions() as s:
                clean=await s.get(database.Dispatch,10*morning.daily_id(local))
                assert clean.total==clean.sent==n-1 and clean.failed==0
            print("Daily simulation passed",n-1,"unique recipients including 7 groups, same-night cleanup, opt-outs, pause and no tap alerts")
        from cryptography.fernet import Fernet
        import csv, io
        key=Fernet.generate_key()
        cipher=Fernet(key)
        u=database.User(id=707,first_name="=HYPERLINK")
        sealed=cipher.encrypt(json.dumps([707, "old", "Test", True, "123456789"]).encode()).decode()
        out=shortcuts.export_csv([(u,sealed)],key.decode())
        record=list(csv.reader(io.StringIO(out.decode("utf-8-sig"))))[1]
        assert record[2].startswith("'") and record[3]=="123456789" and record[-3]=="old"
        print("role menus, /start, export permissions, text, retry dedupe, reply, inbox, photo, support, membership and signed Mini App passed")
    await db.dispose()
if __name__=="__main__":
    asyncio.run(run())
