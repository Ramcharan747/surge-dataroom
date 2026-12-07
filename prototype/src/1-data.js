/* ---------- helpers ---------- */
const $=(s,r=document)=>r.querySelector(s), $$=(s,r=document)=>[...r.querySelectorAll(s)];
const h=html=>{const t=document.createElement('template');t.innerHTML=html.trim();return document.adoptNode(t.content.firstElementChild)};
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const NOW=new Date('2026-11-11T14:32:00Z');
const hrs=x=>new Date(NOW-x*36e5);
const fmtD=d=>d.toLocaleDateString('en-GB',{day:'numeric',month:'short',timeZone:'UTC'});
const fmtT=d=>d.toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit',timeZone:'UTC'});
const fmtDY=d=>d.toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric',timeZone:'UTC'});
const days=x=>new Date(+NOW+x*864e5);
const fmtDT=d=>fmtD(d)+' 2026, '+fmtT(d)+' UTC';
const ago=d=>{const m=Math.round((NOW-d)/6e4);return m<1?'just now':m<60?m+' min ago':m<1440?Math.round(m/60)+' h ago':Math.round(m/1440)+' d ago'};
const dur=s=>{s=Math.round(s);return s<60?s+' s':s<3600?Math.floor(s/60)+' min'+(s<600&&s%60?' '+(s%60)+' s':''):(s/3600).toFixed(1)+' h'};
const size=b=>b<1e6?Math.max(1,Math.round(b/1e3))+' KB':(b/1e6).toFixed(1)+' MB';
function rng(seed){let a=seed>>>0;return()=>{a|=0;a=a+0x6D2B79F5|0;let t=Math.imul(a^a>>>15,1|a);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}
const hashStr=s=>{let x=2166136261;for(const c of s){x^=c.charCodeAt(0);x=Math.imul(x,16777619)}return x>>>0};

const IC={
home:'<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>',
folder:'<path d="M3 6.5a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
file:'<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>',
pdf:'<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>',
xlsx:'<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M4 10h16M4 15h16M10 4v16"/>',
img:'<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m4 18 5-5 4 4 3-3 4 4"/>',
search:'<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
upload:'<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>',
download:'<path d="M12 4v12M7 11l5 5 5-5M4 20h16"/>',
userplus:'<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.4 3.2-5.5 6.5-5.5s5.9 2.1 6.5 5.5M19 8v6M16 11h6"/>',
users:'<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.4 3.2-5.5 6.5-5.5s5.9 2.1 6.5 5.5M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.8c2 .7 3.2 2.5 3.5 5.2"/>',
eye:'<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
eyeoff:'<path d="M4 4l16 16M10 6.2A9.6 9.6 0 0 1 12 6c6.4 0 10 6 10 6a17 17 0 0 1-3.2 3.8M6.4 7.9A17 17 0 0 0 2 12s3.6 6 10 6c1.5 0 2.9-.3 4.1-.8"/>',
lock:'<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
chev:'<path d="m9 6 6 6-6 6"/>', down:'<path d="m6 9 6 6 6-6"/>',
x:'<path d="M6 6l12 12M18 6 6 18"/>', check:'<path d="m5 12.5 4.5 4.5L19 7.5"/>',
more:'<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>',
clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
alert:'<path d="M12 4 2.5 20h19z"/><path d="M12 10v5M12 17.4v.4"/>',
shield:'<path d="M12 3 4.5 6v6c0 4.5 3.2 7.7 7.5 9 4.3-1.3 7.5-4.5 7.5-9V6z"/><path d="m9 12 2.2 2.2L15 10.5"/>',
activity:'<path d="M3 12h4l3-7 4 14 3-7h4"/>',
scan:'<path d="M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3M7 12h10"/>',
split:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16"/>',
plus:'<path d="M12 5v14M5 12h14"/>', minus:'<path d="M5 12h14"/>',
link:'<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
trash:'<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
msg:'<path d="M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-8l-5 4v-4H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z"/>',
mail:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
moon:'<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/>',
inbox:'<path d="M3 13 6 5h12l3 8v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><path d="M3 13h5l1 3h6l1-3h5"/>',
panel:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
thumbs:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
undo:'<path d="M4 9h10a6 6 0 0 1 0 12H8M4 9l4-4M4 9l4 4"/>',
copy:'<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
send:'<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
pause:'<path d="M8 5v14M16 5v14"/>', play:'<path d="M7 4v16l13-8z"/>',
list:'<path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01"/>',
grid:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
dotsq:'<circle cx="6" cy="6" r="1.3"/><circle cx="12" cy="6" r="1.3"/><circle cx="18" cy="6" r="1.3"/><circle cx="6" cy="12" r="1.3"/><circle cx="18" cy="12" r="1.3"/><circle cx="6" cy="18" r="1.3"/><circle cx="12" cy="18" r="1.3"/>',
fit:'<path d="M4 9V5a1 1 0 0 1 1-1h4M15 4h4a1 1 0 0 1 1 1v4M20 15v4a1 1 0 0 1-1 1h-4M9 20H5a1 1 0 0 1-1-1v-4"/>',
};
const i=(n,c='')=>`<svg class="i ${c}" viewBox="0 0 24 24" aria-hidden="true">${IC[n]||''}</svg>`;

/* ---------- people, groups, rooms ---------- */
const ORG={
  su:{name:'Surge Private Equity',dom:'surgepe.com',c:''},
  ng:{name:'Northgate Capital',dom:'northgatecap.example',c:'o1'},
  hr:{name:'Harbor Ridge Credit',dom:'harborridge.example',c:'o2'},
  tp:{name:'Tessellate Partners',dom:'tessellate.example',c:'o3'},
  af:{name:'Alder Family Office',dom:'alderfo.example',c:'o4'},
  wm:{name:'Willow Mechanical',dom:'willowmech.example',c:'o3'},
  ka:{name:'Kestrel Advisors',dom:'kestreladv.example',c:'o2'},
  fl:{name:'First Lakes Bank',dom:'firstlakes.example',c:'o1'},
  lp1:{name:'Marlow Holdings',dom:'marlowholdings.example',c:'o4'},
  lp2:{name:'Quill Ridge Trust',dom:'quillridge.example',c:'o2'},
};
const ME={id:'me',n:'Jim Bennett',org:'su',g:'staff',st:'active',ip:'203.0.113.24',dev:'Chrome 141, macOS'};
const STAFF=[ME,{id:'dw',n:'Dana Whitfield',org:'su',g:'staff',st:'active',ip:'203.0.113.25',dev:'Edge 141, Windows 11'}];
const PEOPLE=[
  {id:'jane',n:'Jane Okafor',org:'ng',g:'lenders',st:'active',last:0.4,ip:'198.51.100.17',dev:'Chrome 141, Windows 11'},
  {id:'marcus',n:'Marcus Bell',org:'ng',g:'lenders',st:'active',last:3,ip:'198.51.100.18',dev:'Edge 141, Windows 11'},
  {id:'priya',n:'Priya Raman',org:'hr',g:'lenders',st:'active',last:26,ip:'192.0.2.66',dev:'Safari 19, macOS'},
  {id:'daniel',n:'Daniel Wu',org:'tp',g:'coinv',st:'active',last:7,ip:'192.0.2.140',dev:'Chrome 141, macOS'},
  {id:'sofia',n:'Sofia Marin',org:'af',g:'coinv',st:'invited',last:null,ip:'',dev:''},
  {id:'tom',n:'Tom Reyes',org:'wm',g:'seller',st:'active',last:20,ip:'203.0.113.90',dev:'Chrome 141, Windows 11'},
  {id:'erin',n:'Erin Cole',org:'ka',g:'seller',st:'active',last:49,ip:'203.0.113.151',dev:'Safari 19, iPadOS'},
  {id:'owen',n:'Owen Hart',org:'fl',g:'h_lenders',st:'active',last:30,ip:'192.0.2.9',dev:'Chrome 141, Windows 11'},
  {id:'ines',n:'Ines Marlow',org:'lp1',g:'lp_marlow',st:'active',last:70,ip:'192.0.2.77',dev:'Safari 19, macOS'},
  {id:'ravi',n:'Ravi Quill',org:'lp2',g:'lp_quill',st:'active',last:120,ip:'192.0.2.201',dev:'Chrome 141, macOS'},
];
const GONE=[];
const email=p=>p.em||p.n.toLowerCase().replace(/[^a-z ]/g,'').replace(' ','.')+'@'+ORG[p.org].dom;
const init=n=>n.split(' ').map(w=>w[0]).slice(0,2).join('').toUpperCase();
const person=id=>STAFF.find(p=>p.id===id)||PEOPLE.find(p=>p.id===id)||GONE.find(p=>p.id===id);
const INV={jane:21,marcus:21,priya:19,daniel:14,sofia:1.2,tom:30,erin:30,owen:25,ines:200,ravi:200};
PEOPLE.forEach(p=>{p.inv=INV[p.id]||1;p.terms=p.st==='active'?p.inv-0.4:null});
const av=(p,c='')=>`<span class="av ${c} ${ORG[p.org].c}">${init(p.n)}</span>`;

const GROUPS=[
  {id:'lenders',room:'willow',name:'Lenders',exp:30,nda:true},
  {id:'coinv',room:'willow',name:'Co-investors',exp:60,nda:true},
  {id:'seller',room:'willow',name:'Seller and advisors',exp:90,nda:false},
  {id:'h_lenders',room:'harbor',name:'Lenders',exp:30,nda:true},
  {id:'lp_marlow',room:'fund',name:'Marlow Holdings',exp:365,nda:false},
  {id:'lp_quill',room:'fund',name:'Quill Ridge Trust',exp:365,nda:false},
];
const group=id=>GROUPS.find(g=>g.id===id);
const members=g=>PEOPLE.filter(p=>p.g===g);
const ROOMS={
  willow:{name:'Project Willow',sub:'Willow Mechanical Services, commercial HVAC, Dallas TX',kind:'Deal room',stage:'Diligence',portal:'DL-2291'},
  harbor:{name:'Project Harbor',sub:'Harbor Fleet Wash, fleet services, Houston TX',kind:'Deal room',stage:'LOI signed',portal:'DL-2304'},
  fund:{name:'Investor reports',sub:'Quarterly reports and each investor\'s own statements',kind:'Investor room',stage:'Open',portal:null},
};
const FOLDERS=[
  {id:'fin',room:'willow',name:'01 Financials'},{id:'legal',room:'willow',name:'02 Legal'},
  {id:'comm',room:'willow',name:'03 Commercial'},{id:'hrf',room:'willow',name:'04 HR'},
  {id:'ops',room:'willow',name:'05 Operations'},{id:'inbox',room:'willow',name:'Seller uploads',inbox:true},
  {id:'h_fin',room:'harbor',name:'01 Financials'},{id:'h_legal',room:'harbor',name:'02 Legal'},
  {id:'f_q',room:'fund',name:'Quarterly reports'},{id:'f_marlow',room:'fund',name:'Marlow Holdings (private)'},{id:'f_quill',room:'fund',name:'Quill Ridge Trust (private)'},
];
const folder=id=>FOLDERS.find(f=>f.id===id);
const LEVELS={none:'No access',view:'View only',dl:'Download, marked copy',orig:'Download original',up:'Upload only'};
const LSHORT={none:'None',view:'View',dl:'Marked download',orig:'Original',up:'Upload'};
const PERM={
  'fin:lenders':'view','fin:coinv':'dl','legal:lenders':'view','legal:coinv':'view',
  'comm:lenders':'view','comm:coinv':'dl','ops:coinv':'view','inbox:seller':'up',
  'h_fin:h_lenders':'view','h_legal:h_lenders':'view',
  'f_q:lp_marlow':'dl','f_q:lp_quill':'dl','f_marlow:lp_marlow':'dl','f_quill:lp_quill':'dl',
};
const level=(f,g)=>PERM[f+':'+g]||'none';

/* ---------- files ---------- */
let FILES=[
  {id:'cim',folder:'fin',name:'Confidential Information Memorandum.pdf',type:'pdf',pages:12,bytes:2.41e6,mod:52,by:'me',status:'pub',ver:3},
  {id:'fy',folder:'fin',name:'FY2022 to FY2024 financials.xlsx',type:'xlsx',pages:2,bytes:184e3,mod:50,by:'me',status:'pub',ver:2},
  {id:'ttm',folder:'fin',name:'Monthly P&L, TTM October 2026.xlsx',type:'xlsx',pages:1,bytes:96e3,mod:22,by:'tom',status:'pub',ver:1,isnew:true},
  {id:'qoe',folder:'fin',name:'Quality of earnings, draft.pdf',type:'pdf',pages:5,bytes:1.12e6,mod:5,by:'me',status:'unpub',ver:1},
  {id:'tax',folder:'fin',name:'Federal tax return 2023.pdf',type:'pdf',pages:4,bytes:3.86e6,mod:74,by:'tom',status:'pub',ver:1,repaired:true,scan:true},
  {id:'debt',folder:'fin',name:'Debt schedule.pdf',type:'pdf',pages:3,bytes:402e3,mod:0.02,by:'me',status:'checking',ver:1,step:2},
  {id:'cust10',folder:'legal',name:'Top 10 customer contracts.pdf',type:'pdf',pages:6,bytes:5.2e6,mod:96,by:'erin',status:'pub',ver:1,scan:true},
  {id:'nda',folder:'legal',name:'NDA, executed.pdf',type:'pdf',pages:3,bytes:310e3,mod:300,by:'me',status:'pub',ver:1},
  {id:'lease',folder:'legal',name:'Lease, Dallas headquarters.pdf',type:'pdf',pages:0,bytes:2.9e6,mod:20,by:'tom',status:'blocked',ver:1,reason:'Password protected. Ask the sender for an unlocked copy.'},
  {id:'org',folder:'legal',name:'Legal entity chart.png',type:'img',pages:1,bytes:220e3,mod:120,by:'me',status:'pub',ver:1},
  {id:'custl',folder:'comm',name:'Customer list, names removed.xlsx',type:'xlsx',pages:1,bytes:77e3,mod:60,by:'me',status:'pub',ver:1},
  {id:'pipe',folder:'comm',name:'Sales pipeline and backlog.pdf',type:'pdf',pages:4,bytes:640e3,mod:60,by:'erin',status:'pub',ver:1},
  {id:'census',folder:'hrf',name:'Employee census.xlsx',type:'xlsx',pages:1,bytes:132e3,mod:90,by:'tom',status:'unpub',ver:1},
  {id:'fleet',folder:'ops',name:'Fleet and equipment list.xlsx',type:'xlsx',pages:1,bytes:88e3,mod:100,by:'tom',status:'pub',ver:1},
  {id:'ar',folder:'inbox',name:'AR aging, October 2026.xlsx',type:'xlsx',pages:1,bytes:64e3,mod:20,by:'tom',status:'review',ver:1},
  {id:'ins',folder:'inbox',name:'Insurance certificates.pdf',type:'pdf',pages:3,bytes:1.7e6,mod:20.5,by:'tom',status:'review',ver:1,scan:true},
  {id:'h_cim',folder:'h_fin',name:'Management presentation.pdf',type:'pdf',pages:5,bytes:3.3e6,mod:200,by:'me',status:'pub',ver:1},
  {id:'h_fy',folder:'h_fin',name:'Financial statements FY2023 to FY2025.xlsx',type:'xlsx',pages:1,bytes:150e3,mod:190,by:'me',status:'pub',ver:1},
  {id:'h_loi',folder:'h_legal',name:'Letter of intent, signed.pdf',type:'pdf',pages:3,bytes:280e3,mod:150,by:'me',status:'pub',ver:1},
  {id:'f_q3',folder:'f_q',name:'Q3 2026 investor report.pdf',type:'pdf',pages:5,bytes:1.9e6,mod:260,by:'me',status:'pub',ver:1},
  {id:'f_q2',folder:'f_q',name:'Q2 2026 investor report.pdf',type:'pdf',pages:5,bytes:1.8e6,mod:2400,by:'me',status:'pub',ver:1},
  {id:'f_m1',folder:'f_marlow',name:'Capital account statement, Q3 2026.pdf',type:'pdf',pages:3,bytes:210e3,mod:250,by:'me',status:'pub',ver:1},
  {id:'f_r1',folder:'f_quill',name:'Capital account statement, Q3 2026.pdf',type:'pdf',pages:3,bytes:214e3,mod:250,by:'me',status:'pub',ver:1},
];
const file=id=>FILES.find(f=>f.id===id);
const roomOf=f=>folder(f.folder).room;
const filesIn=fo=>FILES.filter(f=>f.folder===fo);
const idx=f=>{const fo=folder(f.folder);const n=FOLDERS.filter(x=>x.room===fo.room).indexOf(fo)+1;return n+'.'+(filesIn(f.folder).indexOf(f)+1)};
const canSee=(f,g)=>f.status==='pub'&&['view','dl','orig'].includes(level(f.folder,g));
const STEPS=['Identify file type','Virus scan','Validate structure','Remove scripts and attachments','Render pages'];
function sha(f){const r=rng(hashStr(f.id+f.name));let s='';for(let k=0;k<64;k++)s+='0123456789abcdef'[r()*16|0];return f.sha||s}

/* ---------- view sessions (who opened what, page by page) ---------- */
const B32='0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const _cr=rng(77);
const newCode=()=>{let s='';for(let k=0;k<8;k++)s+=B32[_cr()*32|0];return s};
const codeFmt=c=>c.slice(0,4)+'-'+c.slice(4);
let SESS=[];
(function seedSessions(){
  const r=rng(2026);
  const add=(user,doc,hoursAgo,pages)=>{const p=person(user);SESS.push({code:newCode(),user,doc,at:hrs(hoursAgo),ip:p.ip,dev:p.dev,pages})};
  add('jane','cim',49,{1:9,2:14,3:96,4:71,5:44,6:38,7:122,8:310,9:268,10:35,11:52,12:12});
  add('jane','cim',0.4,{3:31,8:214,9:147});
  add('marcus','cim',3,{1:3,2:2,3:4,4:3,5:2,6:3,7:3,8:5,9:4,10:2,11:3,12:2});
  add('priya','cim',26,{1:6,3:88,4:40,7:64,8:181,9:92});
  add('daniel','cim',7,{1:5,3:120,4:95,5:61,6:70,7:44,8:143,9:201,10:88,11:132});
  for(const f of FILES){
    if(f.id==='cim'||f.status!=='pub')continue;
    for(const p of PEOPLE){
      if(p.st!=='active'||!canSee(f,p.g)||r()<0.45)continue;
      const pages={};for(let k=1;k<=Math.max(1,f.pages);k++)if(r()<0.8)pages[k]=5+Math.round(r()*(p.id==='marcus'?4:110));
      add(p.id,f.id,(p.last||10)+r()*30,pages);
    }
  }
})();
const sessFor=doc=>SESS.filter(s=>s.doc===doc);
const secs=s=>Object.values(s.pages).reduce((a,b)=>a+b,0);
function engagement(doc){
  const by={};
  for(const s of sessFor(doc)){const e=by[s.user]||(by[s.user]={user:s.user,secs:0,pages:new Set(),last:s.at});e.secs+=secs(s);Object.keys(s.pages).forEach(p=>e.pages.add(+p));if(s.at>e.last)e.last=s.at}
  return Object.values(by).sort((a,b)=>b.secs-a.secs);
}

/* ---------- requests and activity log ---------- */
let REQS=[
  {id:'r1',room:'willow',item:'AR aging as of 31 October',to:'tom',folder:'fin',due:'12 Nov',status:'received',file:'ar'},
  {id:'r2',room:'willow',item:'Certificates of insurance',to:'tom',folder:'legal',due:'12 Nov',status:'received',file:'ins'},
  {id:'r3',room:'willow',item:'Unlocked copy of the Dallas lease',to:'tom',folder:'legal',due:'14 Nov',status:'requested'},
  {id:'r4',room:'willow',item:'Technician headcount by branch',to:'erin',folder:'hrf',due:'17 Nov',status:'requested'},
  {id:'r5',room:'willow',item:'Trailing twelve month P&L',to:'tom',folder:'fin',due:'6 Nov',status:'accepted',file:'ttm'},
];
let EVENTS=[];
const logEv=(type,who,text,room='willow',at=NOW,extra={})=>EVENTS.unshift({type,who,text,room,at,...extra});
(function seedEvents(){
  const ev=[];
  for(const s of SESS){const f=file(s.doc);const n=Object.keys(s.pages).length;ev.push({type:'view',who:s.user,text:`Viewed ${f.name}`,detail:`${n} of ${Math.max(1,f.pages)} ${f.type==='xlsx'?'sheets':'pages'}`,secs:secs(s),room:roomOf(f),at:s.at,code:s.code,doc:s.doc})}
  ev.push({type:'download',who:'daniel',text:'Downloaded marked copy of FY2022 to FY2024 financials.xlsx',detail:'Copy stamped to Daniel Wu',room:'willow',at:hrs(6.5)});
  ev.push({type:'upload',who:'tom',text:'Uploaded 2 files to Seller uploads',detail:'Both passed checks, waiting for review',room:'willow',at:hrs(20)});
  ev.push({type:'upload',who:'tom',text:'Upload blocked: Lease, Dallas headquarters.pdf',detail:'Password protected',room:'willow',at:hrs(20.2)});
  ev.push({type:'access',who:'me',text:'Invited Sofia Marin to Co-investors',detail:'Download, marked copy. Expires in 60 days',room:'willow',at:hrs(28)});
  ev.push({type:'access',who:'me',text:'Published Monthly P&L, TTM October 2026.xlsx',detail:'Visible to Lenders and Co-investors',room:'willow',at:hrs(22)});
  ev.push({type:'access',who:'me',text:'Changed 04 HR to No access for all outside groups',detail:'',room:'willow',at:hrs(90)});
  EVENTS=ev.sort((a,b)=>b.at-a.at);
})();

/* ---------- comments: every thread says who can see it ---------- */
let THREADS=[
  {id:'t1',room:'willow',doc:'cim',page:8,vis:{type:'org',id:'ng'},by:'jane',at:hrs(26),text:'Can you share the monthly revenue split behind the FY2024 figures?',replies:[{by:'me',at:hrs(22),text:'Yes. The monthly P&L for the trailing twelve months is now in 01 Financials.'}],resolved:false},
  {id:'t2',room:'willow',doc:'cim',page:9,vis:{type:'internal'},by:'me',at:hrs(30),text:'Owner compensation add-back looks high against the tax return. Check before the lender call.',replies:[{by:'dw',at:hrs(27),text:'Agreed. I will tie it to the 2023 return this week.'}],resolved:false},
  {id:'t3',room:'willow',doc:'cim',page:7,vis:{type:'org',id:'tp'},by:'daniel',at:hrs(6.8),text:'Is the agreement with Customer A up for renewal in 2027?',replies:[],resolved:false},
  {id:'t4',room:'willow',doc:null,page:null,vis:{type:'group',id:'lenders'},by:'me',at:hrs(46),text:'Management meetings are planned for early December. We will post the available slots here.',replies:[],resolved:false},
  {id:'t5',room:'willow',doc:'fy',page:null,vis:{type:'internal'},by:'dw',at:hrs(40),text:'Deferred revenue needs a roll-forward from the seller before we rely on this balance sheet.',replies:[],resolved:false},
  {id:'t6',room:'willow',doc:null,page:null,vis:{type:'internal'},by:'dw',at:hrs(88),text:'Do not open 04 HR to anyone until the LOI is signed.',replies:[],resolved:false},
  {id:'t7',room:'willow',doc:'pipe',page:2,vis:{type:'org',id:'hr'},by:'priya',at:hrs(25),text:'What share of the backlog is under signed contract?',replies:[{by:'me',at:hrs(23),text:'About 70%. The rest is verbal awards expected to sign this quarter.'}],resolved:true},
];
