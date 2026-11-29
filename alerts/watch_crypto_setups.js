// Continuous read-only Binance USDⓈ-M scanner. macOS delivers signal notifications.
const {execFile}=require('node:child_process');
const {createEngine}=require('../core/engine.js');
const {openMarketChannel}=require('../core/live-feed.js');
const {createVolumeProfile}=require('../core/volume-profile.js');
const {createProfileScanner}=require('../core/profile-confirmation.js');
const fs=require('node:fs');
const path=require('node:path');
const {trackSignal,trackTrade,exitText}=require('./crypto_exits.js');
const {fetchDailyContext,confirmSwing}=require('../core/swing.js');

function cryptoScanner(symbol){
  const engine=createEngine({recordTicks:false});
  const times={trade:0,depth:0};
  const ids={trade:0,depth:0};
  const quote={price:null,priceTime:0};
  const profile=createVolumeProfile(), scanner=createProfileScanner();
  let book=null, profileStatus='Building 30-minute profile';
  function reset(now=Date.now()){
    if(!times.trade && !times.depth)return;
    engine.resetContinuity();
    profile.gap(now);
    scanner.process({type:'gap',t:now},{});
    profileStatus='Building 30-minute profile after feed gap';
    book=null;
    times.trade=times.depth=0;
  }
  function receive(d,now=Date.now(),onLiveTrade){
    if(d.s!==symbol)return [];
    const trade=d.e==='aggTrade';
    if(!trade && d.e!=='depthUpdate')return [];
    const kind=trade?'trade':'depth',id=trade?d.a:d.u;
    if(!Number.isSafeInteger(id) || id<=ids[kind])return [];
    if(trade && ids.trade && id!==ids.trade+1)reset(now);
    ids[kind]=id;
    if(!Number.isSafeInteger(d.T) || d.T-now>500){reset(now);return [];}
    const latest=d.T>=times[kind];
    if(!trade && !latest)return [];

    let event,signals;
    if(trade){
      const price=Number(d.p),qty=Number(d.q);
      if(!Number.isFinite(price) || !Number.isFinite(qty) || price<=0 || qty<=0 || typeof d.m!=='boolean'){
        reset(now);return [];
      }
      event={type:'trade',t:d.T,price,qty,sell:d.m};
      if(latest){quote.price=price;quote.priceTime=d.T;}
      profile.trade(d.T,price,qty);
      signals=engine.trade(d.T,price,qty,d.m);
    }else{
      const ladder=rows=>(rows || []).map(([p,q])=>[+p,+q]).filter(([p,q])=>Number.isFinite(p)&&Number.isFinite(q)&&p>0&&q>0);
      const bids=ladder(d.b),asks=ladder(d.a);
      if(!bids.length || !asks.length || bids[0][0]>=asks[0][0]){reset(now);return [];}
      event={type:'depth',t:d.T,bids,asks};
      book=event;
      signals=engine.depth(d.T,bids,asks);
    }
    if(latest)times[kind]=d.T;
    // Keep the live scanner on one clock when accepted exchange events lead local time slightly.
    const clock=Math.max(now,times.trade,times.depth);
    const fresh=times.trade>0 && times.depth>0 && clock-Math.min(times.trade,times.depth)<=1500;
    if(trade && latest && fresh)onLiveTrade?.(quote.price,d.T);
    const snapshot=profile.read(d.T,30,engine.o.bucket);
    const confirmations=scanner.process(event,{signals,profile:snapshot,minutes:30,live:true,now:clock,fresh});
    profileStatus=scanner.status(clock,snapshot,30,fresh);
    return confirmations.map(c=>({...c,entry:c.dir>0?book.asks[0][0]:book.bids[0][0],quoteTime:book.t}));
  }
  return {receive,reset,times,quote,get status(){return profileStatus;}};
}

