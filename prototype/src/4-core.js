/* ---------- state ---------- */
const S={view:'home',room:'willow',rtab:'files',folder:'fin',sel:new Set(),anchor:null,cur:null,sort:{k:'idx',d:1},filt:'',
  tabs:[],active:'main',split:null,viewAs:null,insp:true,pos:{},reveal:false,actf:'all',paused:new Set(),newOnly:false,saved:null};
const store={get(k,d){try{return JSON.parse(localStorage.getItem('vdr:'+k))??d}catch(e){return d}},set(k,v){try{localStorage.setItem('vdr:'+k,JSON.stringify(v))}catch(e){}}};
S.pos=store.get('pos',null)||{cim:{p:8,t:3},fy:{p:1,t:2},pipe:{p:2,t:1}};
const who=()=>S.viewAs?(members(S.viewAs).find(p=>p.st==='active')||members(S.viewAs)[0]):ME;
const staff=()=>!S.viewAs;
const myLevel=f=>staff()?'orig':level(f.folder,S.viewAs);
const visibleFiles=fo=>filesIn(fo).filter(f=>staff()||canSee(f,S.viewAs));
const visibleFolders=room=>FOLDERS.filter(f=>f.room===room&&(staff()||level(f.id,S.viewAs)!=='none'));
const myRooms=()=>Object.keys(ROOMS).filter(r=>staff()||group(S.viewAs).room===r);
const SK={};
function mySess(doc){const u=who().id,k=u+':'+doc;if(!SK[k]){SK[k]={code:newCode(),user:u,doc,at:new Date(NOW),ip:who().ip,dev:who().dev,pages:{},live:true};SESS.push(SK[k])}return SK[k]}

/* ---------- small ui kit ---------- */
function toast(msg,undo){
  const t=h(`<div class="toast"><span>${esc(msg)}</span>${undo?'<button>Undo</button>':''}</div>`);
  if(undo)$('button',t).onclick=()=>{undo();t.remove();renderAll()};
  $('#toasts').append(t);setTimeout(()=>t.remove(),undo?7000:3600);
}
function closeLayer(){$('#layer').innerHTML=''}
function menu(at,items){
  closeLayer();
  const m=h('<div class="menu"></div>');
  for(const it of items){
    if(!it)continue;
    if(it==='-'){m.append(h('<hr>'));continue}
    if(it.head){m.append(h(`<div class="mh">${esc(it.head)}</div>`));continue}
    const b=h(`<button class="${it.danger?'d':''}">${it.icon?i(it.icon):''}<span>${esc(it.label)}</span>${it.hint?`<small>${esc(it.hint)}</small>`:''}</button>`);
    b.onclick=()=>{closeLayer();it.fn()};m.append(b);
  }
  $('#layer').append(m);
  const r=at.getBoundingClientRect?at.getBoundingClientRect():{left:at.x,bottom:at.y,top:at.y,right:at.x};
  const mw=m.offsetWidth,mh=m.offsetHeight;
  m.style.left=Math.max(8,Math.min(r.left,innerWidth-mw-8))+'px';
  m.style.top=(r.bottom+mh+8>innerHeight?Math.max(8,r.top-mh-4):r.bottom+4)+'px';
}
function modal(html,wide){
  closeLayer();
  const s=h(`<div class="scrim"><div class="modal ${wide?'w':''}" role="dialog" aria-modal="true">${html}</div></div>`);
  s.addEventListener('mousedown',e=>{if(e.target===s)closeLayer()});
  $('#layer').append(s);const f=$('input,select,textarea',s);f&&f.focus();return s;
}
document.addEventListener('mousedown',e=>{if($('#layer .menu')&&!e.target.closest('.menu'))closeLayer()},true);
const pill=(st,f)=>({pub:'<span class="pill g"><i></i>Published</span>',unpub:'<span class="pill a"><i></i>Unpublished</span>',review:'<span class="pill b"><i></i>Needs review</span>',
  blocked:'<span class="pill r"><i></i>Blocked</span>',checking:`<span class="pill b" title="${esc(STEPS[f?.step??0])}"><span class="spin"></span>Checking ${(f?.step??0)+1} of ${STEPS.length}</span>`}[st]);

