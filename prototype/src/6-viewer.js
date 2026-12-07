/* ---------- document viewers ---------- */
const markLabel=s=>`${email(person(s.user))}  ·  ${codeFmt(s.code)}  ·  ${fmtD(s.at)} 2026 ${fmtT(s.at)} UTC`;
const DPR=Math.min(window.devicePixelRatio||1,2);
function viewerEl(id){
  if(VW.has(id))return VW.get(id).el;
  const f=file(id),v=(f.type==='pdf'?pdfViewer:f.type==='xlsx'?sheetViewer:imgViewer)(f);
  VW.set(id,v);return v.el;
}
function redrawMarks(){for(const v of VW.values())v.redraw()}
function protChip(f,s){
  const lv=myLevel(f),p=who();
  return`<button class="pill ${lv==='view'?'':'g'}" data-act="aboutView" data-f="${f.id}" title="What this means">${i(lv==='view'?'lock':'shield','s')}<span class="lb">${staff()?'Marked to you':LEVELS[lv]}</span></button>`;
}
ACT.aboutView=t=>{
  const f=file(t.dataset.f),s=mySess(f.id),lv=myLevel(f),p=who();
  modal(`<header><h2>About this view</h2></header><div class="mb">
    <p style="margin:0 0 10px">You are signed in as <b>${esc(p.n)}</b> (${esc(email(p))}). ${staff()?'Staff views are marked the same way as everyone else\'s.':`Your access to this document is <b>${LEVELS[lv].toLowerCase()}</b>.`}</p>
    <div class="chk">${i('check')}<span>Your email and the view code <span class="mono">${codeFmt(s.code)}</span> are printed across every page you see.<small>A second, fine dot pattern carries the same code. It repeats every 2 cm, so even a small crop identifies this view.</small></span></div>
    <div class="chk">${i('check')}<span>Surge can see which pages you open and for how long.<small>This is recorded when you open the document, and you are told here so there are no surprises.</small></span></div>
    <div class="chk">${i('check')}<span>${lv==='view'?'Downloading and printing are switched off for this document.':lv==='dl'?'You can download a copy. It is stamped with your name and code.':'You can download the original file.'}</span></div>
    <div class="chk">${i('check')}<span>Your place is saved. If the session locks after 15 minutes idle, you return to the same page.</span></div>
  </div><footer><span class="grow"></span><button class="btn dark" data-act="closeLayer">Got it</button></footer>`);
};
function dlButton(f){
  const lv=myLevel(f);
  if(lv==='view'||lv==='none'||lv==='up')return'';
  return`<button class="btn sm" data-act="download" data-f="${f.id}">${i('download')}<span class="lb">Download${lv==='orig'?'':' marked copy'}</span>${lv==='orig'?i('down','s'):''}</button>`;
}
ACT.download=t=>{
  const f=file(t.dataset.f),p=who(),s=mySess(f.id);
  const marked=()=>{logEv('download',p.id,`Downloaded marked copy of ${f.name}`,roomOf(f),NOW,{detail:'Copy stamped to '+p.n,code:s.code});toast(`Marked copy prepared: stamped to ${p.n}, code ${codeFmt(s.code)}. (Prototype: no file is produced.)`)};
  if(myLevel(f)==='orig')menu(t,[{label:'Marked copy, stamped to me',icon:'shield',fn:marked},{label:'Original file',icon:'download',hint:'Logged',fn:()=>{logEv('download',p.id,`Downloaded original of ${f.name}`,roomOf(f));toast('Original downloaded and logged. (Prototype: no file is produced.)')}}]);else marked();
};
ACT.reveal=()=>{S.reveal=!S.reveal;$$('[data-act=reveal]').forEach(b=>b.classList.toggle('on',S.reveal));redrawMarks()};
const revealBtn=()=>staff()?`<button class="btn sm ${S.reveal?'on':''}" data-act="reveal" title="Show the hidden tracing dots at full strength">${i('dotsq')}<span class="lb">Tracing dots</span></button>`:'';
const savePos=(()=>{let t;return()=>{clearTimeout(t);t=setTimeout(()=>store.set('pos',S.pos),400)}})();

