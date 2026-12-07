/* ---------- leak tracing mark ----------
   Two layers are drawn over every page a person sees:
   1. A visible tiled line with their email, a view code and the time (deterrent).
   2. A dot code: the 40-bit view code plus a 24-bit check, repeated in a 10 x 10 cell
      tile every 70 px, so any crop bigger than one tile holds a full copy.
   The decoder below is real: it is handed only the pixels of a crop, finds the dot grid,
   votes across every repeated tile, finds the tile origin from its sync row and column,
   and verifies the check bits before naming anyone. */
const MK={P:7,N:10,DOT:[47,91,234],A:0.05};
function codeBits(code){const b=[];for(const ch of code){const v=B32.indexOf(ch);for(let k=4;k>=0;k--)b.push(v>>k&1)}return b}
function checkBits(code){let x=hashStr('surge-vdr:'+code);x^=x>>>13;const b=[];for(let k=23;k>=0;k--)b.push(x>>>k&1);return b}
function bitsCode(b){let s='';for(let k=0;k<40;k+=5)s+=B32[b[k]<<4|b[k+1]<<3|b[k+2]<<2|b[k+3]<<1|b[k+4]];return s}
function tileOf(code){
  const N=MK.N,d=[...codeBits(code),...checkBits(code)],t=[...Array(N)].map(()=>Array(N).fill(0));
  for(let k=0;k<N;k++){t[0][k]=1;t[k][0]=1}
  for(let r=1;r<=8;r++)for(let c=1;c<=8;c++)t[r][c]=d[(r-1)*8+(c-1)];
  for(let r=1;r<=8;r++)t[r][9]=1-t[r][1];
  for(let c=1;c<=8;c++)t[9][c]=1-t[1][c];
  t[9][9]=0;return t;
}
function drawMark(cv,w,h,o){
  const s=o.scale||1;cv.width=Math.round(w*s);cv.height=Math.round(h*s);cv.style.width=w+'px';cv.style.height=h+'px';
  const x=cv.getContext('2d');x.setTransform(s,0,0,s,0,0);x.clearRect(0,0,w,h);
  const B=!!o.blend,ink=B?'255,255,255':'40,40,40';cv.style.mixBlendMode=B?'difference':'';
  if(o.text!==false){
    x.save();x.font='500 11px Helvetica,Arial,sans-serif';x.fillStyle=`rgba(${ink},${o.ta||0.05})`;
    x.translate(w/2,h/2);x.rotate(-0.34);
    const tw=x.measureText(o.label).width+56,R=Math.hypot(w,h)/2+40;
    for(let y=-R,row=0;y<R;y+=72,row++)for(let px=-R-(row%3)*tw/3;px<R;px+=tw)x.fillText(o.label,px,y);
    x.restore();
    x.font='7.5px Helvetica,Arial,sans-serif';x.fillStyle=`rgba(${ink},.32)`;
    const line=(o.label+'   ').repeat(Math.min(40,Math.ceil(w/Math.max(40,x.measureText(o.label+'   ').width))+1));
    x.fillText(line,8,h-9);x.fillText(line,-40,11);
  }
  if(o.dots!==false){
    const t=tileOf(o.code),{P,N,DOT}=MK;
    x.fillStyle=`rgba(${B?DOT.map(v=>255-v):DOT},${o.reveal?0.85:MK.A})`;
    for(let r=0,y=3;y<h-1;y+=P,r++)for(let c=0,px=3;px<w-1;px+=P,c++)if(t[r%N][c%N])x.fillRect(px,y,2,2);
  }
}
function decodeMark(img){
  const {width:w,height:hh,data:d}=img,{P,N}=MK,T=4;
  const on=(x,y)=>{const k=(y*w+x)*4;return d[k+3]*Math.max(0,d[k+2]-d[k])/255>T};
  if(w<P*N||hh<P*N)return{err:'small'};
  let best=0,bx=0,by=0;
  for(let oy=0;oy<P;oy++)for(let ox=0;ox<P;ox++){let s=0;for(let y=oy;y<hh;y+=P)for(let x=ox;x<w;x+=P)if(on(x,y))s++;if(s>best){best=s;bx=ox;by=oy}}
  if(best<20)return{err:'nomark'};
  const C=Math.floor((w-1-bx)/P)+1,Rr=Math.floor((hh-1-by)/P)+1;
  /* a leak often includes background beyond the page edge: keep only the block of rows and columns that carry dots */
  const g=[...Array(Rr)].map((_,j)=>[...Array(C)].map((_,k)=>on(bx+k*P,by+j*P)?1:0));
  const rowHas=g.map(r=>r.some(v=>v)),colHas=[...Array(C)].map((_,k)=>g.some(r=>r[k]));
  const j0=rowHas.indexOf(true),j1=rowHas.lastIndexOf(true),k0=colHas.indexOf(true),k1=colHas.lastIndexOf(true);
  const rows=j1-j0+1,cols=k1-k0+1;
  if(cols<N||rows<N)return{err:'small'};
  const one=[...Array(N)].map(()=>Array(N).fill(0)),tot=[...Array(N)].map(()=>Array(N).fill(0));
  for(let j=0;j<rows;j++)for(let k=0;k<cols;k++){tot[j%N][k%N]++;if(g[j0+j][k0+k])one[j%N][k%N]++}
  let agree=0;const maj=one.map((r,j)=>r.map((v,k)=>{const n=tot[j][k];agree+=Math.max(v,n-v)/n;return v*2>n?1:0}));
  const r0=maj.findIndex(r=>r.every(v=>v)),c0=[...Array(N).keys()].find(c=>maj.every(r=>r[c]));
  if(r0<0||c0===undefined)return{err:'nosync',cells:rows*cols};
  const t=[...Array(N)].map((_,r)=>[...Array(N)].map((_,c)=>maj[(r+r0)%N][(c+c0)%N]));
  const bits=[];for(let r=1;r<=8;r++)for(let c=1;c<=8;c++)bits.push(t[r][c]);
  const code=bitsCode(bits),ck=checkBits(code),ok=ck.every((v,k)=>v===bits[40+k]);
  return{code,ok,tile:t,copies:Math.floor(rows/N)*Math.floor(cols/N),cells:rows*cols,agree:agree/(N*N),err:ok?null:'check'};
}