/* ---------- shell ---------- */
function renderBanner(){
  const el=$('#banner');
  if(!S.viewAs){el.innerHTML='';return}
  const g=group(S.viewAs),p=who();
  el.innerHTML=`<div class="banner">${i('eye')}<span>Preview: this is exactly what <b>${esc(g.name)}</b> see, shown as ${esc(p.n)} (${esc(ORG[p.org].name)}). Nothing you do here is sent to them.</span><button class="btn sm" data-act="exitPreview">Exit preview</button></div>`;
}
function attention(room){
  const fs=FILES.filter(f=>roomOf(f)===room);
  return fs.filter(f=>['review','blocked'].includes(f.status)).length;
}
function renderSB(){
  const rooms=myRooms(),p=who();
  $('#sb').innerHTML=`
  <div class="brand"><span class="mk">S</span><b>Surge</b><span>Data rooms</span></div>
  <button class="sbsearch" data-act="palette">${i('search')}<span>Search</span><kbd>${/Mac/.test(navigator.platform)?'⌘':'Ctrl '}K</kbd></button>
  <button class="nav ${S.view==='home'?'on':''}" data-act="go" data-v="home">${i('home')}Home</button>
  <div class="sbh">Rooms${staff()?`<button data-act="newRoom" title="New room" aria-label="New room">${i('plus','s')}</button>`:''}</div>
  ${rooms.map(r=>`<button class="nav ${S.view==='room'&&S.room===r?'on':''}" data-act="openRoom" data-r="${r}"><span class="st ${ROOMS[r].kind==='Investor room'?'inv':''}"></span><span class="ell">${esc(ROOMS[r].name)}</span>${staff()&&attention(r)?`<span class="ct">${attention(r)}</span>`:''}</button>`).join('')}
  ${staff()?`<div class="sbh">Tools</div><button class="nav ${S.view==='trace'?'on':''}" data-act="go" data-v="trace">${i('scan')}Trace a leak</button>`:''}
  <div class="sbfoot">
    <div class="sess">${i('clock','s')}<span>Locks after 15 min idle</span><button data-act="lock">Lock now</button></div>
    <button class="me" data-act="meMenu">${av(p)}<span class="t"><span class="ell" style="display:block;font-weight:600">${esc(p.n)}</span><small class="ell">${esc(ORG[p.org].name)}</small></span>${i('more')}</button>
  </div>`;
}
const viewTitle=()=>S.view==='home'?['home','Home']:S.view==='trace'?['scan','Trace a leak']:['folder',ROOMS[S.room].name];
function renderTabs(){
  const [ic,tt]=viewTitle();
  $('#tabs').innerHTML=`<button class="tab main ${S.active==='main'?'on':''}" data-act="tab" data-t="main">${i(ic)}<span class="ell">${esc(tt)}</span></button>`+
   S.tabs.map(id=>{const f=file(id);return`<div class="tab ${S.active===id?'on':''} ${S.split===id?'sp':''}" data-act="tab" data-t="${id}" title="${esc(f.name)}" role="button" tabindex="0"><span class="fic ${f.type}" style="width:18px;height:18px">${i(f.type,'s')}</span><span class="ell">${esc(f.name)}</span>${S.split===id?'<span class="tag">Right</span>':''}<button class="cl" data-act="closeTab" data-t="${id}" aria-label="Close ${esc(f.name)}">${i('x','s')}</button></div>`}).join('')+
   (S.tabs.length?`<div class="tabr"><button class="btn sm ${S.split?'on':''}" data-act="splitMenu" title="Show two documents side by side">${i('split')}Side by side</button></div>`:'');
}
const VW=new Map();
function renderStage(){
  const a=$('#paneA'),b=$('#paneB');
  a.replaceChildren();
  if(S.active==='main')renderMain(a);else a.append(viewerEl(S.active));
  if(S.split&&S.split!==S.active){b.hidden=false;b.replaceChildren(viewerEl(S.split))}else{b.hidden=true;b.replaceChildren()}
  for(const id of [S.active,S.split])if(id&&id!=='main'&&VW.has(id))VW.get(id).shown();
}
function renderMain(el){
  if(S.view==='home')renderHome(el);else if(S.view==='trace')renderTrace(el);else renderRoom(el);
}
function renderAll(){renderBanner();renderSB();renderTabs();renderStage()}
function refreshMain(){renderSB();renderTabs();if(S.active==='main'){const a=$('#paneA');a.replaceChildren();renderMain(a)}}