function manualTicket(symbol,c,tick,{stopPct,targetPct}){
  if(!Number.isFinite(tick) || tick<=0 || ![stopPct,targetPct].every(p=>Number.isFinite(p)&&p>=0.01&&p<=99)){
    throw Error('Invalid tick size or stop/target percentages');
  }
  const entryTicks=Math.round(c.entry/tick);
  const distance=pct=>Math.max(1,Math.round(entryTicks*pct/100));
  const price=ticks=>Number((ticks*tick).toFixed(8));
  const stop=price(entryTicks-c.dir*distance(stopPct)),target=price(entryTicks+c.dir*distance(targetPct));
  if(stop<=0 || target<=0)throw Error('Stop or target is outside the positive price range');
  return {symbol,side:c.dir>0?'BUY':'SELL',entry:c.entry,stop,target,quoteTime:c.quoteTime,
    confirmedAt:c.t,level:c.level,levelPrice:c.levelPrice,action:c.action,trigger:c.flow.type};
}

function ticketText(ticket){
  const {symbol,side,entry,stop,target,quoteTime,level,action,trigger}=ticket;
  return symbol+' '+side+(side==='BUY'?' (LONG)':' (SHORT)')+' · Entry '+entry+' · Stop '+stop+' · Target '+target+' USDT'+
    '\n'+level+' '+action+' · '+trigger+' · quote '+new Date(quoteTime).toISOString();
}

async function fetchTicks(symbols){
  const r=await fetch('https://fapi.binance.com/fapi/v1/exchangeInfo',{signal:AbortSignal.timeout(10000)});
  if(!r.ok)throw Error('Exchange price filters returned HTTP '+r.status);
  const {symbols:markets}=await r.json();
  const ticks={};
  for(const symbol of symbols){
    const market=markets.find(m=>m.symbol===symbol && m.contractType==='PERPETUAL' && m.status==='TRADING');
    const tick=Number(market?.filters.find(f=>f.filterType==='PRICE_FILTER')?.tickSize);
    if(!(Number.isFinite(tick)&&tick>0))throw Error('Missing trading price tick for '+symbol);
    ticks[symbol]=tick;
  }
  return ticks;
}

function spoolTicket(statusFile,ticket){
  const directory=path.join(path.dirname(statusFile),'journal-inbox');
  fs.mkdirSync(directory,{recursive:true,mode:0o700});
  // All components come from the confirmed scanner and its allowlisted symbol set.
  const name=[ticket.symbol,ticket.confirmedAt,ticket.side,ticket.level,ticket.trigger].join('-')+'.json';
  const file=path.join(directory,name);
  fs.writeFileSync(file+'.tmp',JSON.stringify(ticket),{mode:0o600});
  fs.renameSync(file+'.tmp',file);
}

