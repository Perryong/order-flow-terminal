const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createState, applyBatch, chartView, subscribe } = require('../web/journal-live-chart');

const seed = {id:'example', cursor:8, start:1000, bucket:1, rows:[[100,4,[0]]],
  bars:[[0,100,101,99,100,3,1,0]]};
test('tail merges on the same minute, tracks distinct row visits and ignores duplicates', () => {
  const state = createState(seed);
  const tail = {cursor:11, ticks:[[2000,100,2,1],[3000,101,1,null],[1800100,100,1,0]], status:'open'};
  applyBatch(state, tail);
  applyBatch(state, tail);
  const view = chartView(state);
  assert.deepEqual(view.candles.close, [101,100]);
  assert.deepEqual(view.volume.x, [7,1]);
  assert.deepEqual(view.tpo.x, [2,1]);
  assert.deepEqual(view.bubbles.y, [100]);
  assert.deepEqual(view.bubbles.customdata[0].slice(2), [1,0,0]);
});
test('terminal with an unchanged cursor still updates state', () => {
  const state = createState(seed);
  applyBatch(state, {cursor:8,ticks:[],status:'incomplete',reason:'gap'});
  assert.equal(state.status,'incomplete');
});
test('reconnects after the last received rowid and closes at terminal', () => {
  const urls = [], sources = [], queue = [], data = [];
  const source = url => { urls.push(url); const s = {close(){s.closed=true;}}; sources.push(s); return s; };
  const close = subscribe('example',8,x=>x,p=>data.push(p),()=>{},source,fn=>{queue.push(fn);return 1;},()=>{});
  sources[0].onmessage({data:JSON.stringify({cursor:10,status:'open',ticks:[]})});
  sources[0].onerror();
  queue.shift()();
  assert.match(urls[1], /after=10$/);
  sources[1].onmessage({data:JSON.stringify({cursor:10,status:'incomplete',ticks:[]})});
  assert.equal(sources[1].closed,true);
  assert.deepEqual(data.map(x=>x.status), ['open','incomplete']);
  close();
});
test('live bubble ranks match the upstream Python fixture after warm-up', () => {
  const state = createState({...seed,bars:[],rows:[]});
  const ticks = Array.from({length:45}, (_,i) => {
    const d = ((i*13)%23-11)*(1+i%3);
    return [60000*(1+i),100,Math.abs(d),d<0?1:0];
  });
  applyBatch(state,{cursor:53,status:'open',ticks});
  const view = chartView(state);
  const rankByTime = new Map(view.bubbles.x.map((x,i)=>[Date.parse(x),view.bubbles.customdata[i][1]]));
  const expected = [70,70,50,15,100,10,75,70,25,80,25,55,20,90,25,70,90,20,85,5,50,45,90,40,50,95];
  for(const [i,rank] of expected.entries()){
    const [time,,qty] = ticks[i+19];
    if (qty) assert.equal(rankByTime.get(time),rank);
  }
});