function openDoc(id,side){
  const f=file(id);
  if(f.status==='blocked'){toast('This file is blocked and cannot be opened: '+f.reason);return}
  if(f.status==='checking'){toast('Still being checked. It opens as soon as the pages are rendered.');return}
  if(!S.tabs.includes(id))S.tabs.push(id);
  if(side&&S.active!=='main'&&S.active!==id)S.split=id;else{if(S.split===id)S.split=null;S.active=id}
  renderTabs();renderStage();
}
function closeTab(id){
  const k=S.tabs.indexOf(id);if(k<0)return;
  S.tabs.splice(k,1);VW.get(id)?.destroy();VW.delete(id);
  if(S.split===id)S.split=null;
  if(S.active===id)S.active=S.tabs[k]||S.tabs[k-1]||'main';
  if(S.split===S.active)S.split=null;
  renderTabs();renderStage();
}
function resetViewers(){for(const v of VW.values())v.destroy();VW.clear()}

/* ---------- actions (every clickable thing routes here) ---------- */
const ACT={
  go:t=>{S.view=t.dataset.v;S.active='main';renderAll()},
  openRoom:t=>{S.view='room';S.room=t.dataset.r;S.rtab=t.dataset.tab||'files';S.folder=visibleFolders(S.room)[0]?.id;S.sel.clear();S.cur=null;S.active='main';renderAll()},
  tab:(t,e)=>{if(e.target.closest('.cl'))return;S.active=t.dataset.t;if(S.split===S.active)S.split=null;renderTabs();renderStage()},
  closeTab:t=>closeTab(t.dataset.t),
  splitMenu:t=>{
    const others=S.tabs.filter(x=>x!==S.active);
    if(S.active==='main'){toast('Open a document first, then choose the second one to place beside it.');return}
    menu(t,[{head:'Show beside '+file(S.active).name.slice(0,28)},...others.map(x=>({label:file(x).name,icon:file(x).type,fn:()=>{S.split=x;renderTabs();renderStage()}})),
      !others.length&&{label:'Open another document to compare',icon:'folder',fn:()=>{S.active='main';renderTabs();renderStage()}},
      S.split&&'-',S.split&&{label:'Close side by side',icon:'x',fn:()=>{S.split=null;renderTabs();renderStage()}}]);
  },
  exitPreview:()=>setViewAs(null),
  lock:()=>lockNow(),
  palette:()=>openPalette(),
  meMenu:t=>menu(t,[
    {label:document.documentElement.dataset.theme==='dark'?'Light appearance':'Dark appearance',icon:'moon',fn:()=>{const d=document.documentElement;d.dataset.theme=d.dataset.theme==='dark'?'':'dark';store.set('theme',d.dataset.theme)}},
    {label:'Lock now',icon:'lock',fn:lockNow},
    staff()&&'-',staff()&&{head:'Preview as an outside group'},
    ...(staff()?GROUPS.filter(g=>g.room===S.room).map(g=>({label:g.name,icon:'eye',fn:()=>setViewAs(g.id)})):[]),
    !staff()&&{label:'Exit preview',icon:'x',fn:()=>setViewAs(null)},
  ]),
};
document.addEventListener('click',e=>{const t=e.target.closest('[data-act]');if(t&&ACT[t.dataset.act]){ACT[t.dataset.act](t,e)}});
document.addEventListener('keydown',e=>{
  if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();openPalette();return}
  if(e.key==='Escape'){if($('#layer').children.length){closeLayer();return}if(S.sel.size&&S.active==='main'){S.sel.clear();refreshMain()}}
  if((e.key==='Enter'||e.key===' ')&&e.target.matches('.tab[role=button]')){e.preventDefault();e.target.click()}
});
function setViewAs(g){
  if(g){S.saved={tabs:[...S.tabs],active:S.active,split:S.split,view:S.view,rtab:S.rtab,folder:S.folder};S.viewAs=g;S.room=group(g).room;S.view='room';S.rtab='files';S.folder=visibleFolders(S.room)[0]?.id}
  else{S.viewAs=null;Object.assign(S,S.saved||{});S.saved=null}
  resetViewers();if(g){S.tabs=[];S.active='main';S.split=null}
  S.sel.clear();S.cur=null;renderAll();
}
