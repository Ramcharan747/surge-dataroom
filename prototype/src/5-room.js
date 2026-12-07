/* ---------- home ---------- */
function renderHome(el){
  const recent=Object.entries(S.pos).filter(([id])=>file(id)&&(staff()||canSee(file(id),S.viewAs))).sort((a,b)=>b[1].t-a[1].t).slice(0,3);
  const cont=recent.length?recent.map(([id,p])=>[id,p.p]):visibleFolders(S.room).flatMap(f=>visibleFiles(f.id)).slice(0,3).map(f=>[f.id,1]);
  const att=[];
  if(staff()){
    const rv=FILES.filter(f=>f.status==='review');if(rv.length)att.push(['inbox','b',`${rv.length} uploaded files are waiting for your review`,'Project Willow, Seller uploads','inbox']);
    const bl=FILES.filter(f=>f.status==='blocked');if(bl.length)att.push(['alert','r',`${bl.length} upload was blocked`,bl[0].name+': '+bl[0].reason,bl[0].folder]);
    const un=FILES.filter(f=>f.status==='unpub');if(un.length)att.push(['eyeoff','a',`${un.length} files are unpublished`,'Nobody outside Surge can see them yet','fin']);
    if(!S.paused.has('marcus'))att.push(['activity','r','Marcus Bell read 12 pages in 36 seconds','Northgate Capital, 3 h ago. Review in Activity','@activity']);
    att.push(['clock','a','Lender access expires in 30 days','3 people in Project Willow','@access']);
  }
  el.append(h(`<div class="pagew narrow"><div>
    <h1 style="font-size:19px;font-weight:650;letter-spacing:-.02em;margin:0 0 2px">Home</h1>
    <div class="mute">${fmtD(NOW)} 2026. ${staff()?'3 rooms, '+PEOPLE.filter(p=>p.st==='active').length+' outside people with access.':'You have access to '+esc(ROOMS[S.room].name)+'.'}</div>
    <h2 class="sh">Continue where you left off</h2>
    <div class="hgrid" id="cont"></div>
    ${att.length?`<h2 class="sh">Needs attention</h2><div class="card">${att.map(a=>`<button class="att" data-act="attn" data-to="${a[4]}"><span class="dotc pill ${a[1]}" style="padding:0">${i(a[0])}</span><span class="grow"><b style="font-weight:600;display:block">${esc(a[2])}</b><span class="mute">${esc(a[3])}</span></span>${i('chev')}</button>`).join('')}</div>`:''}
    <h2 class="sh">Recent activity</h2>
    <div class="card"><table class="dt"><tbody>${EVENTS.filter(e=>staff()||e.who===who().id).slice(0,6).map(evRow).join('')}</tbody></table></div>
  </div></div>`));
  const c=$('#cont',el);
  for(const [id,p] of cont){const f=file(id);if(!f)continue;const n=Math.max(1,f.pages);
    const b=h(`<button class="cont" data-act="open" data-f="${id}"><span class="th"></span><span class="grow"><b class="ell">${esc(f.name)}</b><span class="mute">${esc(ROOMS[roomOf(f)].name)} · ${f.type==='pdf'?`page ${p} of ${n}`:f.type==='xlsx'?'spreadsheet':'image'}</span><span class="pr"><i style="width:${Math.round(p/n*100)}%"></i></span></span></button>`);
    $('.th',b).append(f.type==='pdf'?miniPage(f,Math.min(p,n),54):h(`<span class="fic ${f.type}">${i(f.type)}</span>`));c.append(b)}
}
ACT.attn=t=>{const to=t.dataset.to;S.view='room';S.room='willow';S.active='main';if(to[0]==='@'){S.rtab=to.slice(1)}else{S.rtab='files';S.folder=to}S.sel.clear();renderAll()};
ACT.open=(t,e)=>openDoc(t.dataset.f,e&&(e.altKey));
const evIcon={view:'eye',download:'download',upload:'upload',access:'shield',alert:'alert'};
function evRow(e){const p=person(e.who);return`<tr><td style="width:150px" class="mute num">${fmtD(e.at)}, ${fmtT(e.at)}</td><td style="width:210px"><span class="who">${av(p,'sm')}<span class="t"><span class="ell">${esc(p.n)}</span></span></span></td><td><span style="display:flex;gap:8px;align-items:center" class="${e.type==='alert'?'n':''}">${i(evIcon[e.type]||'activity')}<span class="grow ell">${esc(e.text)}</span></span></td><td class="mute ell" style="width:30%">${esc(e.detail||'')}${e.code?` <span class="mono faint">${codeFmt(e.code)}</span>`:''}</td></tr>`}

