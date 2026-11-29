// Emit confirmations and subsequent executions from one portable Market Trace recording.
'use strict';
const fs = require('node:fs');
const {createHash} = require('node:crypto');
const {once} = require('node:events');
const Session = require('../core/session');
const {createEngine} = require('../core/engine');
const {createVolumeProfile} = require('../core/volume-profile');
const {createProfileScanner} = require('../core/profile-confirmation');
const {manualTicket} = require('../alerts/watch_crypto_setups');

// Version 1 session exports record the profile row size but omit the exchange price tick.
// These are the USD-M ticks used for the archived BTC, ETH and SOL contracts.
const ticks = {BTCUSDT:0.1, ETHUSDT:0.01, SOLUSDT:0.01};
const brackets = {stopPct:0.2, targetPct:0.4};
const sourceTime = event => event.exchangeTime ?? event.t;

function* replay(session, source) {
  const {symbol, events} = session;
  if (!Object.hasOwn(ticks, symbol) || session.market)
    throw Error('Expected a BTCUSDT, ETHUSDT or SOLUSDT perpetual futures recording');
  if (events.some(e => e.symbol && e.symbol !== symbol || e.contract && e.contract !== symbol))
    throw Error('Recording contains mixed instruments');

  yield ['session', symbol, source];
  const engine = createEngine({bucket:session.rowSize ?? 0, recordTicks:false});
  const profile = createVolumeProfile(), scanner = createProfileScanner();
  let book = null, lastTradeId = null, latestTradeTime = -Infinity, firstConfirmation = null;
  for (const ev of events) {
    const time = sourceTime(ev);
    let missingTrade = false;
    if (ev.type === 'trade') {
      if (Number.isSafeInteger(ev.tradeId)) {
        if (lastTradeId !== null && ev.tradeId <= lastTradeId) continue;
        missingTrade = lastTradeId !== null && ev.tradeId !== lastTradeId + 1;
        lastTradeId = ev.tradeId;
      } else lastTradeId = null;
    }
    if (ev.type === 'gap' || missingTrade) {
      const gap = {type:'gap', t:ev.t};
      Session.apply(engine, gap);
      profile.gap(time);
      scanner.process(gap, {});
      yield ['gap', missingTrade ? 'aggregate trade ID gap' : 'recorded feed gap'];
      book = null;
      latestTradeTime = -Infinity;
      firstConfirmation = null;
      if (ev.type === 'gap') {
        lastTradeId = null;
        continue;
      }
    }
    if (ev.type === 'trade') {
      // Keep collector arrival order. A delayed pre-entry execution cannot cross a bracket.
      if (firstConfirmation !== null && time > firstConfirmation && time >= latestTradeTime &&
          ev.timeBasis !== 'local receipt')
        yield ['tick', time, ev.price, ev.qty, ev.sell];
      latestTradeTime = Math.max(latestTradeTime, time);
      profile.trade(time, ev.price, ev.qty);
    } else if (ev.type === 'depth' && (!book || time >= sourceTime(book))) {
      book = ev;
    }
    const signals = Session.apply(engine, ev);
    if (!engine.o.bucket) continue;
    const confirmations = scanner.process(ev, {
      signals, minutes:30, profile:profile.read(time, 30, engine.o.bucket)
    });
    // The scanner requires fresh, two-sided, provider-timed depth at confirmation.
    for (const c of confirmations) {
      const entry = c.dir > 0 ? book.asks[0][0] : book.bids[0][0];
      const ticket = manualTicket(symbol, {...c, entry, quoteTime:sourceTime(book)}, ticks[symbol], brackets);
      yield ['ticket', ticket];
      firstConfirmation ??= ticket.confirmedAt;
    }
  }
  yield ['end'];
}

async function main(file) {
  if (!file) throw Error('Expected a Market Trace session JSON filename');
  const bytes = fs.readFileSync(file);
  const digest = createHash('sha256').update(bytes).digest('hex');
  const session = Session.parse(bytes.toString('utf8'));
  const source = (session.synthetic ? 'synthetic' : 'historical') + ':sha256:' + digest;
  let chunk = '';
  for (const row of replay(session, source)) {
    chunk += JSON.stringify(row) + '\n';
    if (row[0] === 'session' || chunk.length >= 32768) {
      if (!process.stdout.write(chunk)) await once(process.stdout, 'drain');
      chunk = '';
    }
  }
  if (chunk) process.stdout.write(chunk);
}

if (require.main === module)
  main(process.argv[2]).catch(err => { console.error(err.message); process.exitCode = 1; });