function pdfViewer(f){
  const n=Math.max(1,f.pages),sess=mySess(f.id),saved=S.pos[f.id]?.p||1;
  const st={p:Math.min(saved,n),z:null,top:null,thumbs:true,side:true,first:true,hits:[],hi:-1};
  const el=h(`<div class="vw">
    <div class="vbar">
      <button class="btn sm ic ghost" data-k="thumbs" title="Page thumbnails" aria-label="Page thumbnails">${i('thumbs')}</button>
      <span class="ttl ell" title="${esc(f.name)}">${esc(f.name)}</span><span class="vsep"></span>
      <input class="pgin num" data-k="pg" value="${st.p}" aria-label="Page"><span class="mute num">of ${n}</span><span class="vsep"></span>
      <button class="btn sm ic ghost" data-k="zo" aria-label="Zoom out">${i('minus')}</button><button class="btn sm ghost num" data-k="zr" style="min-width:52px;justify-content:center" title="Fit width">100%</button><button class="btn sm ic ghost" data-k="zi" aria-label="Zoom in">${i('plus')}</button><span class="vsep"></span>
      <label class="find" style="height:28px">${i('search')}<input data-k="q" placeholder="Find in document"></label><span class="mute num" data-k="hc"></span>
      <span class="grow"></span>${revealBtn()}${protChip(f,sess)}${dlButton(f)}
      <button class="btn sm ic ghost" data-k="side" title="Side panel" aria-label="Side panel">${i('panel')}</button>
    </div>
    <div class="vbody"><div class="thumbs"></div><div class="pages" style="position:relative" tabindex="0"></div><div class="vside"></div></div>
    <div class="vfoot"><span data-k="fp"></span><span class="grow"></span><span class="mono">${esc(email(who()))} · view ${codeFmt(sess.code)}</span></div>
  </div>`);
  const pages=$('.pages',el),thumbs=$('.thumbs',el),side=$('.vside',el),K=k=>$(`[data-k=${k}]`,el);
  const wraps=[],cvs=[],others=sessFor(f.id).filter(s=>s!==sess);
  const tot=p=>others.reduce((a,s)=>a+(s.pages[p]||0),0),mx=Math.max(1,...[...Array(n)].map((_,k)=>tot(k+1)));
  for(let p=1;p<=n;p++){
    const w=h('<div class="pgw"></div>'),pg=pageEl(f,p),cv=h('<canvas class="wm"></canvas>');
    pg.append(cv);w.append(pg);pages.append(w);wraps.push(w);cvs.push(cv);
    const tb=h(`<button class="thb" data-p="${p}"><div class="tw"></div>${p}</button>`);
    $('.tw',tb).append(miniPage(f,p,98));
    if(staff()&&tot(p))$('.tw',tb).append(h(`<span class="heat" style="width:${Math.round(tot(p)/mx*100)}%" title="Others spent ${dur(tot(p))} here"></span>`));
    tb.onclick=()=>go(p,true);thumbs.append(tb);
  }
  const draw=k=>drawMark(cvs[k],816,1056,{code:sess.code,label:markLabel(sess),reveal:S.reveal,blend:true,scale:DPR});
  const io=new IntersectionObserver(es=>{for(const e of es){const k=wraps.indexOf(e.target);if(e.isIntersecting){if(!cvs[k].dataset.on){draw(k);cvs[k].dataset.on=1}}else if(cvs[k].dataset.on){cvs[k].width=cvs[k].height=0;delete cvs[k].dataset.on}}},{root:pages,rootMargin:'900px 0px'});
  function zoom(){const z=st.z??Math.max(.35,Math.min(1.6,(pages.clientWidth-48)/816));el.style.setProperty('--z',z);K('zr').textContent=Math.round(z*100)+'%';K('zr').classList.toggle('on',st.z==null);return z}
  function go(p,smooth){p=Math.max(1,Math.min(n,p));pages.scrollTo({top:wraps[p-1].offsetTop-12,behavior:smooth?'smooth':'instant'});if(!smooth)setPage(p)}
  function setPage(p){
    st.p=p;K('pg').value=p;S.pos[f.id]={p,t:Date.now()};savePos();
    $$('.thb',thumbs).forEach(b=>b.classList.toggle('on',+b.dataset.p===p));
    const on=$('.thb.on',thumbs);if(on&&st.thumbs)on.scrollIntoView({block:'nearest'});
    K('fp').textContent=`Page ${p} of ${n} · ${pageTitle(f,p)}`;renderSide();
  }
  function renderSide(){
    const p=st.p,readers=sessFor(f.id).filter(s=>s.pages[p]).reduce((m,s)=>{m[s.user]=(m[s.user]||0)+s.pages[p];return m},{});
    const rows=Object.entries(readers).sort((a,b)=>b[1]-a[1]);
    side.innerHTML=(staff()?`<div class="sec" style="border:0;margin:0;padding-top:0"><h4>Page ${p}: who read it</h4>${rows.map(([u,s])=>{const q=person(u);return`<div class="who">${av(q,'sm')}<span class="t"><span class="ell" style="display:block">${u===who().id?'You':esc(q.n)}</span><small>${esc(ORG[q.org].name)}</small></span><span class="mute num" ${u===who().id?'data-me':''}>${dur(s)}</span></div>`}).join('')||'<div class="mute">Nobody has opened this page yet.</div>'}</div>
      <div class="sec"><h4>Time on each page, outside people</h4><div class="hbars">${[...Array(n)].map((_,k)=>`<button class="${k+1===p?'on':''}" data-p="${k+1}" style="height:${Math.max(3,tot(k+1)/mx*100)}%" title="Page ${k+1}: ${dur(tot(k+1))}" aria-label="Page ${k+1}"></button>`).join('')}</div><div class="faint" style="font-size:12px;display:flex;justify-content:space-between"><span>1</span><span>${n}</span></div></div>`:'')+
      `<div class="sec" ${staff()?'':'style="border:0;margin:0;padding-top:0"'}><h4>Contents</h4>${[...Array(n)].map((_,k)=>`<button class="fold ${k+1===p?'on':''}" data-p="${k+1}" style="height:28px"><span class="faint num" style="width:18px">${k+1}</span><span class="ell">${esc(pageTitle(f,k+1))}</span></button>`).join('')}</div>`+
      (staff()?'':`<div class="sec"><div class="note">${i('lock','s')} ${myLevel(f)==='view'?'View only.':'You can download a marked copy.'} Your email and code <span class="mono">${codeFmt(sess.code)}</span> are on every page. <button class="link" data-act="aboutView" data-f="${f.id}">What this means</button></div></div>`);
    $$('[data-p]',side).forEach(b=>b.onclick=()=>go(+b.dataset.p,true));
  }
  let raf=0;
  pages.addEventListener('scroll',()=>{st.top=pages.scrollTop;if(raf)return;raf=requestAnimationFrame(()=>{raf=0;const mid=pages.scrollTop+pages.clientHeight*0.4;let p=1;for(let k=0;k<n;k++)if(wraps[k].offsetTop<=mid)p=k+1;if(p!==st.p)setPage(p)})});
  pages.addEventListener('keydown',e=>{if(e.key==='ArrowRight'||e.key==='PageDown'){e.preventDefault();go(st.p+1,true)}if(e.key==='ArrowLeft'||e.key==='PageUp'){e.preventDefault();go(st.p-1,true)}});
  K('pg').onchange=()=>go(+K('pg').value||st.p,true);K('pg').onfocus=()=>K('pg').select();
  const step=d=>{const z=zoom();st.z=Math.max(.35,Math.min(2,Math.round((z+d)*10)/10));const p=st.p;zoom();go(p)};
  K('zi').onclick=()=>step(.1);K('zo').onclick=()=>step(-.1);K('zr').onclick=()=>{st.z=null;const p=st.p;zoom();go(p)};
  K('thumbs').onclick=()=>{st.thumbs=!st.thumbs;thumbs.hidden=!st.thumbs;const p=st.p;zoom();go(p)};
  K('side').onclick=()=>{st.side=!st.side;side.hidden=!st.side;const p=st.p;zoom();go(p)};
  function find(q){
    $$('mark',pages).forEach(m=>m.replaceWith(document.createTextNode(m.textContent)));pages.normalize();st.hits=[];st.hi=-1;
    if(q.length>=2){const re=new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'gi');
      for(const w of wraps){const tw=document.createTreeWalker($('.pgc,.cover',w),NodeFilter.SHOW_TEXT),nodes=[];while(tw.nextNode())nodes.push(tw.currentNode);
        for(const nd of nodes){if(!re.test(nd.data))continue;re.lastIndex=0;const fr=document.createDocumentFragment();let last=0,m;while((m=re.exec(nd.data))){fr.append(nd.data.slice(last,m.index));const mk=document.createElement('mark');mk.textContent=m[0];fr.append(mk);last=m.index+m[0].length}fr.append(nd.data.slice(last));nd.replaceWith(fr)}}
      st.hits=$$('mark',pages)}
    K('hc').textContent=q.length<2?'':st.hits.length?'':'No matches';if(st.hits.length)hit(0);
  }
  function hit(k){st.hits[st.hi]?.classList.remove('cur');st.hi=(k+st.hits.length)%st.hits.length;const m=st.hits[st.hi];m.classList.add('cur');K('hc').textContent=`${st.hi+1} of ${st.hits.length}`;pages.scrollTo({top:pages.scrollTop+m.getBoundingClientRect().top-pages.getBoundingClientRect().top-pages.clientHeight/3,behavior:'smooth'})}
  let ft;K('q').oninput=()=>{clearTimeout(ft);ft=setTimeout(()=>find(K('q').value.trim()),160)};
  K('q').onkeydown=e=>{if(e.key==='Enter'&&st.hits.length)hit(st.hi+(e.shiftKey?-1:1))};
  const tick=setInterval(()=>{if(!el.isConnected||document.hidden||!$('#lock').hidden)return;sess.pages[st.p]=(sess.pages[st.p]||0)+1;const me=$('[data-me]',side);if(me)me.textContent=dur(sess.pages[st.p]);else if(staff()&&sess.pages[st.p]===1)renderSide()},1000);
  const ro=new ResizeObserver(()=>{if(el.isConnected&&st.z==null)zoom()});ro.observe(pages);
  return{el,redraw(){cvs.forEach((c,k)=>c.dataset.on&&draw(k))},destroy(){clearInterval(tick);io.disconnect();ro.disconnect()},
    shown(){zoom();if(st.first){st.first=false;go(st.p);setPage(st.p);wraps.forEach(w=>io.observe(w));if(st.p>1)K('fp').textContent=`Resumed on page ${st.p}, where you stopped · ${pageTitle(f,st.p)}`}else if(st.top!=null)pages.scrollTop=st.top}};
}

