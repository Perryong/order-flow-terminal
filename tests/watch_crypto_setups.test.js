const {test}=require('node:test');
const assert=require('node:assert/strict');
const {cryptoScanner,manualTicket,ticketText}=require('../alerts/watch_crypto_setups.js');
const time=1780000000000;
function book(symbol,t){
  return {s:symbol,e:'depthUpdate',T:t,u:101,b:[['99','50']],a:[['101','50']]};
}
function trade(symbol,i,sell=false){
  return {s:symbol,e:'aggTrade',T:time+i,a:200+i,p:String(100+(sell?-i:i)*0.02),q:'600',m:sell};
}
test('a raw sweep during warm-up cannot send an entry ticket',()=>{
  const symbol='ETHUSDT',scanner=cryptoScanner(symbol);
  scanner.receive(book(symbol,time),time);
  assert.deepEqual([0,1,2,3].flatMap(i=>scanner.receive(trade(symbol,i),time+i)),[]);
});

// Quotes and trades arriving after an otherwise quiet period are fresh. Only explicit
// interruptions prevent the completed trade profile from being used.
function confirmedSequence(symbol,dir,interrupt=false,receiptOffset=10){
  const scanner=cryptoScanner(symbol),out=[];
  let tradeId=0,depthId=0;
  const send=(e)=>out.push(...scanner.receive({...e,s:symbol},e.T+receiptOffset));
  const fill=(t,p,q)=>send({e:'aggTrade',T:time+t,a:++tradeId,p:String(p),q:String(q),m:dir<0});
  const depth=(t)=>send({e:'depthUpdate',T:time+t,u:++depthId,b:[['9999.90','10']],a:[['10000.10','10']]});
  fill(0,10000,1);fill(2000,10000,100);fill(2001,9999,1);fill(2002,10001,1);
  if(interrupt==='gap')scanner.reset(time+900000);
  if(interrupt==='missing trade')tradeId++;
  depth(interrupt==='old quote'?1798000:1801000);
  for(let i=0;i<4;i++)fill(1801010+i*10,10000+dir*i,500);
  send({e:'aggTrade',T:time+1801040,a:tradeId,p:String(10000+3*dir),q:'500',m:dir<0});
  return out;
}
for(const symbol of ['BTCUSDT','ETHUSDT','SOLUSDT']) for(const dir of [1,-1]){
  test(symbol+' '+(dir>0?'buy':'sell')+' confirmation uses executable quote, tick-aligned brackets and timestamp',()=>{
    const signals=confirmedSequence(symbol,dir);
    assert.equal(signals.length,1);
    assert.equal(signals[0].flow.type,'sweep');
    const tick=symbol==='BTCUSDT'?0.1:0.01;
    const ticket=manualTicket(symbol,signals[0],tick,{stopPct:0.2,targetPct:0.4});
    const expected=dir>0?[10000.1,9980.1,10040.1]:[9999.9,10019.9,9959.9];
    assert.deepEqual([ticket.entry,ticket.stop,ticket.target],expected);
    assert.equal(ticket.quoteTime,time+1801000);
    assert.match(ticketText(ticket),/Entry .*Stop .*Target /s);
    assert.equal(ticket.side,dir>0?'BUY':'SELL');
    const custom=manualTicket(symbol,signals[0],tick,{stopPct:1,targetPct:2});
    assert.ok(Math.abs(custom.target-custom.entry)>Math.abs(ticket.target-ticket.entry));
  });
}
for(const mode of ['gap','missing trade','old quote'])test(mode+' blocks a would-be confirmation after warm-up',()=>{
  assert.deepEqual(confirmedSequence('SOLUSDT',1,mode),[]);
});
test('a stale book, a different instrument or a disconnect cannot complete a sweep',()=>{
  for(const mode of ['stale','wrong','gap']){
    const scanner=cryptoScanner('BTCUSDT');
    scanner.receive(book(mode==='wrong'?'SOLUSDT':'BTCUSDT',time-(mode==='stale'?2000:0)),time);
    for(const i of [0,1,2])scanner.receive(trade('BTCUSDT',i),time+i);
    if(mode==='gap')scanner.reset();
    assert.deepEqual(scanner.receive(trade('BTCUSDT',3),time+3),[]);
  }
});
test('exit evaluation receives only accepted live trades with fresh depth',()=>{
  const scanner=cryptoScanner('SOLUSDT'), observed=[];
  const read=(event,now)=>scanner.receive(event,now,(price,t)=>observed.push([price,t]));
  read(trade('SOLUSDT',0),time);
  read(book('SOLUSDT',time),time);
  read(trade('SOLUSDT',1),time+1);
  read(trade('SOLUSDT',1),time+1);
  read(trade('BTCUSDT',2),time+2);
  read(trade('SOLUSDT',2),time+3000);
  read(trade('SOLUSDT',3001),time+3001);
  assert.deepEqual(observed,[[100.02,time+1]]);
});

test('a small accepted exchange-clock lead still produces a fresh, timestamped ticket',()=>{
  const [c]=confirmedSequence('BTCUSDT',1,false,-400);
  assert.ok(c);
  assert.equal(c.t,time+1801040);
  assert.equal(c.quoteTime,time+1801000);
});

test('each manual confirmation survives until the journal consumes it, including overlapping tickets',()=>{
  const fs=require('node:fs'),path=require('node:path'),os=require('node:os');
  const {spoolTicket}=require('../alerts/watch_crypto_setups.js');
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'market-trace-tickets-'));
  try{
    const status=path.join(dir,'status.json');
    const ticket={symbol:'ETHUSDT',confirmedAt:1000,side:'BUY',level:'POC',trigger:'sweep',entry:100,stop:99,target:102};
    spoolTicket(status,ticket);spoolTicket(status,ticket);
    spoolTicket(status,{...ticket,confirmedAt:1100});
    const inbox=path.join(dir,'journal-inbox');
    assert.deepEqual(fs.readdirSync(inbox).sort().map(f=>JSON.parse(fs.readFileSync(path.join(inbox,f))).confirmedAt),[1000,1100]);
  }finally{fs.rmSync(dir,{recursive:true,force:true});}
});
