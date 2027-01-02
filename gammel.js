/* Gjør at sidene virker på gamle nettlesere, først og fremst iPad mini med iOS 12 (Safari 12). Nyere nettlesere hopper over nesten alt.
   Skal stå rett etter </style> i alle sidene, så stilen er rettet før noe vises.
   Selve skrivemåten i skriptene kan ikke rettes herfra: bruk aldri ?. eller ?? i sidene, for da stopper hele skriptet på iOS 12. */
(function(){
/* --- Funksjoner som mangler --- */
function add(o,name,f){if(!o[name])Object.defineProperty(o,name,{value:f,writable:true,configurable:true})}
add(Element.prototype,'replaceChildren',function(){while(this.firstChild)this.removeChild(this.firstChild);this.append.apply(this,arguments)});
add(Object,'hasOwn',(o,k)=>Object.prototype.hasOwnProperty.call(o,k));
add(Promise,'allSettled',list=>Promise.all([...list].map(p=>Promise.resolve(p).then(value=>({status:'fulfilled',value}),reason=>({status:'rejected',reason})))));
add(Array.prototype,'findLastIndex',function(f){for(let i=this.length-1;i>=0;i--)if(f(this[i],i,this))return i;return -1});
add(String.prototype,'matchAll',function(re){const found=[],r=new RegExp(re.source,re.flags);let m;while(m=r.exec(this)){found.push(m);if(!m[0])r.lastIndex++}return found[Symbol.iterator]()});
if(window.AbortSignal)add(AbortSignal,'timeout',ms=>{const c=new AbortController();setTimeout(()=>c.abort(),ms);return c.signal});
add(window,'createImageBitmap',blob=>new Promise((done,fail)=>{
  const i=new Image(),url=URL.createObjectURL(blob);
  i.onload=()=>{URL.revokeObjectURL(url);done(i)};i.onerror=()=>{URL.revokeObjectURL(url);fail(new Error('Bildet kunne ikke leses'))};i.src=url;
}));
/* Ser etter ny størrelse to ganger i sekundet. Det holder for grafene våre. */
add(window,'ResizeObserver',function(f){
  const seen=new Map(),look=()=>{let changed=false;seen.forEach((old,e)=>{const now=e.clientWidth+'x'+e.clientHeight;if(now!==old){seen.set(e,now);changed=true}});if(changed)f()};
  this.observe=e=>{if(!seen.size)setInterval(look,500);seen.set(e,'');setTimeout(look)};
});

/* --- Stil --- */
const probe=document.createElement('div');
probe.style.cssText='display:flex;flex-direction:column;row-gap:1px;position:absolute;visibility:hidden';
probe.append(document.createElement('i'),document.createElement('i'));
document.documentElement.append(probe);
const flexGap=probe.scrollHeight===1;probe.remove();

/* Deler «a, b(c, d)» ved kommaene som ikke står i parentes. */
function split(s){
  const parts=[''];let depth=0;
  for(const c of s){if(c==='(')depth++;if(c===')')depth--;if(c===','&&!depth)parts.push('');else parts[parts.length-1]+=c}
  return parts.map(p=>p.trim());
}
/* clamp(a,b,c) er det samme som max(a,min(b,c)). */
function unclamp(css){
  for(let at;(at=css.lastIndexOf('clamp('))>=0;){
    let end=at+6,depth=1;
    while(depth&&end<css.length){if(css[end]==='(')depth++;if(css[end]===')')depth--;end++}
    const [low,mid,high]=split(css.slice(at+6,end-1));
    css=css.slice(0,at)+'max('+low+',min(('+mid+'),'+high+'))'+css.slice(end);
  }
  return css;
}
const value=(body,name)=>{const m=body.match(new RegExp('(?:^|[;\\s])'+name+'\\s*:\\s*([^;]+)'));return m?m[1].trim():''};
/* Avstand mellom delene i en flex-boks blir marger på delene. De står før resten av stilen, så sidens egne marger vinner. */
const boxes={};
function gaps(selectors,body){
  let out='';
  for(const s of selectors){
    const key=s.split(' ').pop(),box=boxes[s]||Object.assign({},boxes[key]),display=value(body,'display');
    /* Noen bokser er display:none til de åpnes, så alt som ikke er grid, regnes som flex. */
    if(display)box.grid=/grid/.test(display);
    const direction=value(body,'flex-direction'),turned=!!direction&&!!box.gap&&/column/.test(direction)!==!!box.column;
    if(direction)box.column=/column/.test(direction);
    if(value(body,'flex-wrap'))box.wrap=value(body,'flex-wrap')==='wrap';
    const gap=value(body,'gap')||(value(body,'column-gap')&&'0px '+value(body,'column-gap'));
    if(gap)box.gap=gap;
    boxes[s]=box;if(!boxes[key])boxes[key]=box;
    if(box.grid||!gap&&!turned)continue;
    const sizes=box.gap.match(/(?:[^\s(]|\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\))+/g).map(n=>n==='0'?'0px':n),row=sizes[0],col=sizes[1]||row;
    if(box.wrap)out+=s+'>*{margin:calc('+row+'/2) calc('+col+'/2)}';
    else{
      const side=box.column?'margin-top:':'margin-left:';
      out+=s+'>*+*{'+side+(box.column?row:col)+(turned?box.column?';margin-left:0':';margin-top:0':'')+'}'+s+'>[hidden]:first-child+*{'+side+'0}';
    }
  }
  return out;
}
const still=[]; /* Det som har touch-action:none: siden skal ikke rulle når fingeren flyttes der. */
function fix(css){
  let margins='',media='';
  css=unclamp(css.replace(/\/\*[\s\S]*?\*\//g,'')).replace(/\b(\d+)[ds]vh\b/g,'$1vh');
  css=css.replace(/([^{}]*)\{([^{}]*)\}|([^{}]*)\{|\}/g,(all,selector,body,open)=>{
    if(open!==undefined){media=open.trim();if(/^@media/.test(media))margins+=media+'{';return all}
    if(selector===undefined){if(/^@media/.test(media))margins+='}';media='';return all}
    if(/^@(?!media)/.test(media)||/^\s*@/.test(selector))return all;
    /* Ett ukjent ledd gjør at hele regelen faller bort, så det tas ut. */
    const known=split(selector).filter(s=>!/:focus-visible|:has\(/.test(s));
    if(!known.length)return '';
    if(/touch-action:\s*none/.test(body))still.push(...known.filter(s=>!/::|input/.test(s)));
    if(!flexGap)margins+=gaps(known,body);
    body=body.replace(/(^|[;\s])inset:([^;]+)/,(m,before,v)=>before+'top:'+v+';right:'+v+';bottom:'+v+';left:'+v);
    return known.join(',')+'{'+body+'}';
  });
  return [margins,css];
}
if(!CSS.supports('inset','0')||!CSS.supports('width','clamp(1px,2px,3px)')||!flexGap){
  document.documentElement.classList.add('gammel');
  for(const style of document.querySelectorAll('style')){const [margins,css]=fix(style.textContent);style.textContent=margins+'\n'+css}
}

/* --- Det som er eget for iOS 12 og eldre --- */
if(window.PointerEvent)return;
/* Spotifys spiller i nettleseren trenger en nyere Safari enn denne. jukebox.html og spotify.html sier fra. */
window.noSpotifyPlayer=true;

/* Rammer kan ikke rulles på iOS 12, så siden i rammen må rulle inne i seg selv. Startsiden gir rammen fast størrelse. */
if(frameElement){
  const s=document.createElement('style');
  s.textContent=document.title==='Musikk'?'nav,main{-webkit-overflow-scrolling:touch}'
    :'html{height:100%;overflow:hidden}html body{height:100%;min-height:0;overflow-x:hidden;overflow-y:scroll;-webkit-overflow-scrolling:touch}body>*{flex-shrink:0;flex-basis:auto}';
  document.head.append(s);
  window.scrollTo=(x,y)=>{if(document.body)document.body.scrollTop=typeof x==='object'?x.top:y};
}

/* Pekerhendelser laget av berøringer. */
const TYPES=['pointerdown','pointermove','pointerup','pointercancel','pointerleave'],handlers=new WeakMap();
for(const type of TYPES)Object.defineProperty(HTMLElement.prototype,'on'+type,{configurable:true,
  get(){const h=handlers.get(this);return h&&h[type]||null},
  set(f){
    let h=handlers.get(this);if(!h)handlers.set(this,h={});
    if(!(type in h))this.addEventListener(type,e=>{if(h[type])h[type].call(this,e)});
    h[type]=f;
  }});
for(const name of ['setPointerCapture','releasePointerCapture'])add(Element.prototype,name,()=>{});
function send(target,type,touch,bubbles){
  const e=new Event(type,{bubbles,cancelable:true});
  for(const k of ['clientX','clientY','pageX','pageY','screenX','screenY'])e[k]=touch[k];
  e.pointerId=touch.identifier+2;e.pointerType='touch';e.button=type==='pointermove'?-1:0;e.buttons=/up|cancel|leave/.test(type)?0:1;e.isPrimary=true;
  target.dispatchEvent(e);
}
const each=(e,type)=>{for(const t of [...e.changedTouches]){
  send(t.target,type,t,true);
  if(/up|cancel/.test(type))for(let n=t.target;n&&n.nodeType===1;n=n.parentNode)send(n,'pointerleave',t,false);
}};
const on=(name,f)=>document.addEventListener(name,f,{capture:true,passive:false});
on('touchstart',e=>each(e,'pointerdown'));
on('touchmove',e=>{
  if(still.length&&e.target.closest&&e.target.closest(still.join(','))&&e.target.tagName!=='INPUT'&&e.cancelable)e.preventDefault();
  each(e,'pointermove');
});
on('touchend',e=>each(e,'pointerup'));
on('touchcancel',e=>each(e,'pointercancel'));
})();
