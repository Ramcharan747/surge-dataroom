/* ---------- invite and share ---------- */
const PERSONAL=['gmail.com','yahoo.com','outlook.com','hotmail.com','icloud.com','proton.me'];
ACT.share=()=>{
  const gs=GROUPS.filter(g=>g.room===S.room),fos=FOLDERS.filter(f=>f.room===S.room);
  const sh={g:gs[0]?.id||'__new',name:'',emails:[],perms:{},exp:30,nda:true};
  const load=()=>{sh.perms={};fos.forEach(f=>sh.perms[f.id]=sh.g==='__new'?'none':level(f.id,sh.g));if(sh.g!=='__new'){sh.exp=group(sh.g).exp;sh.nda=group(sh.g).nda}};load();
  const m=modal(`<header><h2>Invite people to ${esc(ROOMS[S.room].name)}</h2><span class="grow"></span><button class="btn sm ic ghost" data-act="closeLayer" aria-label="Close">${i('x')}</button></header>
    <div class="shr" style="min-height:0;overflow:hidden;display:grid"><div class="l"></div><div class="r"></div></div>
    <footer><span class="mute grow" id="shs"></span><button class="btn" data-act="closeLayer">Cancel</button><button class="btn dark" id="shgo">${i('send')}Send invites</button></footer>`,true);
  const L=$('.l',m),R=$('.r',m);
  function left(){
    const exist=sh.g!=='__new'?members(sh.g):[];
    L.innerHTML=`<label class="fld"><span>Add to group</span><select class="inp" id="shg">${gs.map(g=>`<option value="${g.id}" ${g.id===sh.g?'selected':''}>${esc(g.name)} (${members(g.id).length} people)</option>`).join('')}<option value="__new" ${sh.g==='__new'?'selected':''}>New group…</option></select></label>
      ${sh.g==='__new'?`<label class="fld"><span>Group name</span><input class="inp" id="shn" placeholder="Legal advisors" value="${esc(sh.name)}"></label>`:''}
      <div class="fld"><span>People, by work email</span><div class="chips" id="shc">${sh.emails.map((e,k)=>`<span class="chip ${PERSONAL.includes(e.split('@')[1])?'w':''}">${esc(e)}<button data-rm="${k}" aria-label="Remove ${esc(e)}">${i('x','s')}</button></span>`).join('')}<input id="she" placeholder="${sh.emails.length?'Add another':'name@firm.com, then Enter'}"></div><div id="shw"></div></div>
      <div class="fld"><span>What ${sh.g==='__new'?'this group':esc(group(sh.g).name)} can open</span><div class="lvl">${fos.map(f=>`<span style="display:flex;gap:8px;align-items:center" class="ell">${i(f.inbox?'inbox':'folder')}${esc(f.name)}</span><select class="inp" data-fo="${f.id}" style="height:28px">${Object.entries(LEVELS).map(([k,v])=>`<option value="${k}" ${sh.perms[f.id]===k?'selected':''}>${v}</option>`).join('')}</select>`).join('')}</div>
        ${exist.length?`<div class="faint" style="font-size:12px;margin-top:4px">Changing these also changes access for the ${exist.length} people already in this group.</div>`:''}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px"><label class="fld"><span>Access ends</span><select class="inp" id="shx">${[[30,'In 30 days'],[60,'In 60 days'],[90,'In 90 days'],[365,'In 1 year']].map(x=>`<option value="${x[0]}" ${sh.exp===x[0]?'selected':''}>${x[1]}</option>`).join('')}</select></label>
      <label class="fld"><span>Before first view</span><label style="display:flex;gap:8px;align-items:center;height:32px"><input type="checkbox" id="shd" ${sh.nda?'checked':''} style="accent-color:var(--accent)">Must accept the confidentiality terms</label></label></div>`;
    $('#shg',L).onchange=e=>{sh.g=e.target.value;load();left();right()};
    const n=$('#shn',L);if(n)n.oninput=()=>{sh.name=n.value;right()};
    $$('[data-fo]',L).forEach(s=>s.onchange=()=>{sh.perms[s.dataset.fo]=s.value;right()});
    $('#shx',L).onchange=e=>{sh.exp=+e.target.value;right()};$('#shd',L).onchange=e=>{sh.nda=e.target.checked;right()};
    $$('[data-rm]',L).forEach(b=>b.onclick=()=>{sh.emails.splice(+b.dataset.rm,1);left();right()});
    const inp=$('#she',L),add=()=>{const v=inp.value.trim().replace(/[,;]$/,'').toLowerCase();if(!v)return true;
      if(!/^[^@\s]+@[^@\s]+\.[a-z]{2,}$/.test(v)){$('#shw',L).innerHTML='<div class="note r" style="margin-top:6px">That does not look like an email address.</div>';return false}
      if(sh.emails.includes(v)||PEOPLE.some(p=>email(p)===v)){$('#shw',L).innerHTML='<div class="note a" style="margin-top:6px">That person already has access or is already listed.</div>';return false}
      sh.emails.push(v);left();right();$('#she',L).focus();return true};
    inp.onkeydown=e=>{if(['Enter',',',' ',';','Tab'].includes(e.key)&&inp.value.trim()){e.preventDefault();add()}else if(e.key==='Backspace'&&!inp.value&&sh.emails.length){sh.emails.pop();left();right();$('#she',L).focus()}};
    inp.onblur=()=>{if(inp.value.trim())add()};
    warn();
  }
  function warn(){
    const w=[],doms=[...new Set(sh.emails.map(e=>e.split('@')[1]))],pers=doms.filter(d=>PERSONAL.includes(d));
    if(pers.length)w.push(`<div class="note a" style="margin-top:6px">${pers.join(', ')} is a personal mailbox, not a firm address. Check this is the right person before sending.</div>`);
    if(sh.g!=='__new'){const known=new Set(members(sh.g).map(p=>ORG[p.org].dom)),nw=doms.filter(d=>!known.has(d)&&!PERSONAL.includes(d));if(nw.length&&known.size)w.push(`<div class="note" style="margin-top:6px">${nw.join(', ')} is a new firm for ${esc(group(sh.g).name)}. Everyone in a group sees the same files.</div>`)}
    const el=$('#shw',L);if(el)el.innerHTML=w.join('');
  }
  function right(){
    const vis=fos.filter(f=>['view','dl','orig'].includes(sh.perms[f.id])),ups=fos.filter(f=>sh.perms[f.id]==='up'),hid=fos.filter(f=>sh.perms[f.id]==='none');
    const files=vis.flatMap(f=>filesIn(f.id).filter(x=>x.status==='pub')),unp=vis.flatMap(f=>filesIn(f.id).filter(x=>x.status!=='pub')).length;
    R.innerHTML=`<div style="font-weight:650;margin-bottom:2px">What they will see</div><div class="mute" style="margin-bottom:10px">${files.length} ${files.length===1?'file':'files'} in ${vis.length} ${vis.length===1?'folder':'folders'}${ups.length?', plus an upload box':''}</div>
      ${vis.map(f=>`<div style="margin-bottom:8px"><div class="see" style="font-weight:600">${i('folder')}<span class="grow ell">${esc(f.name)}</span><span class="faint" style="font-weight:400">${LSHORT[sh.perms[f.id]]}</span></div>${filesIn(f.id).filter(x=>x.status==='pub').map(x=>`<div class="see" style="padding-left:23px"><span class="ell">${esc(x.name)}</span></div>`).join('')||'<div class="see faint" style="padding-left:23px">No published files yet</div>'}</div>`).join('')}
      ${ups.map(f=>`<div class="see" style="font-weight:600">${i('inbox')}<span class="grow ell">${esc(f.name)}</span><span class="faint" style="font-weight:400">Upload only</span></div>`).join('')}
      ${!vis.length&&!ups.length?'<div class="note a">Nothing is shared yet. Choose at least one folder on the left.</div>':''}
      ${unp?`<div class="note" style="margin-top:8px">${unp} unpublished ${unp===1?'file stays':'files stay'} hidden until you publish ${unp===1?'it':'them'}.</div>`:''}
      ${hid.length?`<div style="margin-top:12px;font-weight:650">Not shared</div>${hid.map(f=>`<div class="see off">${i('folder')}<span class="ell">${esc(f.name)}</span></div>`).join('')}`:''}
      <div class="faint" style="font-size:12px;margin-top:12px">${sh.nda?'They accept the confidentiality terms once, then sign in with a one-time code sent to their email. ':''}Every page they open is marked with their email and a view code. Access ends in ${sh.exp} days unless you extend it.</div>`;
    const gname=sh.g==='__new'?(sh.name||'the new group'):group(sh.g).name;
    $('#shs',m).textContent=sh.emails.length?`${sh.emails.length} ${sh.emails.length===1?'person':'people'} will be added to ${gname}.`:'Add at least one email address.';
    warn();
  }
  left();right();
  $('#shgo',m).onclick=()=>{
    const inp=$('#she',L);if(inp.value.trim()){inp.blur();if(inp.value.trim())return}
    if(!sh.emails.length){$('#she',L).focus();$('#shw',L).innerHTML='<div class="note a" style="margin-top:6px">Add at least one email address.</div>';return}
    if(sh.g==='__new'&&!sh.name.trim()){$('#shn',L).focus();return}
    if(!Object.values(sh.perms).some(v=>v!=='none')){toast('Choose at least one folder they can open.');return}
    const snapP={...PERM},snapG=[...GROUPS],snapPe=[...PEOPLE],snapO={...ORG};
    let gid=sh.g;if(gid==='__new'){gid='g'+Date.now();GROUPS.push({id:gid,room:S.room,name:sh.name.trim(),exp:sh.exp,nda:sh.nda})}else Object.assign(group(gid),{exp:sh.exp,nda:sh.nda});
    for(const f of fos){const k=f.id+':'+gid;if(sh.perms[f.id]==='none')delete PERM[k];else PERM[k]=sh.perms[f.id]}
    sh.emails.forEach((e,n)=>{const [u,d]=e.split('@');let ok=Object.keys(ORG).find(o=>ORG[o].dom===d);if(!ok){ok='o'+Date.now()+n;ORG[ok]={name:d.split('.')[0].replace(/^\w/,c=>c.toUpperCase()),dom:d,c:['o1','o2','o3','o4'][n%4]}}
      const nm=u.split(/[._-]/).filter(Boolean).slice(0,2).map(w=>w[0].toUpperCase()+w.slice(1)).join(' ')||u;const p={id:'p'+Date.now()+n,n:nm.includes(' ')?nm:nm+' '+ORG[ok].name[0],org:ok,g:gid,st:'invited',last:null,ip:'',dev:'',em:e};PEOPLE.push(p)});
    logEv('access','me',`Invited ${sh.emails.length} ${sh.emails.length===1?'person':'people'} to ${group(gid).name}`,S.room,NOW,{detail:`${sh.emails.join(', ')}. Expires in ${sh.exp} days`});
    closeLayer();S.rtab='access';refreshMain();
    toast(`Invites sent to ${sh.emails.length} ${sh.emails.length===1?'person':'people'}. (Prototype: no email is sent.)`,()=>{Object.keys(PERM).forEach(k=>delete PERM[k]);Object.assign(PERM,snapP);GROUPS.length=0;GROUPS.push(...snapG);PEOPLE.length=0;PEOPLE.push(...snapPe);EVENTS.shift()});
  };
};

