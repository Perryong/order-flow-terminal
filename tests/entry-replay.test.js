const {test} = require('node:test');
const assert = require('node:assert/strict');
const {replay, compareEntry, summarize, settings} = require('../research/entry-replay.js');

const book = (t, bid, ask, bidSize = 1, askSize = 1) =>
  ({type:'depth', t, bids:[[bid, bidSize]], asks:[[ask, askSize]]});
const trade = (t, price = 100, qty = 1) => ({type:'trade', t, price, qty, sell:false});
const options = () => settings({notional:100, feeBps:5, delayMs:100, waitMs:500, threshold:0.3});

test('same-size buy crosses the delayed ask, flow change dispatches once, fees use fill notional', () => {
  const events = [book(0,99,101),book(50,100,102),book(200,98,100,3),book(250,97,99),trade(600)];
  const row = compareEntry(events,0,events[0],1,options());
  assert.equal(row.quantity,1);
  assert.equal(row.immediate.price,102);
  assert.equal(row.flow.sendTime,200);
  assert.equal(row.flow.arrivalTime,300);
  assert.equal(row.flow.price,99);
  assert.equal(row.fixedWait.price,99);
  assert.ok(Math.abs(row.flow.costBps - (-95.05)) < 1e-8);
  assert.ok(Math.abs(row.immediate.costBps - 205.1) < 1e-8);
});

test('sell uses negative queue pressure, bids, and a common latest arrival', () => {
  const events = [book(0,99,101,3),book(50,98,100,3),book(510,101,103,1,4),trade(600)];
  const row = compareEntry(events,0,events[0],-1,options());
  assert.equal(row.flow.reason,'deadline');
  assert.equal(row.flow.sendTime,500);
  assert.equal(row.flow.arrivalTime,600);
  assert.equal(row.immediate.price,98);
  assert.equal(row.flow.price,101);
  assert.ok(Math.abs(row.flow.costBps - (-94.95)) < 1e-8);
  const aligned = book(0,99,101,1,3);
  const tied = compareEntry([aligned, trade(600)],0,aligned,-1,options());
  assert.equal(tied.flow.sendTime,0);
  assert.equal(tied.flow.costBps,tied.immediate.costBps);
});

test('walks displayed sizes and keeps gaps, stale quotes, short depth and truncated recordings in coverage', () => {
  const initial = book(0,99,101);
  const ladder = {...book(50,99,101,1,0.5),asks:[[101,0.5],[103,1]]};
  const row = compareEntry([initial,ladder,{type:'gap',t:120},trade(700)],0,initial,1,options());
  assert.equal(row.immediate.price,102);
  assert.equal(row.flow.status,'gap');
  const partial = compareEntry([initial, book(10,99,101,1,0.2), trade(300)],0,initial,1,options());
  assert.equal(partial.immediate.status,'insufficient depth');
  assert.equal(partial.flow.status,'insufficient depth');
  assert.equal(partial.fixedWait.status,'end of recording');
  const stale = compareEntry([initial,trade(2200)],0,initial,1,settings({delayMs:2000}));
  assert.equal(stale.immediate.status,'stale or invalid quote');
  const stats = summarize([row,partial,stale]);
  assert.equal(stats.confirmations,3);
  assert.equal(stats.paired,0);
  assert.equal(stats.savingBps,null);
});

test('all three contracts replay actual scanner confirmations after profile warm-up', () => {
  for(const symbol of ['BTCUSDT','ETHUSDT','SOLUSDT']){
    const t = 1801000;
    const events = [trade(0),trade(2000,100,100),trade(2001,99),trade(2002,101),book(t,99,101),
      ...[100,101,102,103].map((price,i)=>trade(t+10+10*i,price,500)),
      book(t+60,99,101),trade(t+650)];
    const result = replay({symbol,rowSize:1,events},options());
    assert.equal(result.length,1,symbol);
    assert.equal(result[0].side,'buy');
    assert.equal(result[0].trigger,'sweep');
    assert.equal(result[0].releaseTime,t+40);
    assert.equal(result[0].flow.reason,'deadline');
    assert.equal(summarize(result).paired,1);
  }
});

test('CLI reports empty recordings per instrument and rejects an invalid user delay', () => {
  const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
  const {spawnSync} = require('node:child_process');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'entry-replay-test-'));
  try {
    const files = ['BTCUSDT','ETHUSDT','SOLUSDT'].map(symbol => {
      const file = path.join(dir,symbol+'.json');
      fs.writeFileSync(file,JSON.stringify({version:1,symbol,events:[book(0,99,101),trade(1)]}));
      return file;
    });
    const run = (...args) => spawnSync(process.execPath,[require('node:path').resolve(__dirname,'../scripts/replay_entries.js'),...args],{encoding:'utf8'});
    const result = run('--json',...files);
    assert.equal(result.status,0,result.stderr);
    const report = JSON.parse(result.stdout);
    for (const symbol of ['BTCUSDT','ETHUSDT','SOLUSDT']) {
      assert.equal(report.summary[symbol].paired,0);
      assert.equal(report.summary[symbol].savingBps,null);
    }
    assert.notEqual(run('--delay-ms','-1',files[0]).status,0);
  } finally { fs.rmSync(dir,{recursive:true,force:true}); }
});

test('future quote at the fill timestamp cannot improve price, and a stale late update cannot undo a newer book', () => {
  const first = book(0,99,101);
  const events = [first,book(50,100,102),{...book(60,97,99),exchangeTime:30},
    book(100,90,91),book(501,103,105),trade(700)];
  const row = compareEntry(events,0,first,1,options());
  assert.equal(row.immediate.price,102);
  assert.equal(row.flow.price,105);
  assert.equal(summarize([row]).worse,1);
});

test('unobservable full fills retain visible quantity and residual', () => {
  const first = book(0,99,101,1,0.25);
  const row = compareEntry([first,trade(1000)],0,first,1,options());
  assert.equal(row.immediate.status,'insufficient depth');
  assert.equal(row.immediate.visibleQuantity,0.25);
  assert.equal(row.immediate.residualQuantity,0.75);
  assert.equal(row.immediate.costBps,undefined);
});
