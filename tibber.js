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
  function disconnect(){try{for(const k of ['tibber_account','tibber_prices','tibber_tried'])localStorage.removeItem(k)}catch(e){}}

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
  /* De tre billigste timene på rad som ikke er over. Er forskjellen liten, er det ingenting å vente på. */
  function cheapest(){
    const left=prices().filter(p=>p.time+HOUR>Date.now());
    if(left.length<4)return null;
    const all=left.map(p=>p.price);
    if(Math.max(...all)-Math.min(...all)<10)return null;
    let best=null;
    for(let i=0;i+3<=left.length;i++){
      const sum=all[i]+all[i+1]+all[i+2];
      if(!best||sum<best.sum)best={sum,from:left[i].time,to:left[i+2].time+HOUR};
    }
    return best;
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
          if(m.type==='connection_ack')ws.send(JSON.stringify({id:'1',type:'subscribe',payload:{query:'subscription($home:ID!){liveMeasurement(homeId:$home){timestamp power accumulatedConsumption accumulatedCost}}',variables:{home}}}));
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
  function when({from,to}){
    if(from<=Date.now())return 'nå, til kl. '+hour(to);
    const start=new Date(from),tomorrow=start.getDate()!==new Date().getDate();
    return (tomorrow?start.getHours()<6?'i natt ':'i morgen ':'')+'kl. '+hour(from)+'–'+hour(to);
  }
  const ore=n=>Math.round(n)+' øre';
  return {account,ask,connect,disconnect,prices,loadPrices,current,cheapest,when,hour,ore,power,live,HOUR};
})();