/* ---------- room ---------- */
function renderRoom(el){
  const r=ROOMS[S.room],reqN=REQS.filter(q=>q.room===S.room&&q.status!=='accepted').length;
  const tabs=staff()?[['files','Files'],['access','Access'],['requests','Requests',reqN],['activity','Activity']]:[['files','Files']];
  el.append(h(`<div class="rh"><h1>${esc(r.name)}</h1><span class="pill ${r.kind==='Investor room'?'':'g'}">${r.kind==='Investor room'?'':'<i></i>'}${esc(r.stage)}</span><span class="sub ell grow">${esc(r.sub)}</span>
    ${staff()&&r.portal?`<span class="portal" title="This room only sends events to the deal record in the Surge portal. It cannot read anything from the portal.">${i('link','s')}Deal ${r.portal} · sends events only</span>`:''}
    ${staff()?`<button class="btn" data-act="viewAsMenu">${i('eye')}View as${i('down','s')}</button><button class="btn dark" data-act="share">${i('userplus')}Invite people</button>`:''}</div>`));
  el.append(h(`<div class="rtabs">${tabs.map(t=>`<button class="${S.rtab===t[0]?'on':''}" data-act="rtab" data-t="${t[0]}">${t[1]}${t[2]?`<span class="n">${t[2]}</span>`:''}</button>`).join('')}</div>`));
  const body=h('<div class="rbody"></div>');el.append(body);
  ({files:renderFiles,access:renderAccess,requests:renderRequests,activity:renderActivity}[S.rtab]||renderFiles)(body);
}
ACT.rtab=t=>{S.rtab=t.dataset.t;refreshMain()};
ACT.viewAsMenu=t=>menu(t,[{head:'See this room as'},...GROUPS.filter(g=>g.room===S.room).map(g=>({label:g.name,hint:members(g.id).length+' people',icon:'eye',fn:()=>setViewAs(g.id)}))]);