function sheetViewer(f){
  const sheets=sheetsOf(f),sess=mySess(f.id);let cur=0;
  const el=h(`<div class="vw"><div class="vbar"><span class="fic xlsx">${i('xlsx')}</span><span class="ttl ell">${esc(f.name)}</span><span class="vsep"></span><label class="find" style="height:28px">${i('search')}<input data-k="q" placeholder="Find in sheet"></label><span class="mute num" data-k="hc"></span><span class="grow"></span>${revealBtn()}${protChip(f,sess)}${dlButton(f)}</div>
    <div class="fbar"><span class="ref mono" data-k="ref">A1</span><span class="vsep"></span><span class="grow ell" data-k="val"></span><span class="faint">Values only. Formulas, macros and hidden sheets are never sent to the browser.</span></div>
    <div class="vbody"><div class="gridw"><div class="gridi"></div></div></div>
    <div class="sheets"></div>
    <div class="vfoot"><span data-k="fp"></span><span class="grow"></span><span class="mono">${esc(email(who()))} · view ${codeFmt(sess.code)}</span></div></div>`);
  const gi=$('.gridi',el),K=k=>$(`[data-k=${k}]`,el),cv=h('<canvas class="wm"></canvas>');
  function draw(){const t=$('table',gi);if(!t||!el.isConnected)return;const w=Math.min(3200,Math.max(t.offsetWidth,gi.parentElement.clientWidth)),hh=Math.min(3200,Math.max(t.offsetHeight,gi.parentElement.clientHeight));drawMark(cv,w,hh,{code:sess.code,label:markLabel(sess),reveal:S.reveal,blend:true,scale:1})}
  function render(){
    const s=sheets[cur],nc=Math.max(...s.rows.map(r=>r.length));
    gi.innerHTML=`<table class="grid"><thead><tr><th class="rn"></th>${[...Array(nc)].map((_,c)=>`<th>${String.fromCharCode(65+c)}</th>`).join('')}</tr></thead><tbody>${s.rows.map((r,ri)=>`<tr><td class="rn">${ri+1}</td>${[...Array(nc)].map((_,c)=>`<td class="${c===0?'l':''} ${s.head.includes(ri)||ri===0?'hd':''} ${s.bold.includes(ri)?'b':''}" data-r="${ri}" data-c="${c}">${esc(r[c]??'')}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
    gi.append(cv);
    $('.sheets',el).innerHTML=sheets.map((x,k)=>`<button class="${k===cur?'on':''}" data-s="${k}">${esc(x.name)}</button>`).join('');
    $$('.sheets button',el).forEach(b=>b.onclick=()=>{cur=+b.dataset.s;render()});
    K('fp').textContent=`${s.name} · ${s.rows.length} rows, ${nc} columns`;sel(0,0);requestAnimationFrame(draw);
    sess.pages[cur+1]=sess.pages[cur+1]||1;
  }
  function sel(r,c){$$('td.on',gi).forEach(t=>t.classList.remove('on'));const td=$(`td[data-r="${r}"][data-c="${c}"]`,gi);if(!td)return;td.classList.add('on');K('ref').textContent=String.fromCharCode(65+c)+(r+1);K('val').textContent=td.textContent}
  gi.addEventListener('click',e=>{const td=e.target.closest('td[data-r]');if(td)sel(+td.dataset.r,+td.dataset.c)});
  K('q').oninput=()=>{const q=K('q').value.trim().toLowerCase();let nhit=0;$$('td[data-r]',gi).forEach(td=>{const t=td.textContent;if(q.length>=2&&t.toLowerCase().includes(q)){nhit++;const k=t.toLowerCase().indexOf(q);td.innerHTML=esc(t.slice(0,k))+'<mark>'+esc(t.slice(k,k+q.length))+'</mark>'+esc(t.slice(k+q.length))}else if(td.firstElementChild)td.textContent=t});K('hc').textContent=q.length<2?'':nhit?nhit+' cells':'No matches'};
  render();
  const tick=setInterval(()=>{if(el.isConnected&&!document.hidden)sess.pages[cur+1]=(sess.pages[cur+1]||0)+1},1000);
  S.pos[f.id]={p:1,t:Date.now()};savePos();
  return{el,redraw:draw,destroy(){clearInterval(tick)},shown(){requestAnimationFrame(draw)}};
}

function imgViewer(f){
  const sess=mySess(f.id);
  const el=h(`<div class="vw"><div class="vbar"><span class="fic img">${i('img')}</span><span class="ttl ell">${esc(f.name)}</span><span class="grow"></span>${revealBtn()}${protChip(f,sess)}${dlButton(f)}</div>
    <div class="vbody"><div class="imgw"><div class="imgc">${f.id==='org'?ORGSVG:`<div style="width:760px;height:420px;display:grid;place-items:center;color:#6b7280">Image preview is rendered on the server in the real build.</div>`}<canvas class="wm"></canvas></div></div></div>
    <div class="vfoot"><span>Image · 760 × 420</span><span class="grow"></span><span class="mono">${esc(email(who()))} · view ${codeFmt(sess.code)}</span></div></div>`);
  const cv=$('canvas',el),draw=()=>drawMark(cv,760,420,{code:sess.code,label:markLabel(sess),reveal:S.reveal,blend:true,scale:DPR});
  draw();sess.pages[1]=sess.pages[1]||1;S.pos[f.id]={p:1,t:Date.now()};savePos();
  return{el,redraw:draw,destroy(){},shown(){}};
}
