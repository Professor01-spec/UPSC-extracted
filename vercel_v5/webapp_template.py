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
</style></head>
<body><main>
<header><small>UPSC  /  COURSE LIBRARY</small><h1>__SECTION_TITLE__</h1><p>Search courses, compare prices and save your shortlist.</p></header>
<nav><input id="q" type="search" placeholder="Course or faculty" aria-label="Search course or faculty">
<div class="row filters"><button data-lang="" aria-pressed="true">All</button><button data-lang="hindi">हिन्दी</button><button data-lang="english">English</button><button id="saved" aria-pressed="false">★ Saved</button></div></nav>
<div class="row"><div id="summary" aria-live="polite"></div><select id="sort" aria-label="Sort courses"><option value="">Default order</option><option value="name">Name A–Z</option><option value="price">Price ↑</option></select></div>
<div id="notice" role="status">Checking membership…</div><section id="grid"></section>
<button id="more" hidden>Show more</button></main>
<script>
const tg=window.Telegram?.WebApp, BOT_USERNAME="__BOT_USERNAME__", $=id=>document.getElementById(id);
tg?.ready();tg?.expand();
const key="saved-courses:"+BOT_USERNAME+":"+(tg?.initDataUnsafe?.user?.id||"guest");
let saved=new Set(),lang="",onlySaved=false,all=[],limit=16,ready=false;
try{saved=new Set(JSON.parse(localStorage.getItem(key)||"[]"))}catch{}
function el(tag,text,cls=""){let n=document.createElement(tag);n.textContent=text;n.className=cls;return n}
function notice(label,action,fn){
 $('notice').hidden=false;$('notice').replaceChildren(el("p",label));
 if(action){let b=el("button",action,"primary");b.onclick=fn;$('notice').append(b)}
}
function buzz(){try{if(tg?.isVersionAtLeast?.("6.1"))tg.HapticFeedback.selectionChanged()}catch{}}
function render(reset=true){
 if(!ready)return;
 if(reset)limit=16;
 const query=$('q').value.trim().toLowerCase();
 let rows=all.filter(c=>(!onlySaved||saved.has(c.id))&&c.search.includes(query)&&(!lang||c.lang.includes(lang)||c.lang.includes(lang==="hindi"?"हिंदी":"अंग्रेज़ी")||c.lang.includes("bilingual")));
 if($("sort").value==="name")rows.sort((a,b)=>a.name.localeCompare(b.name));
 if($("sort").value==="price")rows.sort((a,b)=>(a.price??Infinity)-(b.price??Infinity));
 $('summary').textContent=rows.length+" courses";$('notice').hidden=true;
 $('saved').textContent="★ Saved "+saved.size;
 $('more').hidden=limit>=rows.length;
 if(!rows.length)notice(onlySaved?"No saved matches in this section.":"No matches. Try another course or faculty.","Reset filters",()=>{$('q').value="";onlySaved=false;$('saved').setAttribute("aria-pressed","false");document.querySelector('[data-lang=""]').click()});
 const frag=document.createDocumentFragment();
 for(const c of rows.slice(0,limit)){
  const card=el("article",""),head=el("div","","row"),star=el("button",saved.has(c.id)?"★":"☆","star");
  star.setAttribute("aria-label","Save "+c.name);star.setAttribute("aria-pressed",saved.has(c.id));
  star.onclick=()=>{buzz();saved.has(c.id)?saved.delete(c.id):saved.add(c.id);try{localStorage.setItem(key,JSON.stringify([...saved]))}catch{}
  if(onlySaved)return render(false);star.textContent=saved.has(c.id)?"★":"☆";star.setAttribute("aria-pressed",saved.has(c.id));$('saved').textContent="★ Saved "+saved.size};
  head.append(el("h2",c.name),star);card.append(head,el("p",[c.faculty,c.medium].filter(Boolean).join(" · ")));
  if(c.notes){let d=el("details","");d.append(el("summary","Course details"),el("p",c.notes));card.append(d)}
  const foot=el("footer","","row"),open=el("button","View in bot →","primary");
  open.onclick=()=>{buzz();tg.openTelegramLink("https://t.me/"+BOT_USERNAME+"?start=buy_"+c.id);tg.close()};
  foot.append(el("strong",c.price==null?"Price on request":"₹"+c.price.toLocaleString("en-IN")),open);card.append(foot);frag.append(card)
 }
 $('grid').replaceChildren(frag)
}
async function load(){
 const reopen=()=>{const url="https://t.me/"+BOT_USERNAME+"?start=courses";if(tg?.initData){tg.openTelegramLink(url);tg.close()}else location.assign(url)};
 if(!tg?.initData)return notice("Open the course library inside Telegram.","Open bot",reopen);
 notice("Checking membership…");
 try{
  const r=await fetch("/api/courses?section_key=__SECTION_KEY__",{headers:{"X-Telegram-Init-Data":tg.initData},cache:"no-store"});
  if(r.status===403)return notice("Join the backup channel, then tap I’ve joined in the bot.","Return to bot",reopen);
  if(r.status===401)return notice("Session expired. Open the library again.","Open bot",reopen);
  if(!r.ok)throw Error();
  all=(await r.json()).map(c=>({...c,search:[c.name,c.faculty].join(" ").toLowerCase(),lang:(c.medium||"").toLowerCase()}));ready=true;render()
 }catch{notice("Couldn’t load courses. Check your connection.","Retry",load)}
}
$('q').oninput=()=>render();$('sort').onchange=()=>render();
$('saved').onclick=()=>{buzz();onlySaved=!onlySaved;$('saved').setAttribute("aria-pressed",onlySaved);render()};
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
