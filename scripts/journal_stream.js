// One market-data connection serves all open journal tickets.
'use strict';
const {openMarketChannel} = require('../core/live-feed');
const symbols = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'];
const streams = symbols.map(s => s.toLowerCase() + '@aggTrade').join('/');
openMarketChannel('wss://fstream.binance.com/market/stream?streams=' + streams, event => {
  if (event.e !== 'aggTrade' || !symbols.includes(event.s) ||
      !Number.isSafeInteger(event.a) || !Number.isSafeInteger(event.T) ||
      !(+event.p > 0 && +event.q > 0) || typeof event.m !== 'boolean') return;
  // Slow or interrupted consumers resume from their persisted aggregate IDs.
  if (process.stdout.writableLength > 2 * 1024 * 1024) process.exit(1);
  const {s, a, T, p, q, m} = event;
  process.stdout.write(JSON.stringify({s, a, T, p, q, m}) + '\n');
}, () => {});
process.stdout.on('error', () => process.exit(0));
// Closing the Python parent's pipe also ends a relay waiting to reconnect.
process.stdin.on('end', () => process.exit(0));
process.stdin.resume();
