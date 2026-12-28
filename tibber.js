/* Strømpriser fra Tibber, felles for startsiden og strømsiden.
   Nøkkelen limes inn på strømsiden og ligger bare i nettleseren på den enheten. Skriv den aldri inn her, siden denne filen er offentlig. */
const tibber=(()=>{
  const API='https://api.tibber.com/v1-beta/gql',MINUTE=60e3,HOUR=60*MINUTE;
  const read=k=>{try{return JSON.parse(localStorage.getItem(k))}catch(e){return null}};
  const write=(k,v)=>{try{localStorage.setItem(k,JSON.stringify(v))}catch(e){}};
  const account=()=>read('tibber_account');

  async function ask(query,variables,token){
    const r=await fetch(API,{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+(token||account().token)},body:JSON.stringify({query,variables})});
    const body=await r.json().catch(()=>({})),error=(body.errors||[])[0];
    if(r.status===401||error&&error.extensions&&error.extensions.code==='UNAUTHENTICATED')throw Object.assign(new Error('Ugyldig nøkkel'),{badKey:true});
    if(!r.ok||error||!body.data)throw new Error('Tibber svarte med feil '+r.status);
    return body.data;
  }
  /* Finner boligen og lagrer nøkkelen, men bare hvis den virker. Har kontoen flere boliger, velges den som har Pulse. */
  async function connect(token){
    const {viewer}=await ask('{viewer{homes{id features{realTimeConsumptionEnabled}currentSubscription{id}}}}',{},token);
    const live=h=>!!(h.features&&h.features.realTimeConsumptionEnabled);
    const homes=viewer.homes.filter(h=>h&&h.currentSubscription),home=homes.find(live)||homes[0];
    if(!home)throw Object.assign(new Error('Ingen bolig'),{noHome:true});
    disconnect();
    write('tibber_account',{token,home:home.id,live:live(home)});
  }
  function disconnect(){try{for(const k of ['tibber_account','tibber_prices','tibber_tried','tibber_peaks','tibber_seen','tibber_starts'])localStorage.removeItem(k)}catch(e){}}

  /* Én pris per time fra og med i dag: {time, price i øre}. */
  function prices(){
    const midnight=new Date().setHours(0,0,0,0);
    return account()?(read('tibber_prices')||[]).filter(p=>p.time>=midnight):[];
  }
  /* Prisene for i morgen kommer rundt kl. 13. Ellers er det nok å hente én gang i døgnet. */
  async function loadPrices(){
    if(!account())return;
    const now=new Date(),midnight=new Date(now).setHours(24,0,0,0),known=prices();
    if(known.some(p=>p.time>=midnight)||known.length&&now.getHours()<13)return;
    const wait=known.length?20*MINUTE:4*MINUTE,since=Date.now()-(read('tibber_tried')||0);
    if(since>=0&&since<wait)return;
    write('tibber_tried',Date.now());
    const {viewer}=await ask('query($home:ID!){viewer{home(id:$home){currentSubscription{priceInfo{today{total startsAt}tomorrow{total startsAt}}}}}}',{home:account().home});
    const info=viewer.home.currentSubscription.priceInfo,hours=new Map();
    for(const p of [...info.today,...info.tomorrow]){
      const time=Math.floor(Date.parse(p.startsAt)/HOUR)*HOUR;
      hours.set(time,[...(hours.get(time)||[]),p.total*100]);
    }
    write('tibber_prices',[...hours].map(([time,all])=>({time,price:all.reduce((a,b)=>a+b,0)/all.length})).sort((a,b)=>a.time-b.time));
  }
  const current=()=>prices().find(p=>p.time<=Date.now()&&p.time+HOUR>Date.now());
  /* Det strømmen koster til sammen, med mva. Alt er øre per kWh, bortsett fra beløpene per måned i kroner.
     norgespris: fast pris fra staten. paslag og abonnement: Tibber. dag, natt og kapasitet: nettleie fra Lnett. avgift: forbruksavgift og Enova.
     Satsene gjelder ett år om gangen. Mangler året her, vises ingen totalpris. Forbruk over 5000 kWh i måneden får ikke Norgespris og er ikke regnet med.
     Kilder: l-nett.no/nettleie/priser-og-vilkar-privat, tibber.com/no, elhub.no/stromkunde/norgespris */
  const RATES={
    2026:{norgespris:50,paslag:3.4,abonnement:49,dag:32,natt:17,avgift:8.91+1.25,kapasitet:[[2,150],[5,250],[10,400],[15,650],[20,900],[25,1150],[50,2150]]},
    2027:{norgespris:56.25,paslag:5.2,abonnement:49,dag:34.5,natt:19.5,avgift:9.15+1.25,kapasitet:[[2,165],[5,275],[10,440],[15,715],[20,990],[25,1265],[50,2365]]}
  };
  const rates=time=>RATES[new Date(time).getFullYear()];
  /* Helligdager har samme nettleie som natt og helg. Påsken regnes ut (Gauss/Butcher), og de bevegelige dagene følger den. */
  function holiday(d){
    const y=d.getFullYear(),a=y%19,b=Math.floor(y/100),c=y%100,e=(19*a+b-Math.floor(b/4)-Math.floor((b-Math.floor((b+8)/25)+1)/3)+15)%30;
    const l=(32+2*(b%4)+2*Math.floor(c/4)-e-c%4)%7,m=Math.floor((a+11*e+22*l)/451),n=e+l-7*m+114;
    const day=x=>Math.round(Date.UTC(x.getFullYear(),x.getMonth(),x.getDate())/864e5),easter=day(new Date(y,Math.floor(n/31)-1,n%31+1));
    return [-3,-2,0,1,39,49,50].includes(day(d)-easter)||['1.1','1.5','17.5','25.12','26.12'].includes(d.getDate()+'.'+(d.getMonth()+1));
  }
  const cheapGrid=time=>{const d=new Date(time);return d.getHours()<6||d.getHours()>=22||d.getDay()%6===0||holiday(d)};
  const grid=time=>{const r=rates(time);return r?(cheapGrid(time)?r.natt:r.dag)+r.avgift:null};
  const total=time=>{const r=rates(time);return r?r.norgespris+r.paslag+grid(time):null};
  /* Kapasitetsleddet følger snittet av de tre døgnene med høyest forbruk i én time. */
  function capacity(peaks,time){
    const r=rates(time),top=[...peaks].sort((a,b)=>b-a).slice(0,3);
    if(!r||!top.length)return null;
    const average=top.reduce((a,b)=>a+b,0)/top.length,step=r.kapasitet.findIndex(([below])=>average<below);
    return step<0?null:{average,from:step?r.kapasitet[step-1][0]:0,to:r.kapasitet[step][0],price:r.kapasitet[step][1]};
  }

  /* Høyeste time per døgn de siste 31 døgnene, som {døgnets start: kWh}. Hentes høyst én gang i timen.
     Tibber kan være sen med timene i dag, så det vi selv har sett fra Pulse, tas med. */
  const dayStart=t=>new Date(t).setHours(0,0,0,0);
  function dayPeaks(){
    const days={...(read('tibber_peaks')||{}).days};
    for(const [day,kwh] of Object.entries(read('tibber_seen')||{}))days[day]=Math.max(days[day]||0,kwh);
    const starts=read('tibber_starts')||{};
    for(const [start,used] of Object.entries(starts)){
      const time=Number(start)-HOUR,day=dayStart(time),before=time===day?0:starts[time];
      if(before!=null&&dayStart(Number(start))===day)days[day]=Math.max(days[day]||0,used-before);
    }
    return days;
  }
  let peaksTried=0;
  async function loadPeaks(){
    const known=read('tibber_peaks');
    if(!account()||!account().live||known&&Math.abs(Date.now()-known.at)<HOUR||Date.now()-peaksTried<10*MINUTE)return;
    peaksTried=Date.now();
    const {viewer}=await ask('query($home:ID!){viewer{home(id:$home){consumption(resolution:HOURLY,last:744){nodes{from consumption}}}}}',{home:account().home});
    keepPeaks(viewer.home.consumption.nodes.filter(n=>n&&n.consumption!=null).map(n=>({time:Date.parse(n.from),kwh:n.consumption})));
  }
  function keepPeaks(hours){
    const days={};
    for(const h of hours){const day=dayStart(h.time);days[day]=Math.max(days[day]||0,h.kwh)}
    write('tibber_peaks',{at:Date.now(),days});
  }
  function seen(time,kwh){
    const day=dayStart(time),old=read('tibber_seen')||{};
    if(kwh<=(old[day]||0))return;
    write('tibber_seen',Object.fromEntries([...Object.entries(old).filter(([d])=>day-d<4*24*HOUR&&d!=day),[day,kwh]]));
  }
  /* Hver måling fra Pulse sier hva døgnet er kommet til og hva som er brukt i timen, altså også hvor døgnet sto da timen begynte.
     Det lagres én gang per time. Da kan timene i dag vises uten å vente på Tibber. */
  function keepStart(d){
    if(d.accumulatedConsumption==null||d.accumulatedConsumptionLastHour==null)return;
    const time=Date.parse(d.timestamp),hour=Math.floor(time/HOUR)*HOUR,old=read('tibber_starts')||{};
    if(old[hour]!=null)return;
    const from=new Date(dayStart(time));from.setDate(from.getDate()-1);
    write('tibber_starts',Object.fromEntries([...Object.entries(old).filter(([h])=>h>=from.getTime()&&h<=time),[hour,Math.max(0,d.accumulatedConsumption-d.accumulatedConsumptionLastHour)]]));
  }
  /* Timene i døgnet som begynner på day, som {time, kwh, guess}. known er timene fra Tibber, d siste måling fra Pulse.
     guess: Pulse vet bare summen for flere timer, så den er fordelt likt på dem. Timer ingen kjenner, er ikke med. */
  function dayHours(day,known,d){
    const next=new Date(day);next.setDate(next.getDate()+1);
    const out=new Map(known.filter(h=>h.time>=day&&h.time<next).map(h=>[h.time,{time:h.time,kwh:h.kwh}]));
    const starts=new Map(Object.entries(read('tibber_starts')||{}).map(([h,k])=>[Number(h),k]).filter(([h])=>h>=day&&h<next));
    starts.set(day,0);
    const points=[...starts].sort((a,b)=>a[0]-b[0]);
    for(let i=1;i<points.length;i++){
      const [from,a]=points[i-1],[to,b]=points[i],missing=[];
      let rest=b-a;
      for(let t=from;t<to;t+=HOUR)if(out.has(t))rest-=out.get(t).kwh;else missing.push(t);
      for(const t of missing)out.set(t,{time:t,kwh:Math.max(0,rest/missing.length),guess:missing.length>1});
    }
    if(d&&d.accumulatedConsumptionLastHour!=null){const t=Math.floor(Date.parse(d.timestamp)/HOUR)*HOUR;if(t>=day&&t<next)out.set(t,{time:t,kwh:d.accumulatedConsumptionLastHour,now:true})}
    return [...out.values()].sort((a,b)=>a.time-b.time);
  }
  /* Hva timen koster ekstra i kapasitetsledd hvis den ender på kwh, sammenlignet med om den stoppet på used. 0 når trinnet blir det samme.
     Tidlig i måneden er det færre enn tre døgn å regne snitt av. Da fylles det på med en vanlig dag, så varselet ikke kommer for trinnet dere uansett havner på. */
  function extraCost(days,time,used,kwh){
    const today=dayStart(time),first=new Date(today).setDate(1);
    const before=Object.entries(days).map(([d,k])=>[Number(d),k]).filter(([d])=>d<today),all=before.map(([,k])=>k).sort((a,b)=>a-b);
    if(all.length<3)return 0;
    const month=before.filter(([d])=>d>=first).map(([,k])=>k);
    while(month.length<2)month.push(all[Math.floor(all.length/2)]);
    const price=k=>capacity([...month,Math.max(days[today]||0,k)],time),now=price(used),then=price(kwh);
    return now&&then?then.price-now.price:0;
  }
  /* Anslår hvor timen ender: det som alt er brukt, pluss snittet av de siste ti minuttene resten av timen. Slik gir ikke en vannkoker varsel.
     Gir {kwh, extra, until} når timen kan heve trinnet, ellers null. */
  function peakWatch(){
    let recent=[],warned=null;
    return d=>{
      if(!d||d.accumulatedConsumptionLastHour==null){recent=[];warned=null;return null}
      const time=Date.parse(d.timestamp),hour=Math.floor(time/HOUR)*HOUR,used=d.accumulatedConsumptionLastHour;
      seen(time,used);keepStart(d);
      recent=[...recent.filter(r=>r.time>time-10*MINUTE&&r.time<=time),{time,power:d.power}];
      if(time-recent[0].time<3*MINUTE||time-hour<10*MINUTE){if(warned!==hour)warned=null;return null}
      const average=recent.reduce((a,r)=>a+r.power,0)/recent.length/1000,kwh=used+average*(hour+HOUR-time)/HOUR;
      const days=dayPeaks();
      /* Litt slakk når varselet først er oppe, så det ikke blinker rundt grensen. */
      const extra=extraCost(days,time,used,kwh)||(warned===hour?extraCost(days,time,used,kwh*1.05):0);
      warned=extra>0?hour:null;
      return extra>0?{kwh,extra,until:hour+HOUR}:null;
    };
  }

  /* Sanntid fra Pulse. show får hver måling, eller null når den mangler. Forbindelsen skal bare være åpen mens siden vises,
     og ventetiden øker når Tibber ikke svarer. */
  function live(show,badKey=()=>{}){
    let socket=null,retry=null,silence=null,failures=0,run=0;
    function close(){
      run++;clearTimeout(retry);clearTimeout(silence);
      if(socket){socket.onclose=socket.onmessage=null;socket.close();socket=null}
    }
    function lost(mine){
      if(mine!==run)return;
      close();show(null);
      retry=setTimeout(open,Math.min(600e3,5e3*2**failures++)*(1+Math.random()/2));
    }
    async function open(){
      close();
      if(!account()||!account().live)return;
      const {token,home}=account(),mine=run;
      try{
        const {viewer}=await ask('{viewer{websocketSubscriptionUrl}}');
        if(mine!==run)return;
        const ws=socket=new WebSocket(viewer.websocketSubscriptionUrl,'graphql-transport-ws');
        const alive=()=>{clearTimeout(silence);silence=setTimeout(()=>lost(mine),60e3)};
        alive();
        ws.onopen=()=>ws.send(JSON.stringify({type:'connection_init',payload:{token}}));
        ws.onclose=()=>lost(mine);
        ws.onmessage=e=>{
          const m=JSON.parse(e.data);
          if(m.type==='connection_ack')ws.send(JSON.stringify({id:'1',type:'subscribe',payload:{query:'subscription($home:ID!){liveMeasurement(homeId:$home){timestamp power accumulatedConsumption accumulatedConsumptionLastHour accumulatedCost}}',variables:{home}}}));
          else if(m.type==='ping')ws.send('{"type":"pong"}');
          else if(m.type==='error'||m.type==='complete')lost(mine);
          else if(m.type==='next'&&m.payload.data&&m.payload.data.liveMeasurement){alive();failures=0;show(m.payload.data.liveMeasurement)}
        };
      }catch(e){if(mine!==run)return;if(e.badKey){close();show(null);badKey()}else lost(mine)}
    }
    return {start(){failures=0;open()},stop:close};
  }
  const power=w=>w<1000?Math.round(w)+' W':(w/1000).toLocaleString('nb-NO',{minimumFractionDigits:1,maximumFractionDigits:1})+' kW';
  const hour=t=>String(new Date(t).getHours()).padStart(2,'0');
  const ore=n=>Math.round(n)+' øre';
  return {account,ask,connect,disconnect,prices,loadPrices,current,rates,grid,total,capacity,hour,ore,power,live,loadPeaks,keepPeaks,dayPeaks,dayHours,extraCost,peakWatch,HOUR};
})();
