const {test} = require('node:test');
const assert = require('node:assert/strict');
const {mergeTickets, subscribe} = require('../web/journal-live.js');

const opened = {id:'first', mode:'live', status:'open', confirmedAt:10, lastAggId:5,
  lastTradeTime:20, lastPrice:100, openNetPnl:1, note:''};

test('snapshots and updates keep newest prints, unique tickets, and immutable fills', () => {
  const latest = {...opened, lastAggId:6, lastTradeTime:20, lastPrice:102};
  const second = {...opened, id:'second', confirmedAt:15};
  const initial = mergeTickets([], [opened], true);
  const marked = mergeTickets(initial, [latest, second, latest], false);
  assert.deepEqual(marked, [second, latest]);
  assert.deepEqual(mergeTickets(marked, [opened, second], true), marked);
  const closed = {...latest, status:'target', exitPrice:104, exitTime:30, netPnl:8};
  const final = mergeTickets(marked, [closed], false);
  assert.deepEqual(mergeTickets(final, [opened], false), final);
  const withNote = mergeTickets(final, [{...closed, exitPrice:110, note:'checked'}], false);
  assert.deepEqual(withNote[1], {...closed, note:'checked'});
  assert.equal(mergeTickets(withNote, [], false)[1], withNote[1]);
});

test('stream reconciles via a new snapshot after errors and ignores displaced connections', () => {
  const sources = [], states = [], rows = [];
  const open = url => {
    const source = {url, close(){ this.closed = true; }};
    sources.push(source);
    return source;
  };
  let now = 100000;
  const stream = subscribe('/api/journal-events', (tickets, full) => rows.push([tickets, full]),
    state => states.push(state), open, () => now);
  const send = (source, body) => source.onmessage({data:JSON.stringify(body)});
  const a = sources[0];
  send(a, {type:'snapshot',tickets:[opened]});
  send(a, {type:'heartbeat'});
  send(a, {type:'update',tickets:[{...opened, lastPrice:101}]});
  a.onerror();
  send(a, {type:'update',tickets:[opened]});
  assert.equal(rows.length, 2);
  send(a, {type:'snapshot',tickets:[]});
  assert.equal(rows.length, 3);
  now += 13000;
  stream.check();
  assert.equal(a.closed, true);
  assert.equal(states.at(-1), 'stale');
  const b = sources[1];
  send(a, {type:'snapshot',tickets:[]});
  send(b, {type:'snapshot',tickets:[opened]});
  assert.equal(states.at(-1), 'connected');
  stream.close();
  send(b, {type:'snapshot',tickets:[]});
  assert.deepEqual(rows.map(r => r[1]), [true, false, true, true]);
  assert.equal(b.closed, true);
});