/* ---------- files tab ---------- */
function sortedFiles(){
  let fs=visibleFiles(S.folder);
  if(S.filt)fs=fs.filter(f=>f.name.toLowerCase().includes(S.filt.toLowerCase()));
  if(S.newOnly)fs=fs.filter(f=>f.isnew);
  const {k,d}=S.sort,key={idx:f=>filesIn(f.folder).indexOf(f),name:f=>f.name.toLowerCase(),mod:f=>f.mod,views:f=>-engagement(f.id).length,status:f=>f.status}[k];
  return [...fs].sort((a,b)=>(key(a)>key(b)?1:key(a)<key(b)?-1:0)*d);
}
function renderFiles(body){
  const fo=folder(S.folder),folders=visibleFolders(S.room),fs=fo?sortedFiles():[],lv=fo&&!staff()?level(fo.id,S.viewAs):null;
  const tree=h(`<div class="tree">${folders.map(f=>{const n=visibleFiles(f.id).length,internal=staff()&&!GROUPS.some(g=>g.room===S.room&&level(f.id,g.id)!=='none');
    return`<button class="fold ${f.id===S.folder?'on':''}" data-act="folder" data-f="${f.id}">${i(f.inbox?'inbox':'folder')}<span class="ell">${esc(f.name)}</span><span class="c">${internal?`<span title="No outside group can see this folder">${i('eyeoff','s')}</span>`:''}${n}</span></button>`}).join('')}
    ${staff()?`<button class="fold faint" data-act="newFolder">${i('plus')}New folder</button>`:''}</div>`);
  const th=(k,l,w,c='')=>`<th class="s ${c}" data-act="sort" data-k="${k}" ${w?`style="width:${w}px"`:''}>${l}${S.sort.k===k?(S.sort.d>0?' ↑':' ↓'):''}</th>`;
  const list=h(`<div class="list">
    <div class="ltools"><div class="crumb"><span class="ell">${esc(ROOMS[S.room].name)}</span>${i('chev','s')}<b class="ell">${esc(fo?fo.name:'')}</b>${lv?`<span class="pill">${LEVELS[lv]}</span>`:''}</div><span class="grow"></span>
      ${!staff()?`<button class="btn sm ${S.newOnly?'on':''}" data-act="newOnly">New since your last visit</button>`:''}
      <label class="find">${i('search')}<input id="filt" placeholder="Filter this folder" value="${esc(S.filt)}"></label>
      ${staff()?`<button class="btn" data-act="upload">${i('upload')}Upload</button><button class="btn ic ${S.insp?'on':''}" data-act="toggleInsp" title="Details panel" aria-label="Details panel">${i('panel')}</button>`:lv==='up'?`<button class="btn dark" data-act="upload">${i('upload')}Upload files</button>`:''}
    </div>
    <div class="scroll grow"><table class="ft ${S.sel.size?'any':''}"><thead><tr>${staff()?'<th class="ck"><input type="checkbox" id="all" aria-label="Select all"></th>':''}${th('idx','Name')}${staff()?th('status','Status',132):''}${staff()?'<th style="width:160px">Who can see it</th>':''}<th class="c-sz" style="width:88px">Size</th>${th('mod','Updated',88)}${staff()?th('views','Opened by',148,'c-op'):''}</tr></thead>
      <tbody>${fs.map(fileRow).join('')}</tbody></table>
      ${fs.length?'':`<div class="empty"><b>${S.filt||S.newOnly?'Nothing matches':'This folder is empty'}</b>${S.filt||S.newOnly?'Clear the filter to see every file.':staff()||lv==='up'?'Drop files here or use Upload. Every file is checked before anyone can open it.':'Files appear here when Surge publishes them.'}</div>`}
    </div>
    <div class="dropz"><div><b>Drop to upload into ${esc(fo?fo.name:'')}</b>Files are checked and stay unpublished until you publish them.</div></div>
    ${staff()&&S.sel.size>1?`<div class="bulk"><b>${S.sel.size} selected</b><button data-act="bulkPub" data-on="1">${i('eye')}Publish</button><button data-act="bulkPub" data-on="0">${i('eyeoff')}Unpublish</button><button data-act="bulkRemove">${i('trash')}Remove</button><button data-act="clearSel" aria-label="Clear selection">${i('x')}</button></div>`:''}
  </div>`);
  body.append(tree,list);
  if(staff()&&S.insp){const ins=h('<div class="insp"></div>');body.append(ins);renderInsp(ins)}
  const fi=$('#filt',list);fi.oninput=()=>{S.filt=fi.value;const tb=$('tbody',list);tb.innerHTML=sortedFiles().map(fileRow).join('')};
  const all=$('#all',list);if(all){all.checked=fs.length&&fs.every(f=>S.sel.has(f.id));all.onchange=()=>{S.sel=new Set(all.checked?fs.map(f=>f.id):[]);refreshMain()}}
  if(staff()||lv==='up'){
    list.addEventListener('dragover',e=>{e.preventDefault();list.classList.add('drag')});
    list.addEventListener('dragleave',e=>{if(!list.contains(e.relatedTarget))list.classList.remove('drag')});
    list.addEventListener('drop',e=>{e.preventDefault();list.classList.remove('drag');addUploads([...e.dataTransfer.files])});
  }
  list.addEventListener('contextmenu',e=>{const tr=e.target.closest('tr.row');if(!tr)return;e.preventDefault();if(!S.sel.has(tr.dataset.f)){S.sel=new Set([tr.dataset.f]);S.cur=tr.dataset.f;refreshMain()}fileMenu({x:e.clientX,y:e.clientY},file(tr.dataset.f))});
  list.tabIndex=-1;
  list.addEventListener('keydown',e=>{
    if(e.target.matches('input'))return;const ids=sortedFiles().map(f=>f.id);let k=ids.indexOf(S.cur);
    if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();k=Math.max(0,Math.min(ids.length-1,k+(e.key==='ArrowDown'?1:-1)));S.cur=ids[k];S.sel=new Set([ids[k]]);S.anchor=ids[k];refreshMain();$('#paneA .list')?.focus()}
    if(e.key==='Enter'&&S.cur){openDoc(S.cur)}
    if((e.metaKey||e.ctrlKey)&&e.key==='a'&&staff()){e.preventDefault();S.sel=new Set(ids);refreshMain()}
  });
}
function fileRow(f){
  const en=engagement(f.id).filter(e=>e.user!=='me'),gs=GROUPS.filter(g=>g.room===roomOf(f)),see=gs.filter(g=>level(f.folder,g.id)!=='none');
  const whoCell=f.status==='pub'?(see.length?`<span class="gdots">${see.map(g=>`<span class="gd" title="${esc(g.name)}: ${LEVELS[level(f.folder,g.id)]}">${esc(g.name)}</span>`).join('')}</span>`:'<span class="gd none">Surge only</span>'):f.status==='blocked'?'<span class="gd none">Nobody</span>':'<span class="gd none">Surge only</span>';
  return`<tr class="row ${S.sel.has(f.id)?'sel':''} ${S.cur===f.id?'cur':''}" data-f="${f.id}" data-act="row">
    ${staff()?`<td class="ck"><input type="checkbox" ${S.sel.has(f.id)?'checked':''} data-ck aria-label="Select ${esc(f.name)}"></td>`:''}
    <td><span class="fn"><span class="ix">${idx(f)}</span><span class="fic ${f.type}">${i(f.type)}</span><span class="nm">${esc(f.name)}</span>${f.ver>1?`<span class="tag v">v${f.ver}</span>`:''}${f.isnew?'<span class="tag">New</span>':''}${f.repaired&&staff()?'<span class="tag v" title="The file was damaged and was repaired on upload">Repaired</span>':''}</span></td>
    ${staff()?`<td>${pill(f.status,f)}</td><td>${whoCell}</td>`:''}
    <td class="mute num c-sz">${f.type==='pdf'&&f.pages?f.pages+' pages':size(f.bytes)}</td><td class="mute">${ago(hrs(f.mod))}</td>
    ${staff()?`<td class="mute c-op">${en.length?`${en.length} ${en.length===1?'person':'people'}, ${dur(en.reduce((a,e)=>a+e.secs,0))}`:'<span class="faint">Not opened yet</span>'}</td>`:''}</tr>`;
}
ACT.row=(t,e)=>{
  const id=t.dataset.f,ids=sortedFiles().map(f=>f.id);
  if(e.detail===2&&!e.target.matches('[data-ck]')){openDoc(id,e.altKey);return}
  if(!staff()){S.cur=id;S.sel=new Set([id]);openDoc(id);return}
  if(e.shiftKey&&S.anchor){const a=ids.indexOf(S.anchor),b=ids.indexOf(id);S.sel=new Set(ids.slice(Math.min(a,b),Math.max(a,b)+1))}
  else if(e.metaKey||e.ctrlKey||e.target.matches('[data-ck]')){S.sel.has(id)?S.sel.delete(id):S.sel.add(id);S.anchor=id}
  else{S.sel=new Set([id]);S.anchor=id}
  S.cur=id;refreshMain();$('#paneA .list')?.focus();
};
ACT.folder=t=>{S.folder=t.dataset.f;S.sel.clear();S.cur=null;S.filt='';refreshMain()};
ACT.sort=t=>{const k=t.dataset.k;S.sort=S.sort.k===k?{k,d:-S.sort.d}:{k,d:1};refreshMain()};
ACT.toggleInsp=()=>{S.insp=!S.insp;refreshMain()};
ACT.newOnly=()=>{S.newOnly=!S.newOnly;refreshMain()};
ACT.clearSel=()=>{S.sel.clear();refreshMain()};
ACT.upload=()=>$('#filepick').click();
function setPub(ids,on){
  const prev=ids.map(id=>[id,file(id).status]),ok=ids.filter(id=>['pub','unpub','review'].includes(file(id).status));
  if(!ok.length){toast('These files cannot be published yet.');return}
  ok.forEach(id=>{file(id).status=on?'pub':'unpub'});
  const gs=GROUPS.filter(g=>g.room===S.room&&['view','dl','orig'].includes(level(file(ok[0]).folder,g.id))).map(g=>g.name);
  logEv('access','me',`${on?'Published':'Unpublished'} ${ok.length===1?file(ok[0]).name:ok.length+' files'}`,S.room,NOW,{detail:on?(gs.length?'Visible to '+gs.join(' and '):'No outside group has access to this folder'):'Hidden from all outside groups'});
  refreshMain();
  toast(on?(gs.length?`Published. ${gs.join(' and ')} can open ${ok.length===1?'it':'them'} now.`:'Published, but no outside group has access to this folder.'):`Unpublished. Outside people can no longer open ${ok.length===1?'it':'them'}.`,()=>{prev.forEach(([id,s])=>file(id).status=s);EVENTS.shift()});
}
ACT.pub=t=>setPub([t.dataset.f],t.dataset.on==='1');
ACT.bulkPub=t=>setPub([...S.sel],t.dataset.on==='1');
function removeFiles(ids){const keep=FILES;FILES=FILES.filter(f=>!ids.includes(f.id));ids.forEach(id=>S.tabs.includes(id)&&closeTab(id));S.sel.clear();S.cur=null;refreshMain();toast(`Moved ${ids.length===1?'1 file':ids.length+' files'} to the room's bin. Kept for 30 days.`,()=>{FILES=keep})}
ACT.bulkRemove=()=>removeFiles([...S.sel]);
function fileMenu(at,f){
  const many=S.sel.size>1;
  menu(at,many?[{label:`Publish ${S.sel.size} files`,icon:'eye',fn:()=>setPub([...S.sel],true)},{label:`Unpublish ${S.sel.size} files`,icon:'eyeoff',fn:()=>setPub([...S.sel],false)},'-',{label:'Move to bin',icon:'trash',danger:true,fn:()=>removeFiles([...S.sel])}]:[
    {label:'Open',icon:'eye',hint:'Enter',fn:()=>openDoc(f.id)},
    {label:'Open beside the current document',icon:'split',hint:'Alt click',fn:()=>openDoc(f.id,true)},'-',
    f.status==='pub'?{label:'Unpublish',icon:'eyeoff',fn:()=>setPub([f.id],false)}:['unpub','review'].includes(f.status)?{label:'Publish',icon:'eye',fn:()=>setPub([f.id],true)}:null,
    {label:'Rename',icon:'file',fn:()=>renameFile(f)},
    {label:'Copy link for people with access',icon:'link',fn:()=>copy(`https://rooms.surgepe.example/${S.room}/${f.id}`,'Link copied. It only works for people who already have access.')},'-',
    {label:'Move to bin',icon:'trash',danger:true,fn:()=>removeFiles([f.id])}]);
}
function copy(text,msg){try{navigator.clipboard?.writeText(text)}catch(e){}toast(msg)}
function renameFile(f){
  const ext=(f.name.match(/\.\w+$/)||[''])[0];
  const m=modal(`<header><h2>Rename</h2></header><div class="mb"><label class="fld"><span>Name</span><input class="inp" id="rn" value="${esc(f.name.replace(/\.\w+$/,''))}"></label><div class="mute">The index number ${idx(f)} and the file's history stay the same.</div></div><footer><span class="grow"></span><button class="btn" data-act="closeLayer">Cancel</button><button class="btn dark" id="ok">Rename</button></footer>`);
  const go=()=>{const v=$('#rn',m).value.trim();if(!v)return;const old=f.name;f.name=v+ext;closeLayer();renderAll();toast('Renamed.',()=>{f.name=old})};
  $('#ok',m).onclick=go;$('#rn',m).onkeydown=e=>{if(e.key==='Enter')go()};$('#rn',m).select();
}
ACT.closeLayer=()=>closeLayer();
ACT.newFolder=()=>{
  const m=modal(`<header><h2>New folder</h2></header><div class="mb"><label class="fld"><span>Name</span><input class="inp" id="nf" placeholder="06 Insurance"></label><div class="note">New folders start with no outside access. You choose who sees them on the Access tab.</div></div><footer><span class="grow"></span><button class="btn" data-act="closeLayer">Cancel</button><button class="btn dark" id="ok">Create folder</button></footer>`);
  const go=()=>{const v=$('#nf',m).value.trim();if(!v)return;const id='f'+Date.now();FOLDERS.splice(FOLDERS.findIndex(f=>f.room===S.room&&f.inbox)>=0?FOLDERS.findIndex(f=>f.room===S.room&&f.inbox):FOLDERS.length,0,{id,room:S.room,name:v});S.folder=id;closeLayer();refreshMain()};
  $('#ok',m).onclick=go;$('#nf',m).onkeydown=e=>{if(e.key==='Enter')go()};
};

