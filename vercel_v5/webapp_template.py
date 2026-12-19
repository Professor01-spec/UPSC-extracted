SECTION_HTML = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>__SECTION_TITLE__</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
*{box-sizing:border-box}body{margin:0;background:var(--tg-theme-secondary-bg-color,#f3f5f8);color:var(--tg-theme-text-color,#132945);font:15px/1.45 system-ui,sans-serif;--paper:var(--tg-theme-bg-color,white);--ink:var(--tg-theme-text-color,#132945);--accent:#106657;--hint:var(--tg-theme-hint-color,#596678)}
main{max-width:920px;margin:auto;padding:14px 14px calc(30px + env(safe-area-inset-bottom))}
header{isolation:isolate;position:relative;overflow:hidden;background:linear-gradient(110deg,#102541,#174056);border-radius:22px;color:white;padding:24px 20px}
header:before,header:after{content:"";position:absolute;width:240px;height:240px;top:-66px;right:-70px;border:1px solid #8beed973;border-radius:46% 54% 38% 62%;box-shadow:0 0 0 14px #72e1cb22,0 0 0 30px #72e1cb16,0 0 0 50px #72e1cb11;z-index:-1;animation:orbit 26s linear infinite}
header:after{right:3%;top:68%;background:#52d8bf33;animation-direction:reverse;animation-duration:18s}
@keyframes orbit{to{transform:rotate(360deg)}}@keyframes enter{from{opacity:0;transform:translateY(5px)}}
small{font-size:11px;font-weight:750;letter-spacing:2px;color:#98f2d6}h1{margin:8px 0 2px;font-size:clamp(24px,5vw,34px);letter-spacing:-.8px;line-height:1.15}header p{margin:8px 0 0;color:#d5e5ef;font-size:13px;max-width:80%}
input,button,select{font:inherit;color:inherit;border:none;border-radius:13px;background:var(--paper);padding:10px 12px;min-height:42px}
button,select{cursor:pointer;touch-action:manipulation;font-weight:600;font-size:13px;transition:transform .12s}button:active{transform:scale(.96)}
nav{position:sticky;top:0;z-index:2;padding:12px 0 7px;background:var(--tg-theme-secondary-bg-color,#f3f5f8)}
input{width:100%;font-size:16px;border:1px solid #8895ac40;padding:13px}
.row{display:flex;align-items:center;gap:7px;justify-content:space-between}.filters{margin-top:9px;justify-content:flex-start;overflow:auto}.filters button{white-space:nowrap}
.primary,[aria-pressed=true]{background:var(--accent);color:white}
#summary{font-size:13px;color:var(--hint);padding:10px 3px}
#grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:12px}
article{display:flex;flex-direction:column;background:var(--paper);border:1px solid #8795a623;border-radius:18px;padding:17px;box-shadow:0 4px 14px #10254106;animation:enter .22s ease-out;overflow-wrap:anywhere}
article .row:first-child{align-items:flex-start}h2{font-size:16px;line-height:1.36;margin:4px 0 0}article p{font-size:13px;color:var(--hint);margin:4px 0}.star{font-size:22px;padding:0;min-width:40px;background:none;color:var(--ink)}.star[aria-pressed=true]{color:#d28b19}
article footer{margin-top:auto;padding-top:15px}details{font-size:13px;margin-top:6px}summary{font-weight:600;cursor:pointer}
#notice{text-align:center;padding:24px 9px}#more{margin:18px auto}#more:not([hidden]){display:block}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;transition:none!important}}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:7px;margin-top:8px}
.pair select{min-width:0;width:100%;text-overflow:ellipsis}
.code{color:var(--tg-theme-link-color,#106657);font-size:12px;font-weight:700;letter-spacing:.4px}
article p{white-space:pre-line}.tag{font-size:12px;line-height:1.5;opacity:.82;margin-bottom:5px}
article footer button{padding:10px 13px}.filters button{flex:1;padding:9px}
article details summary{padding:11px 0}article details p{color:inherit}
#clear{font-size:12px;background:transparent;color:var(--tg-theme-link-color,#106657)}
@media(max-height:520px){nav{position:static}}
article details button{background:#2456a6;color:#fff}
article .code{background:#d8f3e7;color:#105440;padding:5px 9px;border-radius:9px}
#saved[aria-pressed=true]{background:#ffe5a1;color:#663e00}
article details summary{color:var(--tg-theme-link-color,#2456a6)}
.reader{background:var(--paper);color:inherit;border:0;border-radius:14px;padding:8px;width:min(96vw,930px);user-select:none;-webkit-touch-callout:none}
.reader::backdrop{background:#05162dc9}.area{max-height:77dvh;overflow:auto;text-align:center}.reader img{width:100%;pointer-events:none}.reader button:disabled{opacity:.4}
details{scroll-margin-top:185px}.methods{display:flex;gap:5px;flex-wrap:wrap;margin:10px 0}.methods button{padding:7px 9px}.methods button[aria-pressed=true]{background:#107355}
@media print{body{display:none}}
#grid{scroll-margin-top:185px}article{min-width:0;overflow-wrap:anywhere}
.review select{border:1px solid #829ab844;font-size:12px}
.badge{font-size:11px;display:inline-block;border-radius:6px;padding:4px 7px;font-weight:650;background:#e2efff;color:#153f76}
.badge.rel{background:#fff1cd;color:#774300}
article .labels{display:flex;gap:5px;flex-wrap:wrap;margin-top:9px}
article details .document{margin:6px 6px 0 0;background:#e2efff;color:#153f76}
article details .source{font-weight:600;color:var(--tg-theme-link-color,#165d80);font-size:13px}
.reader{max-height:95dvh}.reader .row button{padding:8px}.reader span{font-size:13px}
#summary{min-width:0}#sort{max-width:38%}
@media(max-width:440px){.filters button{padding:7px 9px;font-size:12px;flex:0 0 auto}.filters{scrollbar-width:thin}main{padding:10px}}
body{background-image:radial-gradient(ellipse at top right,#3bc29f20,transparent 60%);background-attachment:fixed}
nav,article,#profiles{background:color-mix(in srgb,var(--paper) 86%,transparent);backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px)}
nav{border-radius:18px;padding:9px;margin:10px 0;border:1px solid #8899b02b}
nav input,nav select{background:color-mix(in srgb,var(--paper) 93%,#728498)}
#profiles{padding:14px;border-radius:15px;overflow-wrap:anywhere}
.timer{font-variant-numeric:tabular-nums;font-weight:700;color:var(--accent);margin:8px 0}
article{scroll-margin-top:190px;padding:15px}header{padding:18px}
article footer{flex-wrap:wrap}.price{display:grid}.price del{font-size:12px;color:var(--hint)}
.request{width:100%;margin-top:10px}button:disabled{opacity:.65}
@media(prefers-color-scheme:dark){.timer{color:var(--ink)}}
.searchbar{display:flex;gap:6px;align-items:stretch}.searchbar input{flex:1;min-width:0}.searchbar button{flex:none;padding-inline:10px}
.person{display:block;margin-top:6px;width:100%;text-align:left}.request{scroll-margin-top:180px}
</style></head>
<body><main>
<header><small>PROFESSOR  /  BATCH LIBRARY</small><h1>__SECTION_TITLE__</h1><p>Prelims &amp; Current Affairs · 2027<br><span id="identity"></span></p></header>
<details id="profiles" hidden><summary>Student profiles</summary><div class="searchbar"><input id="student" type="search" inputmode="numeric" placeholder="Telegram ID" aria-label="Find a student by Telegram ID"><button id="lookup">Find</button></div><div id="people" aria-live="polite"></div><button id="morePeople" hidden>More profiles</button></details>
<nav><div class="searchbar"><input id="q" type="search" maxlength="240" placeholder="Course, subject or faculty" aria-label="Search course or faculty"><button id="suggest" disabled>Find matches</button></div>
<div class="pair"><select id="exam" aria-label="Exam or category"><option value="">All categories</option></select><select id="subject" aria-label="Subject"><option value="">All subjects</option></select></div>
<div class="row filters"><button data-lang="" aria-pressed="true">All</button><button data-lang="hindi">हिंदी</button><button data-lang="english">English</button><button data-lang="hinglish">Hinglish</button><button id="saved" aria-pressed="false">★ Saved</button></div></nav>
<button id="deals" aria-pressed="false">🏷 Active offers</button><div class="pair review"><select id="scope" aria-label="Batch match"><option value="">All listings</option><option value="exact">Matched programmes</option><option value="related">References only</option></select><select id="docs" aria-label="Document type"><option value="">All documents</option><option value="brochure">Brochures only</option><option value="hi">हिंदी ब्रोशर</option><option value="schedule">Schedules</option><option value="archive">Earlier brochures</option></select></div>
<div class="row"><div id="summary" aria-live="polite"></div><button id="clear">Reset</button><select id="sort" aria-label="Sort courses"><option value="">By subject</option><option value="name">Name A–Z</option><option value="price">Price ↑</option></select></div>
<div id="notice" role="status">Checking membership…</div><section id="grid"></section>
<button id="more" hidden>Show more</button></main>
<script>
const tg=window.Telegram?.WebApp, BOT_USERNAME="__BOT_USERNAME__", $=id=>document.getElementById(id);
tg?.ready();tg?.expand();
const key="saved-courses:"+BOT_USERNAME+":"+(tg?.initDataUnsafe?.user?.id||"guest");
const params=new URLSearchParams(location.search);
let smartMatches=null, queryVersion=0, clockOffset=0, quoteRefresh=0;
let dealTarget=params.get("deal")||(/^deal_/.test(tg?.initDataUnsafe?.start_param||params.get("tgWebAppStartParam")||"")?(tg?.initDataUnsafe?.start_param||params.get("tgWebAppStartParam")).slice(5):"");
function discounted(c){return c.match!=="related"&&c.list_price>c.price&&c.expires>(Date.now()+clockOffset)/1000}
let focusID=Number(params.get("batch"));
let saved=new Set(),lang="",onlySaved=params.get("saved")==="1",all=[],limit=16,ready=false;
try{saved=new Set(JSON.parse(localStorage.getItem(key)||"[]"))}catch{}
function el(tag,text,cls=""){let n=document.createElement(tag);n.textContent=text;n.className=cls;return n}
function notice(label,action,fn){
 $('notice').hidden=false;$('notice').replaceChildren(el("p",label));
 if(action){let b=el("button",action,"primary");b.onclick=fn;$('notice').append(b)}
}
function buzz(){try{if(tg?.isVersionAtLeast?.("6.1"))tg.HapticFeedback.selectionChanged()}catch{}}
function fill(id,label,options){
 const mapped=new Map(options);
 $(id).replaceChildren(new Option(label,""),...[...mapped].sort((a,b)=>a[1].localeCompare(b[1])).map(([k,v])=>new Option(v,k)))
}
function subjects(){
 const cat=$("exam").value;
 if(cat==="foundation_cycle"){fill("subject","All subjects",all.filter(c=>c.target==="2027–28").flatMap(c=>c.paths.flatMap(p=>p.slice(1))));return}
 fill("subject","All subjects",all.flatMap(c=>c.paths.filter(p=>!cat||p[0][0]===cat).flatMap(p=>p.slice(1))))
}
function resetFilters(){
 dealTarget="";
 smartMatches=null;queryVersion++;$("suggest").disabled=true;
 focusID=0;$("docs").value="";$("scope").value="";$("exam").value="";subjects();$("sort").value="";$("q").value="";onlySaved=false;
 document.querySelector('[data-lang=""]').click()
}
function mediumMatch(value,want){
 if(!want)return true;
 if(want==="both")return value==="both"||value==="bilingual";
 if(want==="hinglish")return value==="hinglish";
 return value===want||["both","bilingual"].includes(value)||(want==="hindi"?["हिंदी","हिन्दी"]:["अंग्रेज़ी"]).includes(value)
}
function docMatch(c,mode){
 if(!mode)return true;
 if(mode==="brochure")return c.brochure;
 return c.documents.some(d=>mode==="hi"?(/हिंदी/.test(d.label)||(c.medium==="Hindi"&&c.brochure)):d.kind===mode)
}
function tick(){
 for(const n of document.querySelectorAll(".timer")){
  const t=Math.max(0,Math.ceil(Number(n.dataset.until)-(Date.now()+clockOffset)/1000));
  n.textContent=t?n.dataset.label+" · "+[Math.floor(t/3600),Math.floor(t/60)%60,t%60].map(v=>String(v).padStart(2,"0")).join(":")+" left":"Offer ended · refresh price";
  if(!t){
   const a=n.closest("article");a.querySelector(".request").disabled=true;
   if(Date.now()>quoteRefresh)refreshQuotes();
   const price=a.querySelector(".price");
   if(!price.querySelector("button")){
     const refresh=el("button","Refresh");refresh.onclick=refreshQuotes;price.replaceChildren(refresh)
   }
  }
 }
}
setInterval(tick,1000);
function render(reset=true){
 if(!ready)return;
 if(reset)limit=16;
 const query=smartMatches===null?$('q').value.trim().toLowerCase():'';
 const category=$("exam").value,subject=$("subject").value;
 const matches=p=>(!category||category==="foundation_cycle"||p[0][0]===category)&&(!subject||p.some(x=>x[0]===subject));
 $("deals").setAttribute("aria-pressed",String(!!dealTarget));
 $("deals").textContent=dealTarget?"🏷 Showing offers · Clear":"🏷 Active offers";
 let rows=all.filter(c=>(!dealTarget||(discounted(c)&&(dealTarget==="all"||dealTarget==="b"+c.id||c.paths.some(p=>p.some(x=>"s_"+x[0]===dealTarget)))))&&(smartMatches===null||smartMatches.includes(c.id))&&(category!=="foundation_cycle"||c.target==="2027–28")&&(!focusID||focusID===c.id)&&(!onlySaved||saved.has(c.id))&&c.paths.some(matches)
    &&query.split(/\s+/).every(term=>c.search.includes(term))
    &&mediumMatch(c.lang,lang)&&docMatch(c,$("docs").value)&&(!$("scope").value||c.match===$("scope").value));
 const pathLabel=c=>c.paths.find(matches).map(x=>x[1]).join("  ›  ");
 const order=["upsc","prelims_mains","test_series","subject_specific","upsc_optional","state_psc","net_jrf"];
 const priority=c=>{
   const keys=c.paths.flatMap(p=>p.map(x=>x[0]));
   if(keys.some(k=>["upsc_prelims","upsc_ts_prelims"].includes(k)))return c.source_name.includes("2027")?-3:-1;
   if(keys.includes("upsc_ca"))return -2;
   const i=order.indexOf(c.paths.find(matches)[0][0]);return i<0?99:i};
 if(!$("sort").value)rows.sort((a,b)=>Number(discounted(b))-Number(discounted(a))||Number(a.match==="related")-Number(b.match==="related")||priority(a)-priority(b)||pathLabel(a).localeCompare(pathLabel(b))||a.name.localeCompare(b.name));
 $('saved').setAttribute("aria-pressed",onlySaved);
 $('clear').textContent=focusID?"Show all":"Reset";
 if($("sort").value==="name")rows.sort((a,b)=>a.name.localeCompare(b.name));
 if($("sort").value==="price")rows.sort((a,b)=>(a.price??Infinity)-(b.price??Infinity));
 $('summary').textContent=rows.length+(rows.length===1?" batch":" batches");$('notice').hidden=true;
 $('saved').textContent="★ Saved "+saved.size;
 $('more').hidden=limit>=rows.length;
 if(smartMatches!==null&&!$('sort').value)rows.sort((a,b)=>smartMatches.indexOf(a.id)-smartMatches.indexOf(b.id));
 if(!rows.length)notice(onlySaved?"No saved matches on this device.":"No matches in this selection.","Reset filters",resetFilters);
 const frag=document.createDocumentFragment();
 for(const c of rows.slice(0,limit)){
  const card=el("article",""),head=el("div","","row"),star=el("button",saved.has(c.id)?"★":"☆","star");
  star.setAttribute("aria-label","Save "+c.name);star.setAttribute("aria-pressed",saved.has(c.id));
  star.onclick=()=>{buzz();saved.has(c.id)?saved.delete(c.id):saved.add(c.id);try{localStorage.setItem(key,JSON.stringify([...saved]))}catch{}
  if(onlySaved)return render(false);star.textContent=saved.has(c.id)?"★":"☆";star.setAttribute("aria-pressed",saved.has(c.id));$('saved').textContent="★ Saved "+saved.size};
  head.append(el("span",c.code+(c.trending?"   ·   Trending":""),"code"),star);
  const labels=el("div","","labels");
  const medium=c.medium==="Both"?"हिंदी + English":c.medium==="Unknown"?"Medium unconfirmed":c.medium;
  labels.append(el("span",medium,"badge"));
  if(c.match==="related")labels.append(el("span","Reference only","badge rel"));
  if(c.brochure)labels.append(el("span","Brochure","badge"));
  if(c.reviews)labels.append(el("span","★ "+c.rating+" · "+c.reviews+(c.reviews===1?" verified buyer":" verified buyers"),"badge"));
  if(c.remaining!=null)labels.append(el("span",c.remaining?c.remaining+" seats left":"Full","badge"));
  card.append(head,el("div",pathLabel(c),"tag"),el("h2",c.source_name),
      labels);
  const d=el("details","");d.open=!!focusID;
  d.append(el("summary","Batch details"),el("p",c.match==="related"?"Different session or partial programme. Check the coverage below.":"Batch code · "+c.code,"source"),
    el("p",c.description||c.notes||"No additional details listed."),
    el("p","Teaching medium · "+medium),
    el("p",c.paths.map(p=>p.map(x=>x[1]).join(" › ")).join("\n")),
    el("p","Availability and access period require confirmation."));
  const money=v=>"₹"+v.toLocaleString("en-IN");
  for(const [index,doc] of c.documents.entries()){
    const view=el("button",doc.label+" · "+doc.pages+" pp","document");
    view.onclick=()=>showPDF(c,index);d.append(view)
  }
  if(!c.documents.length)d.append(el("p","Matching PDF unavailable."));
  if(c.price!=null&&c.match!=="related"){
    d.append(el("h2","Price breakdown"),el("p",c.list_price>c.price?
      money(c.list_price)+" − "+money(c.list_price-c.price)+" offer = "+money(c.price):"Listed price · "+money(c.price)));
    const methods=el("div","","methods"),info=el("p","");
    info.setAttribute("role","status");
    for(const name of ["Amazon Gift Card","PhonePe Gift Card","UPI"]){
      const b=el("button",name);
      b.onclick=()=>{
        buzz();
        for(const child of methods.children)child.setAttribute("aria-pressed",child===b);
        info.textContent=name==="UPI"?(c.upi_fee==null?"UPI fee not specified for this amount.":"Estimate · "+money(c.price)+" + "+money(c.upi_fee)+" service fee = "+money(c.price+c.upi_fee)):
          name+" · "+money(c.price)+" estimated value. Never send a redemption code or PIN.";
      };
      methods.append(b)
    }
    const calc=el("details","");
    calc.append(el("summary","Estimates only · no checkout"),methods,info,el("p","Gift cards and UPI are unavailable for digital course checkout in Telegram."));d.append(calc);
  }
  const canBuy=c.match!=="related"&&c.price>0&&c.remaining!==0;
  function openBuyChat(){
    buzz();
    const link="https://t.me/"+BOT_USERNAME+"?start=buy_"+c.id;
    if(tg?.initData && typeof tg.openTelegramLink==="function"){
      try{
        tg.openTelegramLink(link);
        if(!tg.isVersionAtLeast || tg.isVersionAtLeast("7.0"))tg.close?.();
        return
      }catch{}
    }
    location.assign(link)
  }
  if(canBuy){
    const buy=el("button","Open in bot · "+money(c.price),"primary request");
    buy.onclick=openBuyChat;
    d.insertBefore(buy,d.children[1])
  }
  if(c.expires&&canBuy){
    const timer=el("div","","timer");timer.dataset.until=c.expires;
    timer.dataset.label=(c.percent?c.percent+"% off":"Personal offer")+" · Save "+money(Math.round((c.list_price-c.price)*100)/100);
    card.append(timer)
  }
  if(c.can_review){
    const form=el("div","","methods"),choice=el("select","");
    choice.setAttribute("aria-label","Rate this batch");
    for(let i=1;i<=5;i++)choice.add(new Option(i+" ★",String(i)));
    choice.selectedIndex=-1;const save=el("button","Save my rating");save.disabled=true;
    choice.onchange=()=>{save.disabled=false};
    save.onclick=async()=>{
      save.disabled=true;
      try{
        const res=await fetch("/api/reviews/"+c.id+"?rating="+choice.value,{method:"POST",headers:authHeaders()});
        if(!res.ok)throw Error();save.textContent="Rating saved";await refreshQuotes()
      }catch{save.disabled=false;save.textContent="Retry rating"}
    };
    form.append(choice,save);d.append(el("p","Your verified purchase · Rate this batch"),form)
  }
  card.append(d);
  const foot=el("footer","","row"),open=el("button",c.match==="related"?"View reference":canBuy?"Buy in bot ↗":"Details","primary");
  function expand(){buzz();d.open=true;d.scrollIntoView({block:"start"})}
  open.onclick=canBuy?openBuyChat:expand;
  card.onclick=e=>{if(!e.target.closest("button,details"))expand()};
  const price=el("div","","price");
  if(canBuy&&c.list_price>c.price)price.append(el("del",money(c.list_price)));
  price.append(el("strong",c.match==="related"?"Reference":c.price==null?"Check price":money(c.price)));foot.append(price,open);card.append(foot);frag.append(card)
 }
 $('grid').replaceChildren(frag);tick()
}
function showPDF(c,index){
 const dialog=el("dialog","","reader"),bar=el("div","","row"),prev=el("button","‹ Prev"),next=el("button","Next ›"),close=el("button","Close"),status=el("span",""),img=el("img",""),area=el("div","","area"),retry=el("button","Retry");
 let current=1,url,ctrl;dialog.setAttribute("aria-label",c.documents[index].label);
 img.alt="Brochure for "+c.code;img.draggable=false;
 dialog.oncontextmenu=e=>e.preventDefault();
 bar.append(prev,status,next,close);area.append(img,retry);dialog.append(bar,area);document.body.append(dialog);
 dialog.onclose=()=>{ctrl?.abort();if(url)URL.revokeObjectURL(url);dialog.remove()};
 close.onclick=()=>dialog.close();
 prev.onclick=()=>page(current-1);next.onclick=()=>page(current+1);retry.onclick=()=>page(current);
 async function page(n){
   current=n;prev.disabled=next.disabled=retry.hidden=img.hidden=true;status.textContent="Loading…";
   ctrl=new AbortController();
   try{
     const r=await fetch("/api/brochure/"+c.id+"/"+n+"?variant="+index,{headers:{"X-Telegram-Init-Data":tg.initData},cache:"no-store",signal:ctrl.signal});
     if(!r.ok)throw Error(r.status===401?"Reopen in Telegram":r.status===403?"Verify membership":"PDF unavailable");
     const total=Number(r.headers.get("X-Page-Count")),blob=await r.blob();
     if(!dialog.open)return;
     if(url)URL.revokeObjectURL(url);
     img.src=url=URL.createObjectURL(blob);await img.decode();
     img.hidden=false;area.scrollTop=0;status.textContent=n+" / "+total;next.disabled=n>=total
   }catch(e){status.textContent=e.message;retry.hidden=false}
   prev.disabled=n<=1;
 }
 dialog.showModal();page(1)
}
function authHeaders(){return {"X-Telegram-Init-Data":tg.initData}}
async function updateCatalog(response){
 const ms=Number(response.headers.get("X-Server-Time-Ms"));
 if(ms)clockOffset=ms-Date.now();
 all=(await response.json()).map(c=>({...c,search:[c.code,c.faculty,c.source_name,c.description,c.medium,c.medium==="Both"?"hindi english हिंदी":c.medium==="Hindi"?"हिंदी":"",...c.documents.map(d=>d.label),c.target==="2027–28"?"2028 2027-28 2027/28 foundation":"",...c.paths.flat(2)].join(" ").toLowerCase(),lang:(c.medium||"").toLowerCase()}));
}
let refreshing=false;
function priceSignature(){return JSON.stringify(all.map(c=>[c.id,c.price,c.list_price,c.expires,c.remaining,c.rating,c.reviews]))}
async function refreshQuotes(silent=false){
 if(refreshing)return;refreshing=true;
 const prior=priceSignature();
 quoteRefresh=Date.now()+15000;
 try{
   const res=await fetch("/api/courses?section_key=__SECTION_KEY__",{headers:authHeaders(),cache:"no-store"});
   if(!res.ok)throw Error();await updateCatalog(res);if(silent!==true||priceSignature()!==prior)render(false)
 }catch{if(silent!==true)notice("Prices could not be updated.","Retry",refreshQuotes)}finally{refreshing=false}
}
function syncVisible(){if(ready&&!document.hidden&&Date.now()>quoteRefresh)refreshQuotes(true)}
document.addEventListener("visibilitychange",syncVisible);
setInterval(syncVisible,60000);
async function load(){
 const reopen=()=>{const url="https://t.me/"+BOT_USERNAME+"?start=batchlist";if(tg?.initData){tg.openTelegramLink(url);tg.close()}else location.assign(url)};
 if(!tg?.initData)return notice("Open the course library inside Telegram.","Open bot",reopen);
 notice("Checking membership…");
 try{
  const r=await fetch("/api/courses?section_key=__SECTION_KEY__",{headers:{"X-Telegram-Init-Data":tg.initData},cache:"no-store"});
  if(r.status===403)return notice("Join the backup channel, then tap Verify membership in the bot.","Return to bot",reopen);
  if(r.status===401)return notice("Session expired. Open the library again.","Open bot",reopen);
  if(!r.ok)throw Error();
  const id=r.headers.get("X-Profile-ID");
  if(id)$("identity").textContent="My profile · Telegram ID "+id;
  if(r.headers.get("X-Desk")==="admin"){
    $("profiles").hidden=false;
    let cursor="",profileRun=0;
    const profiles=async(more=false)=>{
      const run=++profileRun,params=new URLSearchParams();
      if(more&&cursor)params.set("before",cursor);
      if($("student").value.trim())params.set("user_id",$("student").value.trim());
      if(!more)$("people").replaceChildren();
      $("morePeople").hidden=true;
      try{
        const resp=await fetch("/api/profiles?"+params,{headers:authHeaders(),cache:"no-store"});
        if(!resp.ok)throw Error();
        const data=await resp.json();if(run!==profileRun)return;
        cursor=data.next;
        for(const x of data.users){
          const person=el("button",x.name+" · "+x.id+" · "+x.seen+" IST","person");
          person.onclick=()=>{$("student").value=x.id;profiles()};
          $("people").append(person);
          if(x.enrolled!=null)$("people").append(el("p","Enrolled "+x.enrolled+" · Recent enquiries "+(x.enquiries.join(", ")||"—")))
        }
        if(!data.users.length)$("people").append(el("p","No matching profile."));
        $("morePeople").hidden=!cursor
      }catch{if(run===profileRun)$("people").textContent="Could not load profiles. Check the Telegram ID and retry."}
    };
    $("profiles").ontoggle=()=>{if($("profiles").open)profiles()};
    $("lookup").onclick=()=>profiles();$("morePeople").onclick=()=>profiles(true);
    $("student").onkeydown=e=>{if(e.key==="Enter")profiles()}
  }
  await updateCatalog(r);
  fill("exam","All categories",all.flatMap(c=>c.paths.map(p=>p[0]))); 
  $("exam").add(new Option("Foundation 2027–28","foundation_cycle"),1);
  if(params.get("track")==="foundation")$("exam").value="foundation_cycle";
  const section=params.get("category");
  const selected=section&&all.flatMap(c=>c.paths).find(p=>p.some(x=>x[0]===section));
  if(selected)$("exam").value=selected[0][0];
  subjects();
  if(selected&&selected[0][0]!==section)$("subject").value=section;
  saved=new Set([...saved].filter(id=>all.some(c=>c.id===id)));
  ready=true;render();if(focusID)$("grid").scrollIntoView({block:"start"})
 }catch{notice("Couldn’t load courses. Check your connection.","Retry",load)}
}
$("deals").onclick=()=>{dealTarget=dealTarget?"":"all";focusID=0;render()};
$('docs').onchange=$('scope').onchange=()=>{focusID=0;render()};
$('exam').onchange=()=>{focusID=0;subjects();render()};
$('subject').onchange=()=>{focusID=0;render()};
$('clear').onclick=resetFilters;
$('q').oninput=()=>{queryVersion++;smartMatches=null;focusID=0;$("suggest").disabled=!$("q").value.trim();render()};
$("suggest").onclick=async()=>{
 const query=$("q").value.trim(),version=++queryVersion;if(!query)return;
 $("suggest").disabled=true;$("suggest").textContent="Searching…";
 try{
   const response=await fetch("/api/course-search",{method:"POST",headers:{...authHeaders(),"Content-Type":"application/json"},body:JSON.stringify({query})});
   if(!response.ok)throw Error();const data=await response.json();
   if(version===queryVersion){smartMatches=data.ids;focusID=0;render()}
 }catch{if(version===queryVersion)notice("Search unavailable. Try a course name or batch code.")}
 finally{$("suggest").textContent="Find matches";$("suggest").disabled=!$("q").value.trim()}
};
$("q").onkeydown=e=>{if(e.key==="Enter"&&!$("suggest").disabled)$("suggest").click()};$('sort').onchange=()=>render();
$('saved').onclick=()=>{buzz();focusID=0;onlySaved=!onlySaved;$('saved').setAttribute("aria-pressed",onlySaved);render()};
document.querySelectorAll("[data-lang]").forEach(b=>b.onclick=()=>{buzz();lang=b.dataset.lang;document.querySelectorAll("[data-lang]").forEach(a=>a.setAttribute("aria-pressed",a===b));render()});
$('more').onclick=()=>{limit+=16;render(false)};
load();
</script></body></html>"""
def render_section_page(section_key: str, section_title: str, tagline: str, bot_username: str = "") -> str:
    import html
    import re
    # section_key comes from the URL: only plain identifiers may reach the page (blocks script injection).
    safe_key = section_key if re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", section_key or "") else "all"
    return (
        SECTION_HTML
        .replace("__SECTION_KEY__", safe_key)
        .replace("__SECTION_TITLE__", html.escape(section_title))
        .replace("__TAGLINE__", html.escape(tagline))
        .replace("__BOT_USERNAME__", re.sub(r"[^A-Za-z0-9_]", "", bot_username or ""))
    )
