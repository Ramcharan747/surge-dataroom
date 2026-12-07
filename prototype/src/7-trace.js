/* ---------- trace a leak ---------- */
const TR={who:'jane',page:8,mode:'shot',rect:{x:76,y:196,w:664,h:236},text:'',manual:''};
const TZ=0.62;
const PRESETS=[['Whole page',{x:0,y:0,w:816,h:1056}],['Quarter page',{x:408,y:100,w:408,h:528}],['One table',{x:76,y:196,w:664,h:236}],['Few lines',{x:150,y:330,w:330,h:96}],['Stamp size',{x:300,y:360,w:120,h:84}],['Too small',{x:300,y:360,w:56,h:40}]];
const leakSess=u=>sessFor('cim').filter(s=>s.user===u).sort((a,b)=>b.at-a.at)[0];
function renderTrace(el){
  const f=file('cim'),users=[...new Set(sessFor('cim').map(s=>s.user))];
  if(!users.includes(TR.who))TR.who=users[0];
  el.append(h(`<div class="trace">
    <div class="trl">
      <h1 style="font-size:19px;font-weight:650;letter-spacing:-.02em;margin:0 0 2px">Trace a leak</h1>
      <div class="mute" style="max-width:720px">In the real tool you upload the leaked image or paste the leaked text. Here you make the leak yourself, so you can test how small a piece still names the person. The reader on the right is given only the pixels inside your selection.</div>
      <div class="trc">
        <label>Leaked by<select class="inp" id="trw">${users.map(u=>`<option value="${u}" ${u===TR.who?'selected':''}>${esc(person(u).n)}${u==='me'?' (you)':''}</option>`).join('')}</select></label>
        <label>Page<select class="inp" id="trp">${[...Array(f.pages)].map((_,k)=>`<option value="${k+1}" ${k+1===TR.page?'selected':''}>${k+1}. ${esc(pageTitle(f,k+1))}</option>`).join('')}</select></label>
        <label>How it was leaked<div class="seg">${[['shot','Screenshot or forward'],['clean','Visible mark erased with AI'],['redrawn','Redrawn or retyped']].map(m=>`<button class="${TR.mode===m[0]?'on':''}" data-act="trMode" data-m="${m[0]}">${m[1]}</button>`).join('')}</div></label>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px;align-items:center"><span class="mute">Drag on the page to crop, or pick:</span>${PRESETS.map((p,k)=>`<button class="btn sm" data-act="trPreset" data-k="${k}">${p[0]}</button>`).join('')}</div>
      <div class="tpw" id="tpw" style="width:${Math.round(816*TZ)}px;height:${Math.round(1056*TZ)}px"></div>
    </div>
    <div class="trr" id="trr"></div>
  </div>`));
  const wrap=$('#tpw',el),pg=pageEl(f,TR.page);
  pg.style.cssText=`transform:scale(${TZ});transform-origin:0 0;position:absolute;left:0;top:0`+(TR.mode==='redrawn'?';font-family:Georgia,serif;letter-spacing:.01em':'');
  if(TR.mode!=='redrawn'){const cv=h('<canvas class="wm"></canvas>'),s=leakSess(TR.who);pg.append(cv);drawMark(cv,816,1056,{code:s.code,label:markLabel(s),text:TR.mode==='shot',blend:true,scale:DPR})}
  const selr=h('<div class="selr"></div>');wrap.append(pg,selr);
  const place=()=>{const r=TR.rect;selr.style.cssText=`left:${r.x*TZ}px;top:${r.y*TZ}px;width:${r.w*TZ}px;height:${r.h*TZ}px`};place();
  let d=null;
  wrap.onmousedown=e=>{const b=wrap.getBoundingClientRect();d={x:(e.clientX-b.left)/TZ,y:(e.clientY-b.top)/TZ,b};e.preventDefault()};
  const mv=e=>{if(!d||!wrap.isConnected)return;const x=Math.max(0,Math.min(816,(e.clientX-d.b.left)/TZ)),y=Math.max(0,Math.min(1056,(e.clientY-d.b.top)/TZ));TR.rect={x:Math.round(Math.min(d.x,x)),y:Math.round(Math.min(d.y,y)),w:Math.round(Math.abs(x-d.x)),h:Math.round(Math.abs(y-d.y))};place()};
  const up=()=>{if(!d)return;d=null;if(TR.rect.w<4||TR.rect.h<4)TR.rect={...PRESETS[2][1]};place();showTrace()};
  window.addEventListener('mousemove',mv);window.addEventListener('mouseup',up);
  $('#trw',el).onchange=e=>{TR.who=e.target.value;refreshMain()};
  $('#trp',el).onchange=e=>{TR.page=+e.target.value;TR.text='';refreshMain()};
  showTrace();
}
ACT.trMode=t=>{TR.mode=t.dataset.m;refreshMain()};
ACT.trPreset=t=>{TR.rect={...PRESETS[+t.dataset.k][1]};refreshMain()};
function cropPixels(reveal){
  const s=leakSess(TR.who),off=document.createElement('canvas'),r=TR.rect;
  if(TR.mode==='redrawn'){off.width=816;off.height=1056}else drawMark(off,816,1056,{code:s.code,label:markLabel(s),text:TR.mode==='shot',scale:1,reveal});
  return{off,img:off.getContext('2d').getImageData(r.x,r.y,Math.max(1,r.w),Math.max(1,r.h))};
}
function suspectCard(s,sure){
  const p=person(s.user),g=group(p.g),paused=S.paused.has(p.id);
  return`<div class="verdict">${av(p)}<div class="grow"><b>${esc(p.n)}</b><span class="mute">${esc(ORG[p.org].name)}${g?' · '+esc(g.name):''}</span></div>${sure?'<span class="pill g"><i></i>Confirmed</span>':''}</div>
  <dl class="kv"><dt>Email</dt><dd class="ell">${esc(email(p))}</dd><dt>View code</dt><dd class="mono">${codeFmt(s.code)}</dd><dt>Opened</dt><dd>${fmtDT(s.at)}</dd><dt>From</dt><dd>${esc(s.ip)} · ${esc(s.dev)}</dd><dt>That session</dt><dd>${Object.keys(s.pages).length} pages, ${dur(secs(s))}</dd></dl>
  ${p.id!=='me'?`<div style="display:flex;gap:8px;margin-top:12px">${paused?'<span class="pill r"><i></i>Access paused</span>':`<button class="btn sm danger" data-act="trPause" data-p="${p.id}">${i('pause')}Pause access now</button>`}<button class="btn sm" data-act="trActivity" data-p="${p.id}">${i('activity')}Their activity</button></div>`:''}`;
}
ACT.trPause=t=>{pauseP(t.dataset.p,true)};
ACT.trActivity=t=>{S.view='room';S.room='willow';S.rtab='activity';S.actf='p:'+t.dataset.p;renderAll()};
function showTrace(){
  const out=$('#trr');if(!out)return;
  const r=TR.rect,{img}=cropPixels(false),res=decodeMark(img),f=file('cim');
  const pct=(r.w*r.h/(816*1056)*100),cm=v=>(v/96*2.54).toFixed(1);
  let html=`<div class="res"><h3>${i('scan')}What the reader received</h3><canvas class="cropv" id="cropv"></canvas>
    <div class="mute" style="margin-top:8px">${r.w} × ${r.h} px, about ${cm(r.w)} × ${cm(r.h)} cm on paper. ${pct<1?pct.toFixed(2):pct.toFixed(1)}% of the page.${TR.mode==='redrawn'?'':' Shown with the clean page subtracted, so only the mark is left.'}</div></div>`;
  if(res.ok){
    const s=SESS.find(x=>x.code===res.code);
    html+=`<div class="res"><h3>${i('shield')}Result</h3>${s?suspectCard(s,true):`<div class="note r">Code ${codeFmt(res.code)} is valid but not in the log.</div>`}</div>
    <div class="res"><h3>${i('dotsq')}Evidence</h3><div style="display:flex;gap:14px;align-items:flex-start"><div class="tile">${res.tile.flatMap((row,rr)=>row.map((v,c)=>{const sync=rr===0||c===0,guard=rr===9||c===9,k=(rr-1)*8+(c-1);return`<i class="${!v?'':sync?'sy':guard?'gd':k>=40?'ck':'o'}"></i>`})).join('')}</div>
      <div class="grow"><div class="chk">${i('check')}<span>${res.cells.toLocaleString()} dot positions read, ${res.copies} full ${res.copies===1?'copy':'copies'} of the code</span></div><div class="chk">${i('check')}<span>${(res.agree*100).toFixed(1)}% of repeated dots agree</span></div><div class="chk">${i('check')}<span>24 check bits match, so this is not a guess</span></div></div></div>
      <div class="faint" style="font-size:12px;margin-top:10px">Black: alignment row and column. Blue: the 40 bit view code. Purple: check bits.${TR.mode==='clean'?' The visible line was erased and the dots were enough.':''}</div></div>`;
  }else if(TR.mode==='redrawn'){
    html+=`<div class="res"><h3>${i('alert')}No mark survived</h3><div class="mute">When a page is redrawn by an AI tool or retyped, every pixel is new. No watermark from any product survives that. What is left is the content itself and the page log.</div>
      <label class="fld" style="margin-top:12px"><span>Leaked text</span><textarea class="inp" id="trt" style="height:86px;padding:8px 10px;resize:vertical">${esc(TR.text||pageText(f,TR.page).split(/(?<=\.)\s+/).slice(1,3).join(' ').slice(0,260))}</textarea></label>
      <button class="btn sm dark" data-act="trMatch">Match against every document</button></div><div id="trm"></div>`;
  }else{
    const why=res.err==='small'?`This piece is smaller than one copy of the code. A copy needs 70 × 70 px, about 1.9 × 1.9 cm.`:res.err==='nomark'?'No dots were found in this piece.':'The dots could not be aligned into a full code.';
    html+=`<div class="res"><h3>${i('alert')}Hidden code not readable</h3><div class="mute">${why}</div>
      <label class="fld" style="margin-top:12px"><span>${TR.mode==='shot'?'If you can read the printed code on the leak, type it':'Type a code if one is visible anywhere on the leak'}</span><input class="inp mono" id="trc" placeholder="XXXX-XXXX" value="${esc(TR.manual)}" maxlength="9"></label><div id="trm"></div></div>`;
  }
  html+=`<div class="res"><h3>What this can and cannot catch</h3><table class="lim" style="width:100%;border-collapse:collapse"><tr><th>Kind of leak</th><th>Outcome</th></tr>
    <tr><td>Screenshot, forwarded page, print to PDF</td><td class="y">Named</td></tr><tr><td>Crop down to about 2 × 2 cm</td><td class="y">Named</td></tr><tr><td>Visible line erased with an AI tool</td><td class="y">Named, from the dots</td></tr>
    <tr><td>Phone photo of the screen</td><td class="m">Must be tested</td></tr><tr><td>Redrawn by AI, or retyped</td><td class="n">Not provable</td></tr></table>
    <div class="faint" style="font-size:12px;margin-top:8px">Phone photos add blur, angle and screen pattern. The production reader first lines the photo up with our clean page; that step is not built in this prototype, so it is not claimed here. For redrawn or retyped leaks the page log narrows it to the people who opened that page.</div></div>`;
  out.innerHTML=html;
  const cv=$('#cropv',out),{off}=cropPixels(true),k=Math.min(4,Math.max(1,Math.floor(370/Math.max(1,r.w)))),x=cv.getContext('2d');
  const sw=Math.min(r.w,370),sh=Math.min(r.h,Math.round(260/k));
  cv.width=sw*k;cv.height=sh*k;x.imageSmoothingEnabled=false;x.fillStyle='#fff';x.fillRect(0,0,cv.width,cv.height);
  if(TR.mode==='redrawn'){x.fillStyle='#9aa1b1';x.font='12px sans-serif';x.fillText('Nothing left after subtracting: no mark in this image',10,22)}else x.drawImage(off,r.x,r.y,sw,sh,0,0,sw*k,sh*k);
  const tc=$('#trc',out);if(tc){const look=()=>{TR.manual=tc.value;const c=tc.value.toUpperCase().replace(/[^0-9A-Z]/g,''),s=c.length===8&&SESS.find(z=>z.code===c);$('#trm',out).innerHTML=s?suspectCard(s,true):c.length===8?'<div class="note r">No view with that code. Check for a misread character.</div>':''};tc.oninput=look;look()}
}
ACT.trMatch=()=>{
  const q=$('#trt').value;TR.text=q;
  const tok=t=>t.toLowerCase().match(/[a-z0-9.%$]{3,}/g)||[],qt=[...new Set(tok(q))];
  if(qt.length<4){$('#trm').innerHTML='<div class="note a">Paste at least a sentence so the match is meaningful.</div>';return}
  let best=null;
  for(const f of FILES.filter(x=>x.type==='pdf'&&x.pages))for(let p=1;p<=f.pages;p++){const set=new Set(tok(pageText(f,p))),hit=qt.filter(w=>set.has(w)).length;if(!best||hit>best.hit)best={f,p,hit}}
  if(best.hit/qt.length<0.5){$('#trm').innerHTML='<div class="res"><div class="note a">No page in any room matches this text closely enough.</div></div>';return}
  const rows=Object.values(sessFor(best.f.id).filter(s=>s.pages[best.p]&&s.user!=='me').reduce((m,s)=>{const e=m[s.user]||(m[s.user]={u:s.user,t:0,n:0,last:s.at});e.t+=s.pages[best.p];e.n++;if(s.at>e.last)e.last=s.at;return m},{})).sort((a,b)=>b.t-a.t);
  $('#trm').innerHTML=`<div class="res"><h3>${i('file')}Matched to a page</h3><div><b style="font-weight:600">${esc(best.f.name)}</b>, page ${best.p} (${esc(pageTitle(best.f,best.p))})</div><div class="mute">${best.hit} of ${qt.length} distinct words found on that page.</div></div>
    <div class="res"><h3>${i('users')}${rows.length} outside ${rows.length===1?'person has':'people have'} opened that page</h3>${rows.map(e=>{const p=person(e.u);return`<div class="who">${av(p,'sm')}<span class="t"><span class="ell" style="display:block">${esc(p.n)}</span><small>${esc(ORG[p.org].name)} · ${e.n} ${e.n===1?'visit':'visits'} · last ${ago(e.last)}</small></span><span class="num mute">${dur(e.t)}</span></div>`}).join('')||'<div class="mute">Nobody outside Surge has opened it.</div>'}
    <div class="note a" style="margin-top:10px">This narrows it. It is not proof on its own: anyone on this list could have retyped it.</div></div>`;
};