/* ---------- inspector ---------- */
function renderInsp(el){
  const ids=[...S.sel];
  if(ids.length>1){const fs=ids.map(file);el.innerHTML=`<h3>${ids.length} files selected</h3><div class="meta">${size(fs.reduce((a,f)=>a+f.bytes,0))} in total</div><dl class="kv"><dt>Published</dt><dd>${fs.filter(f=>f.status==='pub').length}</dd><dt>Unpublished</dt><dd>${fs.filter(f=>f.status==='unpub'||f.status==='review').length}</dd><dt>Blocked</dt><dd>${fs.filter(f=>f.status==='blocked').length}</dd></dl><div class="sec"><div class="note">Use the bar at the bottom of the list to publish, unpublish or remove them together. Shift click selects a range.</div></div>`;return}
  const f=ids.length?file(ids[0]):null,fo=folder(S.folder),gs=GROUPS.filter(g=>g.room===S.room);
  if(!f){
    el.innerHTML=`<h3>${esc(fo.name)}</h3><div class="meta">${filesIn(fo.id).length} files, ${filesIn(fo.id).filter(x=>x.status==='pub').length} published</div>
    <div class="sec"><h4>Who can see this folder<button class="link" data-act="rtab" data-t="access">Edit all access</button></h4>${gs.map(g=>`<div class="who"><span class="t">${esc(g.name)}<small>${members(g.id).length} people</small></span><select class="cell" data-perm="${fo.id}:${g.id}" style="width:150px">${Object.entries(LEVELS).map(([k,v])=>`<option value="${k}" ${level(fo.id,g.id)===k?'selected':''}>${v}</option>`).join('')}</select></div>`).join('')||'<div class="mute">This room has no outside groups yet.</div>'}</div>
    <div class="sec"><div class="note">${fo.inbox?'Outside people with Upload only can add files here but cannot see what others uploaded. Files stay here until you review and move them.':'Select a file to see its checks, who opened it and its versions. Double click opens it.'}</div></div>`;
    bindPerms(el);return;
  }
  const en=engagement(f.id).filter(e=>e.user!=='me'),n=Math.max(1,f.pages),up=person(f.by);
  const checks=f.status==='blocked'?[['bad','Stopped at: validate structure',f.reason]]:
    STEPS.map((s,k)=>f.status==='checking'?(k<f.step?['',s]:k===f.step?['run',s,'Running']:['todo',s]):
      k===0?['',s,f.type==='pdf'?'Real PDF, matches its extension':f.type==='xlsx'?'Real Excel workbook':'Real PNG image']:
      k===1?['',s,'No threats found']:
      k===2?[f.repaired?'w':'',s,f.repaired?'Damaged index was rebuilt. All '+f.pages+' pages recovered':'Structure is valid']:
      k===3?['',s,f.type==='xlsx'?'Macros and external links removed, values kept':f.type==='pdf'?'No scripts or attachments found':'Metadata removed']:
      ['',s,f.type==='pdf'?`${f.pages} pages${f.scan?', text extracted from scan':''}`:f.type==='xlsx'?`${sheetsOf(f).length} sheet${sheetsOf(f).length>1?'s':''} as values`:'1 image']);
  if(f.notes&&f.status!=='blocked')checks.forEach((c,k)=>{if(f.notes[k]&&c[0]!=='todo'&&c[0]!=='run')c[2]=f.notes[k]});
  el.innerHTML=`<div class="prev" data-act="open" data-f="${f.id}" title="Open"></div>
    <h3>${esc(f.name)}</h3><div class="meta">${idx(f)} · ${f.type==='pdf'&&f.pages?f.pages+' pages · ':''}${size(f.bytes)} · v${f.ver}</div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">${pill(f.status,f)}
      ${f.status==='pub'?`<button class="btn sm" data-act="pub" data-f="${f.id}" data-on="0">Unpublish</button>`:['unpub','review'].includes(f.status)?`<button class="btn sm dark" data-act="pub" data-f="${f.id}" data-on="1">Publish</button>`:''}
      ${f.status!=='blocked'&&f.status!=='checking'?`<button class="btn sm" data-act="open" data-f="${f.id}">Open</button>`:''}</div>
    ${f.status==='blocked'?`<div class="note r" style="margin-top:10px">${esc(f.reason)}</div>`:''}
    ${f.status==='review'?`<div class="note b" style="margin-top:10px">Uploaded by ${esc(up.n)}. It passed every check. Publishing here makes it visible only to groups with access to this folder; move it to a deal folder to share it.</div>`:''}
    <div class="sec"><h4>Who can see it</h4>${f.status!=='pub'?`<div class="mute" style="margin-bottom:6px">Only Surge, until it is published. After that:</div>`:''}${gs.map(g=>{const lv=level(f.folder,g.id);return`<div class="who"><span class="t ${lv==='none'?'faint':''}">${esc(g.name)}</span><span class="${lv==='none'?'faint':'mute'}">${LEVELS[lv]}</span></div>`}).join('')}<div class="faint" style="font-size:12px;margin-top:4px">Set by the folder ${esc(fo.name)}.</div></div>
    <div class="sec"><h4>File checks</h4>${checks.map(c=>`<div class="chk ${c[0]}">${c[0]==='run'?'<span class="spin" style="margin-top:4px"></span>':i(c[0]==='bad'?'x':c[0]==='w'?'alert':c[0]==='todo'?'minus':'check')}<span>${esc(c[1])}${c[2]?`<small>${esc(c[2])}</small>`:''}</span></div>`).join('')}</div>
    ${en.length?`<div class="sec"><h4>Opened by<button class="link" data-act="rtab" data-t="activity">All activity</button></h4>${en.map(e=>{const p=person(e.user);return`<div class="who">${av(p,'sm')}<span class="t"><span class="ell" style="display:block">${esc(p.n)}</span><small>${e.pages.size} of ${n} pages · ${dur(e.secs)} · ${ago(e.last)}</small></span><span class="bar" title="${Math.round(e.pages.size/n*100)}% of pages opened"><i style="width:${e.pages.size/n*100}%"></i></span></div>`}).join('')}</div>`:f.status==='pub'?'<div class="sec"><h4>Opened by</h4><div class="mute">Nobody outside Surge has opened it yet.</div></div>':''}
    ${f.ver>1?`<div class="sec"><h4>Versions</h4>${[...Array(f.ver)].map((_,k)=>{const v=f.ver-k;return`<div class="who"><span class="t">Version ${v}${k===0?' <span class="tag">Current</span>':''}<small>${k===0?ago(hrs(f.mod)):ago(hrs(f.mod+k*70))} by ${esc(up.n)}</small></span></div>`}).join('')}<div class="faint" style="font-size:12px">Outside people always see the current version. Older ones stay for the record.</div></div>`:''}
    <div class="sec"><h4>Details</h4><dl class="kv"><dt>Uploaded by</dt><dd>${esc(up.n)}</dd><dt>Updated</dt><dd>${ago(hrs(f.mod))}</dd><dt>Fingerprint</dt><dd style="display:flex;gap:6px;align-items:center"><span class="mono ell" title="SHA-256 of the original file">${sha(f).slice(0,16)}…</span><button data-act="copySha" data-f="${f.id}" aria-label="Copy fingerprint" class="faint">${i('copy','s')}</button></dd></dl></div>`;
  const pv=$('.prev',el);pv.append(f.type==='pdf'&&f.pages?miniPage(f,1,92):h(`<span class="fic ${f.type}" style="width:44px;height:44px;border-radius:12px">${i(f.type)}</span>`));
}
ACT.copySha=t=>copy(sha(file(t.dataset.f)),'Fingerprint copied.');
function bindPerms(el){
  $$('select[data-perm]',el).forEach(s=>s.onchange=()=>{
    const k=s.dataset.perm,[fo,g]=k.split(':'),old=PERM[k]||'none',nv=s.value;
    if(nv==='none')delete PERM[k];else PERM[k]=nv;
    const n=filesIn(fo).filter(f=>f.status==='pub').length;
    logEv('access','me',`Changed ${folder(fo).name} to ${LEVELS[nv]} for ${group(g).name}`,S.room,NOW,{detail:`${members(g).length} people, ${n} published files`});
    refreshMain();
    toast(nv==='none'?`${group(g).name} can no longer see ${folder(fo).name}. Open sessions are cut off now.`:`${group(g).name}: ${LEVELS[nv]} on ${folder(fo).name} (${n} published files).`,()=>{if(old==='none')delete PERM[k];else PERM[k]=old;EVENTS.shift()});
  });
}