function watch(statusFile){
  const brackets={stopPct:Number(process.env.MARKET_TRACE_STOP_PCT ?? 0.2),
    targetPct:Number(process.env.MARKET_TRACE_TARGET_PCT ?? 0.4)};
  if(!Object.values(brackets).every(p=>Number.isFinite(p)&&p>=0.01&&p<=99))throw Error('Stop and target must be 0.01–99 percent');
  const symbols=['BTCUSDT','ETHUSDT','SOLUSDT'], scanners={},channels=[];
  const base='wss://fstream.binance.com';
  const swing={};
  let saved={};
  if(statusFile && fs.existsSync(statusFile)){
    try { saved=JSON.parse(fs.readFileSync(statusFile,'utf8')); }
    catch(err){ console.error('Could not read previous scanner status:',err.message); }
  }
  const setups={},lastTickets=saved.lastTickets ?? {};
  let ticks={},ticksAsOf=0,tickError=null,exchangeOffsetMs=0;
  async function syncClock(){
    const start=Date.now();
    try{
      const r=await fetch('https://fapi.binance.com/fapi/v1/time',{signal:AbortSignal.timeout(3000)});
      if(!r.ok)return;
      const {serverTime}=await r.json(),end=Date.now();
      if(Number.isSafeInteger(serverTime) && end-start<=1000)exchangeOffsetMs=Math.round(serverTime-(start+end)/2);
    }catch{/* Retain the last offset. Event freshness still gates every confirmation. */}
  }
  async function refreshTicks(){
    if(Date.now()-ticksAsOf<86400000)return;
    try{ticks=await fetchTicks(symbols);ticksAsOf=Date.now();tickError=null;}
    catch(err){ticks={};tickError=err.message;}
  }
  let lastAlert=saved.lastAlert ?? null,deliveryError=null,stopping=false;
  for(const symbol of symbols){
    setups[symbol]=saved.setups?.[symbol] ?? {};
    swing[symbol]={
      context:null, price:null, priceTime:0, error:null,
      lastConfirmation:saved.swing?.[symbol]?.lastConfirmation ?? null
    };
  }
  async function refreshDaily(){
    await Promise.all(symbols.map(async symbol=>{
      const state=swing[symbol];
      if(state.context && Date.now()<state.context.expiresAt)return;
      try {
        state.context=await fetchDailyContext(symbol);
        state.error=null;
      } catch(err){
        state.context=null;
        state.error=err.message;
      }
    }));
    if(!stopping)save();
  }
  function save(){
    if(!statusFile || stopping)return;
    for(const symbol of symbols)Object.assign(swing[symbol],scanners[symbol].quote);
    const health=Object.fromEntries(symbols.map(s=>[s,scanners[s].times]));
    const profileStatus=Object.fromEntries(symbols.map(s=>[s,scanners[s].status]));
    fs.writeFileSync(statusFile+'.tmp',JSON.stringify({checked:Date.now(),health,lastAlert,deliveryError,swing,setups,
      profileStatus,lastTickets,brackets,ticks,ticksAsOf,tickError,exchangeOffsetMs}));
    fs.renameSync(statusFile+'.tmp',statusFile);
  }
  for(const symbol of symbols){
    const scanner=scanners[symbol]=cryptoScanner(symbol);
    const receive=d=>{
      const state=swing[symbol];
      const tracked=setups[symbol];
      const messages=[];
      const addExits=exits=>{for(const exit of exits)messages.push(exitText(symbol,exit));};
      const now=Date.now()+exchangeOffsetMs;
      const signals=scanner.receive(d,now,(price,t)=>{
        addExits(trackTrade(tracked,price,t,state.context));
      });
      for(const c of signals){
        if(!ticks[symbol])continue;
        const ticket=manualTicket(symbol,c,ticks[symbol],brackets);
        const signal={t:c.t,dir:c.dir,price:ticket.entry,type:c.flow.type,note:c.flow.note};
        lastTickets[symbol]=ticket;
        if(statusFile){
          try{spoolTicket(statusFile,ticket);}
          catch(err){console.error('Journal ticket write failed:',err.message);}
        }
        const confirmation=confirmSwing(state.context,signal,state.lastConfirmation,now);
        if(confirmation)state.lastConfirmation=confirmation;
        addExits(trackSignal(tracked,signal,confirmation,state.context));
        messages.push((confirmation?'SWING · ':'')+ticketText(ticket));
      }
      if(!messages.length)return;
      lastAlert=messages.at(-1);
      save(); // Record the transition before submitting notifications, including across restarts.
      const script='on run argv\ndisplay notification (item 1 of argv) with title "Market Trace setup"\nend run';
      for(const message of messages){
        execFile('/usr/bin/osascript',['-e',script,message],err=>{
          deliveryError=err?err.message:null;
          save();
        });
      }
    };
    for(const suffix of ['/market/ws/'+symbol.toLowerCase()+'@aggTrade','/public/ws/'+symbol.toLowerCase()+'@depth20@100ms']){
      let channel;
      channel=openMarketChannel(base+suffix,receive,()=>{
        if(channel && channel.state!=='Open')scanner.reset();
      });
      channels.push(channel);
    }
  }
  save();
  refreshDaily();refreshTicks();syncClock();
  const dailyTimer=setInterval(()=>{refreshDaily();refreshTicks();syncClock();},60_000);
  const timer=setInterval(save,5000);
  function stop(){stopping=true;clearInterval(dailyTimer);clearInterval(timer);for(const c of channels)c.close();}
  process.once('SIGTERM',stop);
  process.once('SIGINT',stop);
}
if(require.main===module)watch(process.argv[2]);
module.exports={cryptoScanner,manualTicket,ticketText,spoolTicket};
