// Paired marketable entries on the recorded timeline. No live orders or passive fills.
'use strict';
const Session = require('../core/session');
const {createEngine} = require('../core/engine');
const {createVolumeProfile} = require('../core/volume-profile');
const {createProfileScanner} = require('../core/profile-confirmation');

function settings(overrides = {}) {
  const o = {notional:1000, feeBps:5, delayMs:250, waitMs:2000, threshold:0.3,
    maxAgeMs:1500, minutes:30, barMs:60000, bigUsd:100000, ...overrides};
  for (const [key,value] of Object.entries(o)) {
    if (!Number.isFinite(value) || value < 0) throw Error('Invalid ' + key);
  }
  if (!o.notional || !o.barMs || !o.maxAgeMs || !o.threshold || o.threshold > 1 ||
      ![15,30,60].includes(o.minutes) || ![o.delayMs,o.waitMs,o.barMs,o.maxAgeMs].every(Number.isSafeInteger))
    throw Error('Invalid replay settings');
  return o;
}

function sourceTime(ev) { return ev.exchangeTime ?? ev.t; }

function updateBook(book, ev) {
  if (ev.type === 'gap') return null;
  if (ev.type === 'depth' && (!book || sourceTime(ev) >= sourceTime(book))) return ev;
  return book;
}

function fresh(book, time, o) {
  if (!book || book.timeBasis === 'local receipt') return false;
  const age = time - sourceTime(book);
  return age >= 0 && age <= o.maxAgeMs && book.bids[0]?.[0] < book.asks[0]?.[0] &&
    book.bids.every(([p],i) => !i || p < book.bids[i-1][0]) &&
    book.asks.every(([p],i) => !i || p > book.asks[i-1][0]);
}

function urgent(book, time, dir, o) {
  if (!fresh(book,time,o)) return false;
  const bid = book.bids[0][1], ask = book.asks[0][1];
  return dir * (bid - ask) / (bid + ask) >= o.threshold;
}

function cross(book, dir, quantity, midpoint, o) {
  let remaining = quantity, gross = 0;
  for (const [price,available] of dir > 0 ? book.asks : book.bids) {
    const take = Math.min(remaining,available);
    gross += take * price;
    remaining -= take;
    if (remaining <= quantity * 1e-12) break;
  }
  if (remaining > quantity * 1e-12) {
    return {status:'insufficient depth',visibleQuantity:quantity-remaining,residualQuantity:remaining};
  }
  const price = gross / quantity, fee = gross * o.feeBps / 10000;
  const costBps = 10000 * (dir * (gross - quantity * midpoint) + fee) / (quantity * midpoint);
  return {status:'filled',price,fee,costBps};
}

function execute(policy, events, index, book, dir, quantity, midpoint, o) {
  const release = events[index].t;
  let reason = policy === 'immediate' ? 'immediate' : 'deadline';
  let sendTime = reason === 'immediate' ? release : release + o.waitMs;
  if (policy === 'flow' && urgent(book,release,dir,o)) {
    reason = 'imbalance';
    sendTime = release;
  }
  for (let i = index + 1; i < events.length; i++) {
    const ev = events[i];
    // The order timer wins timestamp ties with later records, preserving known event order.
    if (ev.t >= sendTime + o.delayMs) break;
    if (ev.type === 'gap') return {status:'gap'};
    book = updateBook(book,ev);
    if (policy === 'flow' && ev.type === 'depth' && ev === book && ev.t < sendTime &&
        urgent(book,ev.t,dir,o)) {
      reason = 'imbalance';
      sendTime = ev.t;
    }
  }
  const arrivalTime = sendTime + o.delayMs;
  const timing = {reason,sendTime,arrivalTime};
  if (events.at(-1).t < arrivalTime) return {...timing,status:'end of recording'};
  if (!fresh(book,arrivalTime,o)) return {...timing,status:'stale or invalid quote'};
  return {...timing,...cross(book,dir,quantity,midpoint,o)};
}

function compareEntry(events, index, book, dir, o) {
  const releaseTime = events[index].t;
  const row = {releaseTime, side:dir > 0 ? 'buy' : 'sell'};
  if (!fresh(book,releaseTime,o)) {
    for (const name of ['immediate','flow','fixedWait']) row[name] = {status:'missing arrival quote'};
    return row;
  }
  row.midpoint = (book.bids[0][0] + book.asks[0][0]) / 2;
  row.quantity = o.notional / row.midpoint;
  for (const name of ['immediate','flow','fixedWait']) {
    row[name] = execute(name,events,index,book,dir,row.quantity,row.midpoint,o);
  }
  return row;
}

function replay(session, o = settings()) {
  if (!['BTCUSDT','ETHUSDT','SOLUSDT'].includes(session.symbol) || session.market)
    throw Error('Expected a BTCUSDT, ETHUSDT or SOLUSDT futures session');
  if (!session.events.some(ev => ev.type === 'depth') || !session.events.some(ev => ev.type === 'trade'))
    throw Error('Both depth and trades are required in the session JSON');
  const engine = createEngine({bucket:session.rowSize || 0,barMs:o.barMs,bigUsd:o.bigUsd,recordTicks:false});
  const profile = createVolumeProfile(), scanner = createProfileScanner(), rows = [];
  let book = null;
  for (const [i,ev] of session.events.entries()) {
    if (ev.symbol && ev.symbol !== session.symbol) throw Error('Mixed instruments in recording');
    const time = sourceTime(ev);
    book = updateBook(book,ev);
    if (ev.type === 'trade') profile.trade(time,ev.price,ev.qty);
    if (ev.type === 'gap') profile.gap(time);
    const signals = Session.apply(engine,ev);
    if (!engine.o.bucket) continue;
    const confirmations = scanner.process(ev,{signals,minutes:o.minutes,profile:profile.read(time,o.minutes,engine.o.bucket)});
    for (const c of confirmations) rows.push({level:c.level, trigger:c.flow.type,
      ...compareEntry(session.events,i,book,c.dir,o)});
  }
  return rows;
}

function summarize(rows) {
  const completed = rows.filter(r => r.immediate.status === 'filled' && r.flow.status === 'filled');
  const mean = values => values.length ? values.reduce((a,b) => a+b,0) / values.length : null;
  const savings = completed.map(r => r.immediate.costBps - r.flow.costBps);
  const fixedPairs = completed.filter(r => r.fixedWait.status === 'filled');
  const statuses = {};
  for (const policy of ['immediate','flow','fixedWait']) {
    const counts = {};
    for (const row of rows) counts[row[policy].status] = (counts[row[policy].status] || 0) + 1;
    statuses[policy] = counts;
  }
  return {confirmations:rows.length,paired:completed.length,
    immediateBps:mean(completed.map(r=>r.immediate.costBps)),flowBps:mean(completed.map(r=>r.flow.costBps)),
    savingBps:mean(savings),better:savings.filter(x=>x>0).length,tied:savings.filter(x=>x===0).length,
    worse:savings.filter(x=>x<0).length,fixedPairs:fixedPairs.length,
    savingVsFixedBps:mean(fixedPairs.map(r=>r.fixedWait.costBps-r.flow.costBps)),statuses};
}

module.exports = {settings,compareEntry,replay,summarize};