/* ---------- access tab ---------- */
function renderAccess(body){
  const gs=GROUPS.filter(g=>g.room===S.room),fos=FOLDERS.filter(f=>f.room===S.room),ppl=PEOPLE.filter(p=>gs.some(g=>g.id===p.g));
  const el=h(`<div class="pagew"><div style="max-width:1180px">
    <div style="display:flex;align-items:center;gap:10px;margin-bottom:6px"><h2 class="sh" style="margin:0">Folders and groups</h2><span class="mute">One place to see and change who gets what. Changes apply on the person's next click.</span></div>
    <div class="card"><table class="dt matrix"><thead><tr><th>Folder</th>${gs.map(g=>`<th class="g"><b>${esc(g.name)}</b><small>${members(g.id).length} people · expires in ${g.exp} days${g.nda?' · NDA signed':''}</small><div style="margin-top:6px"><button class="link" data-act="previewAs" data-g="${g.id}">View as</button></div></th>`).join('')}</tr></thead>
    <tbody>${fos.map(f=>`<tr><td><span style="display:flex;gap:8px;align-items:center">${i(f.inbox?'inbox':'folder')}<b style="font-weight:550">${esc(f.name)}</b><span class="faint">${filesIn(f.id).filter(x=>x.status==='pub').length} published</span></span></td>${gs.map(g=>`<td><select class="cell" data-perm="${f.id}:${g.id}" style="${level(f.id,g.id)==='none'?'color:var(--faint)':''}">${Object.entries(LEVELS).map(([k,v])=>`<option value="${k}" ${level(f.id,g.id)===k?'selected':''}>${v}</option>`).join('')}</select></td>`).join('')}</tr>`).join('')}</tbody></table></div>
    <div style="display:flex;align-items:center;gap:10px;margin:22px 0 8px"><h2 class="sh" style="margin:0">People</h2><span class="grow"></span><button class="btn dark" data-act="share">${i('userplus')}Invite people</button></div>
    <div class="card"><table class="dt"><thead><tr><th>Person</th><th>Group</th><th>Status</th><th>Last seen</th><th>Documents opened</th><th style="width:44px"></th></tr></thead><tbody>
    ${ppl.map(p=>{const docs=new Set(SESS.filter(s=>s.user===p.id).map(s=>s.doc)).size,paused=S.paused.has(p.id);return`<tr><td><span class="who">${av(p)}<span class="t"><span style="font-weight:550">${esc(p.n)}</span><small>${esc(email(p))}</small></span></span></td><td>${esc(group(p.g).name)}<div class="faint" style="font-size:12px">${esc(ORG[p.org].name)}</div></td>
      <td>${paused?'<span class="pill r"><i></i>Paused</span>':p.st==='invited'?'<span class="pill a"><i></i>Invited, not signed in</span>':'<span class="pill g"><i></i>Active</span>'}</td><td class="mute">${p.last==null?'Never':ago(hrs(p.last))}</td><td class="mute num">${docs||'None'}</td><td><button class="btn sm ic ghost" data-act="personMenu" data-p="${p.id}" aria-label="Actions for ${esc(p.n)}">${i('more')}</button></td></tr>`}).join('')}
    </tbody></table></div></div></div>`);
  body.append(el);bindPerms(el);
}
ACT.previewAs=t=>setViewAs(t.dataset.g);
function pauseP(id,on){on?S.paused.add(id):S.paused.delete(id);const p=person(id);logEv('access','me',`${on?'Paused':'Resumed'} access for ${p.n}`,S.room,NOW,{detail:on?'Signed out of every session':''});renderAll();toast(on?`${p.n} is signed out and cannot open anything until you resume access.`:`${p.n} can sign in again.`,()=>{on?S.paused.delete(id):S.paused.add(id);EVENTS.shift()})}
ACT.personMenu=t=>{const p=person(t.dataset.p),paused=S.paused.has(p.id);menu(t,[
  paused?{label:'Resume access',icon:'play',fn:()=>pauseP(p.id,false)}:{label:'Pause access now',icon:'pause',fn:()=>pauseP(p.id,true)},
  p.st==='invited'&&{label:'Send the invite again',icon:'send',fn:()=>toast(`Invite sent again to ${email(p)}. (Prototype: no email is sent.)`)},
  {label:'See their activity',icon:'activity',fn:()=>{S.rtab='activity';S.actf='p:'+p.id;refreshMain()}},
  {label:'Trace a leak to this person',icon:'scan',fn:()=>{S.view='trace';TR.who=p.id;renderAll()}},'-',
  {label:'Remove from room',icon:'trash',danger:true,fn:()=>{const k=PEOPLE.indexOf(p);PEOPLE.splice(k,1);GONE.push(p);refreshMain();toast(`${p.n} removed. Their past activity stays in the log.`,()=>PEOPLE.splice(k,0,p))}}])};