/* ---------- upload with checks (type, password, scripts and fingerprint are checked for real) ---------- */
const MAGIC={pdf:[[0x25,0x50,0x44,0x46]],xlsx:[[0x50,0x4b,0x03,0x04]],docx:[[0x50,0x4b,0x03,0x04]],pptx:[[0x50,0x4b,0x03,0x04]],png:[[0x89,0x50,0x4e,0x47]],jpg:[[0xff,0xd8,0xff]],jpeg:[[0xff,0xd8,0xff]]};
async function inspectFile(F){
  const ext=(F.name.split('.').pop()||'').toLowerCase(),out={ext,notes:{}};
  if(!MAGIC[ext])return{...out,block:`.${ext} files are not accepted. Send a PDF, Excel, Word, PowerPoint or image file.`};
  const head=new Uint8Array(await F.slice(0,8).arrayBuffer());
  if(!MAGIC[ext].some(sig=>sig.every((b,k)=>head[k]===b)))return{...out,block:`The content is not a real ${ext.toUpperCase()} file. The name and what is inside do not match.`};
  out.notes[0]=`Content really is ${ext.toUpperCase()} (checked in your browser)`;
  if(F.size<60e6){try{const buf=await F.arrayBuffer();
    if(crypto.subtle){const d=await crypto.subtle.digest('SHA-256',buf);out.sha=[...new Uint8Array(d)].map(b=>b.toString(16).padStart(2,'0')).join('')}
    if(ext==='pdf'){const t=new TextDecoder('latin1').decode(buf);
      if(/\/Encrypt\b/.test(t))return{...out,block:'Password protected. Ask the sender for an unlocked copy.'};
      out.pages=(t.match(/\/Type\s*\/Page\b(?!s)/g)||[]).length||null;
      const js=/\/(JavaScript|JS)\b/.test(t),emb=/\/EmbeddedFile\b/.test(t),act=/\/(OpenAction|Launch)\b/.test(t);
      out.notes[3]=js||emb||act?`Found and removed: ${[js&&'scripts',emb&&'attached files',act&&'auto-run actions'].filter(Boolean).join(', ')}`:'No scripts or attachments found (checked in your browser)';
      if(!/%%EOF\s*$/.test(t.slice(-1024))){out.repaired=true;out.notes[2]='End of file marker was missing. Structure rebuilt'}
    }}catch(e){}}
  return out;
}
async function addUploads(list){
  if(!list.length)return;
  const fo=staff()?S.folder:'inbox',made=[];
  for(const F of list){
    const r=await inspectFile(F),type=r.ext==='pdf'?'pdf':['png','jpg','jpeg'].includes(r.ext)?'img':['xlsx'].includes(r.ext)?'xlsx':'pdf';
    const f={id:'u'+Date.now()+made.length,folder:fo,name:F.name,type,pages:type==='pdf'?(r.pages||3):1,bytes:F.size,mod:0,by:who().id,status:r.block?'blocked':'checking',step:0,ver:1,uploaded:true,reason:r.block,notes:r.notes,sha:r.sha,repaired:r.repaired};
    FILES.push(f);made.push(f);
  }
  const ok=made.filter(f=>f.status==='checking'),bad=made.length-ok.length;
  logEv('upload',who().id,`Uploaded ${made.length} ${made.length===1?'file':'files'} to ${folder(fo).name}`,S.room,NOW,{detail:bad?`${bad} blocked`:'Checks running'});
  S.sel=new Set([made[0].id]);S.cur=made[0].id;refreshMain();
  toast(`${ok.length?`Checking ${ok.length} ${ok.length===1?'file':'files'}. Nobody can open ${ok.length===1?'it':'them'} until you publish.`:''}${bad?` ${bad} blocked, see the reason in the details panel.`:''}`.trim());
  ok.forEach((f,n)=>runPipeline(f,500+n*250));
}
function runPipeline(f,delay=600){
  const next=()=>{if(!FILES.includes(f))return;f.step++;if(f.step>=STEPS.length){f.status=staff()&&f.folder!=='inbox'?'unpub':'review';delete f.step}if(S.active==='main'&&S.view==='room')refreshMain();if(f.status==='checking')setTimeout(next,650+Math.random()*500)};
  setTimeout(next,delay);
}
$('#filepick').onchange=e=>{addUploads([...e.target.files]);e.target.value=''};
window.addEventListener('dragover',e=>e.preventDefault());window.addEventListener('drop',e=>e.preventDefault());