/* ---------- requests tab ---------- */
function renderRequests(body){
  const rs=REQS.filter(q=>q.room===S.room),st={requested:'<span class="pill a"><i></i>Requested</span>',received:'<span class="pill b"><i></i>Received, needs review</span>',accepted:'<span class="pill g"><i></i>Accepted</span>'};
  body.append(h(`<div class="pagew"><div style="max-width:1100px">
    <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px"><h2 class="sh" style="margin:0">Request list</h2><span class="mute">${rs.filter(q=>q.status==='accepted').length} of ${rs.length} done. The seller sees only this list and an upload box.</span><span class="grow"></span><button class="btn" data-act="copyUp">${i('link')}Copy upload link</button><button class="btn dark" data-act="newReq">${i('plus')}New request</button></div>
    <div class="card"><table class="dt"><thead><tr><th>Item</th><th>Asked of</th><th>Goes to</th><th>Due</th><th>Status</th><th style="width:170px"></th></tr></thead><tbody>
    ${rs.map(q=>{const p=person(q.to),f=q.file&&file(q.file);return`<tr><td><b style="font-weight:550">${esc(q.item)}</b>${f?`<div class="faint" style="font-size:12px">${esc(f.name)}</div>`:''}</td><td><span class="who">${av(p,'sm')}<span class="t">${esc(p.n)}</span></span></td><td class="mute">${esc(folder(q.folder).name)}</td><td class="mute">${esc(q.due)}</td><td>${st[q.status]}</td>
      <td style="text-align:right">${q.status==='received'?`<button class="btn sm" data-act="open" data-f="${q.file}">Open</button> <button class="btn sm dark" data-act="acceptReq" data-q="${q.id}">Accept</button>`:q.status==='requested'?`<button class="btn sm" data-act="remind" data-q="${q.id}">Send reminder</button>`:f?`<button class="btn sm ghost" data-act="open" data-f="${q.file}">Open</button>`:''}</td></tr>`}).join('')}
    </tbody></table></div>
    <div class="note" style="margin-top:12px;max-width:720px">Accepting moves the file from Seller uploads into its folder as unpublished. Nobody outside Surge sees it until you publish it there.</div></div></div>`));
}
ACT.copyUp=()=>copy('https://rooms.surgepe.example/up/willow-7c1e','Upload link copied. It only lets the invited seller contacts add files.');
ACT.remind=t=>{const q=REQS.find(x=>x.id===t.dataset.q);toast(`Reminder sent to ${person(q.to).n}. (Prototype: no email is sent.)`)};
ACT.acceptReq=t=>{const q=REQS.find(x=>x.id===t.dataset.q),f=file(q.file),old=f.folder;q.status='accepted';f.folder=q.folder;f.status='unpub';logEv('access','me',`Accepted ${f.name} into ${folder(q.folder).name}`,S.room,NOW,{detail:'Unpublished until you publish it'});refreshMain();toast(`Moved to ${folder(q.folder).name} as unpublished.`,()=>{q.status='received';f.folder=old;f.status='review';EVENTS.shift()})};
ACT.newReq=()=>{
  const fos=FOLDERS.filter(f=>f.room===S.room&&!f.inbox),ppl=PEOPLE.filter(p=>group(p.g).room===S.room&&level('inbox',p.g)==='up');
  if(!ppl.length){toast('Nobody in this room has Upload only access yet. Invite a seller contact first.');return}
  const m=modal(`<header><h2>New request</h2></header><div class="mb"><label class="fld"><span>What do you need</span><input class="inp" id="q1" placeholder="Bank statements, last 12 months"></label>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px"><label class="fld"><span>Ask</span><select class="inp" id="q2">${ppl.map(p=>`<option value="${p.id}">${esc(p.n)}</option>`).join('')}</select></label><label class="fld"><span>File it under</span><select class="inp" id="q3">${fos.map(f=>`<option value="${f.id}">${esc(f.name)}</option>`).join('')}</select></label></div>
    <label class="fld"><span>Due</span><input class="inp" id="q4" value="18 Nov"></label></div><footer><span class="mute grow">They get an email with the item and an upload box.</span><button class="btn" data-act="closeLayer">Cancel</button><button class="btn dark" id="ok">Send request</button></footer>`);
  $('#ok',m).onclick=()=>{const v=$('#q1',m).value.trim();if(!v){$('#q1',m).focus();return}REQS.push({id:'r'+Date.now(),room:S.room,item:v,to:$('#q2',m).value,folder:$('#q3',m).value,due:$('#q4',m).value,status:'requested'});closeLayer();refreshMain();toast('Request sent. (Prototype: no email is sent.)')};
};

/* ---------- activity tab ---------- */
function renderActivity(body){
  const all=EVENTS.filter(e=>e.room===S.room),f=S.actf,ppl=[...new Set(all.map(e=>e.who))];
  const rows=all.filter(e=>f==='all'||(f.startsWith('p:')?e.who===f.slice(2):e.type===f));
  const alert=all.find(e=>e.type==='alert'&&!S.paused.has(e.who));
  const el=h(`<div class="pagew"><div style="max-width:1180px">
    ${alert?`<div class="note r" style="display:flex;gap:10px;align-items:center;margin-bottom:14px">${i('alert')}<span class="grow"><b style="font-weight:650">${esc(person(alert.who).n)}: ${esc(alert.text.toLowerCase())}</b><br>${esc(alert.detail)}. ${ago(alert.at)}.</span><button class="btn sm" data-act="pauseAlert" data-p="${alert.who}">${i('pause')}Pause access</button></div>`:''}
    <div style="display:flex;gap:10px;align-items:center;margin-bottom:10px"><div class="seg">${[['all','All'],['view','Views'],['download','Downloads'],['upload','Uploads'],['access','Access changes'],['alert','Alerts']].map(x=>`<button class="${f===x[0]?'on':''}" data-act="actf" data-f="${x[0]}">${x[1]}</button>`).join('')}</div>
      <select class="inp" id="actp"><option value="all">Everyone</option>${ppl.map(p=>`<option value="p:${p}" ${f==='p:'+p?'selected':''}>${esc(person(p).n)}</option>`).join('')}</select><span class="grow"></span><span class="mute">${rows.length} events. The log cannot be edited or deleted.</span><button class="btn" data-act="exportLog">${i('download')}Export</button></div>
    <div class="card"><table class="dt"><tbody>${rows.map(evRow).join('')||'<tr><td class="mute">No events match.</td></tr>'}</tbody></table></div></div></div>`);
  body.append(el);$('#actp',el).onchange=e=>{S.actf=e.target.value;refreshMain()};
}
ACT.actf=t=>{S.actf=t.dataset.f;refreshMain()};
ACT.pauseAlert=t=>pauseP(t.dataset.p,true);
ACT.exportLog=()=>{const rows=EVENTS.filter(e=>e.room===S.room).map(e=>[e.at.toISOString(),person(e.who).n,e.type,e.text,e.detail||'',e.code||''].map(x=>'"'+String(x).replace(/"/g,'""')+'"').join(','));const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['time,person,type,event,detail,view_code\n'+rows.join('\n')],{type:'text/csv'}));a.download='project-willow-activity.csv';a.click();toast('Activity log exported as a CSV file.')};