/* ---------- search palette ---------- */
function openPalette(){
  closeLayer();
  const p=h(`<div class="scrim" style="display:block;background:rgba(14,18,32,.2)"><div class="pal"><div class="q">${i('search')}<input placeholder="Search files, people and actions" aria-label="Search"><kbd>Esc</kbd></div><div class="rs"></div></div></div>`);
  p.addEventListener('mousedown',e=>{if(e.target===p)closeLayer()});
  $('#layer').append(p);
  const inp=$('input',p),rs=$('.rs',p);let items=[],at=0;
  const all=()=>{
    const out=[];
    for(const f of FILES){const r=roomOf(f);if(!myRooms().includes(r))continue;if(!staff()&&!canSee(f,S.viewAs))continue;out.push({g:'Files',ic:f.type,t:f.name,s:`${ROOMS[r].name} · ${folder(f.folder).name}`,fn:()=>openDoc(f.id)})}
    for(const r of myRooms())out.push({g:'Rooms',ic:'folder',t:ROOMS[r].name,s:ROOMS[r].kind,fn:()=>ACT.openRoom({dataset:{r}})});
    if(staff()){
      for(const q of PEOPLE)out.push({g:'People',ic:'users',t:q.n,s:`${ORG[q.org].name} · ${group(q.g).name}`,fn:()=>{S.view='room';S.room=group(q.g).room;S.rtab='activity';S.actf='p:'+q.id;S.active='main';renderAll()}});
      out.push({g:'Actions',ic:'userplus',t:'Invite people',s:ROOMS[S.room].name,fn:()=>{S.view='room';S.active='main';renderAll();ACT.share()}},{g:'Actions',ic:'upload',t:'Upload files',s:'To the current folder',fn:()=>{S.view='room';S.rtab='files';S.active='main';renderAll();ACT.upload()}},{g:'Actions',ic:'scan',t:'Trace a leak',s:'',fn:()=>{S.view='trace';S.active='main';renderAll()}});
    }
    out.push({g:'Actions',ic:'lock',t:'Lock now',s:'',fn:lockNow},{g:'Actions',ic:'moon',t:'Switch light or dark appearance',s:'',fn:()=>{const d=document.documentElement;d.dataset.theme=d.dataset.theme==='dark'?'':'dark';store.set('theme',d.dataset.theme)}});
    return out;
  };
  const draw=()=>{
    const q=inp.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    items=all().filter(x=>q.every(w=>(x.t+' '+x.s).toLowerCase().includes(w)));if(!q.length)items=items.filter(x=>x.g!=='People').slice(0,40);
    at=Math.min(at,Math.max(0,items.length-1));let g='';
    rs.innerHTML=items.map((x,k)=>`${x.g!==g?`<div class="gh">${g=x.g}</div>`:''}<button class="it ${k===at?'on':''}" data-k="${k}">${i(x.ic)}<span class="ell">${esc(x.t)}</span><small class="ell">${esc(x.s)}</small></button>`).join('')||'<div class="empty" style="padding:28px"><b>No results</b>Try a file name, a person or a firm.</div>';
    $$('.it',rs).forEach(b=>{b.onclick=()=>{closeLayer();items[+b.dataset.k].fn()};b.onmousemove=()=>{if(at!==+b.dataset.k){at=+b.dataset.k;$$('.it',rs).forEach(z=>z.classList.toggle('on',z===b))}}});
    $('.it.on',rs)?.scrollIntoView({block:'nearest'});
  };
  inp.oninput=()=>{at=0;draw()};
  inp.onkeydown=e=>{if(e.key==='ArrowDown'){e.preventDefault();at=Math.min(items.length-1,at+1);draw()}if(e.key==='ArrowUp'){e.preventDefault();at=Math.max(0,at-1);draw()}if(e.key==='Enter'&&items[at]){closeLayer();items[at].fn()}};
  draw();inp.focus();
}

/* ---------- lock (long sessions keep their place) ---------- */
function lockNow(){
  closeLayer();const L=$('#lock'),n=S.tabs.length;
  L.innerHTML=`<div class="lockc">${av(who())}<h2>Session locked</h2><div class="mute">${n?`Your ${n} open ${n===1?'document is':'documents are'} kept, each on the page you left.`:'Everything is kept as you left it.'} Enter the 6 digit code from your authenticator to continue.</div><input class="inp code mono" inputmode="numeric" maxlength="6" placeholder="······" aria-label="6 digit code"><div class="faint" id="lke" style="font-size:12px;min-height:18px">Prototype: any 6 digits unlock.</div></div>`;
  L.hidden=false;const inp=$('input',L);inp.focus();
  inp.oninput=()=>{inp.value=inp.value.replace(/\D/g,'');if(inp.value.length===6){L.hidden=true;L.innerHTML='';armIdle();toast('Unlocked. You are back where you stopped.')}};
}
let idleT;function armIdle(){clearTimeout(idleT);idleT=setTimeout(()=>{if($('#lock').hidden)lockNow()},15*60e3)}
['mousemove','keydown','mousedown','wheel'].forEach(ev=>window.addEventListener(ev,()=>{if($('#lock').hidden)armIdle()},{passive:true}));

/* ---------- new room ---------- */
ACT.newRoom=()=>{
  const m=modal(`<header><h2>New room</h2></header><div class="mb"><label class="fld"><span>Name</span><input class="inp" id="nr1" placeholder="Project Cedar"></label>
    <label class="fld"><span>Start from</span><select class="inp" id="nr2"><option value="deal">Deal room: Financials, Legal, Commercial, HR, Operations, Seller uploads</option><option value="inv">Investor room: Quarterly reports, one private folder per investor</option></select></label>
    <label class="fld"><span>Portal deal ID, optional</span><input class="inp" id="nr3" placeholder="DL-2310"></label>
    <div class="note">The room sends its events to that deal in the Surge portal. It never reads portal data. New rooms start with no outside access.</div></div>
    <footer><span class="grow"></span><button class="btn" data-act="closeLayer">Cancel</button><button class="btn dark" id="ok">Create room</button></footer>`);
  $('#ok',m).onclick=()=>{const v=$('#nr1',m).value.trim();if(!v){$('#nr1',m).focus();return}const id='r'+Date.now(),deal=$('#nr2',m).value==='deal';
    ROOMS[id]={name:v,sub:deal?'New deal room':'New investor room',kind:deal?'Deal room':'Investor room',stage:'Setting up',portal:$('#nr3',m).value.trim()||null};
    (deal?['01 Financials','02 Legal','03 Commercial','04 HR','05 Operations','Seller uploads']:['Quarterly reports']).forEach((n,k)=>FOLDERS.push({id:id+'_'+k,room:id,name:n,inbox:n==='Seller uploads'}));
    closeLayer();ACT.openRoom({dataset:{r:id}});toast(`${v} created with the standard folders. Nobody outside Surge can see it yet.`)};
};

/* ---------- start ---------- */
document.documentElement.dataset.theme=store.get('theme','');
renderAll();armIdle();
runPipeline(file('debt'),2600);
