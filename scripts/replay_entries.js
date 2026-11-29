// Compare entry timing on Market Trace session exports (run with --help for options).
'use strict';
const fs = require('node:fs');
const {parseArgs} = require('node:util');
const {parse} = require('../core/session');
const {settings,replay,summarize} = require('../research/entry-replay');

const flags = {'fee-bps':'feeBps','delay-ms':'delayMs','wait-ms':'waitMs','threshold':'threshold',
  'notional':'notional','profile-minutes':'minutes','bar-ms':'barMs','large-usd':'bigUsd','max-age-ms':'maxAgeMs'};
const usage = 'node scripts/replay_entries.js [--json] [--fee-bps 5] [--delay-ms 250] [--wait-ms 2000] ' +
  '[--threshold 0.3] [--notional 1000] [--profile-minutes 30] [--bar-ms 60000] [--large-usd 100000] ' +
  '[--max-age-ms 1500] session.json [more sessions...]';

function main() {
  const options = Object.fromEntries(Object.keys(flags).map(key=>[key,{type:'string'}]));
  const {values,positionals:files} = parseArgs({allowPositionals:true,options:{
    ...options,json:{type:'boolean'},help:{type:'boolean'}}});
  if (values.help) return console.log(usage);
  if (!files.length) throw Error(usage);
  const overrides = {};
  for (const [key,name] of Object.entries(flags)) {
    if (values[key] === undefined) continue;
    if (!values[key].trim()) throw Error('Missing value for --'+key);
    overrides[name] = Number(values[key]);
  }
  const config = settings(overrides), sessions = [], grouped = {};
  for (const file of files) {
    const session = parse(fs.readFileSync(file,'utf8')), symbol = session.symbol;
    const start = session.events[0].t, end = session.events.at(-1).t, synthetic = !!session.synthetic;
    if (sessions.some(s=>s.synthetic !== synthetic)) throw Error('Run synthetic and historical sessions separately');
    if (sessions.some(s=>s.symbol === symbol && start <= s.end && end >= s.start))
      throw Error('Overlapping sessions for '+symbol);
    const orders = replay(session,config);
    sessions.push({file,symbol,start,end,synthetic,events:session.events.length,orders});
    const group = grouped[symbol] ??= [];
    for (const order of orders) group.push(order);
  }
  const summary = Object.fromEntries(Object.entries(grouped).map(([symbol,rows])=>[symbol,summarize(rows)]));
  if (values.json) return console.log(JSON.stringify({settings:config,sessions,summary},null,2));
  console.log(sessions[0].synthetic ? 'Synthetic replay' : 'Historical replay');
  console.log(config);
  console.table(Object.entries(summary).map(([symbol,{statuses,...metrics}])=>({symbol,...metrics})));
  for (const [symbol,stats] of Object.entries(summary)) console.log(symbol,stats.statuses);
  console.log('Costs in bps vs confirmation midpoint. Positive savings favor flow. Averages use complete pairs.');
}

try { main(); } catch (err) { console.error(err.message); process.exitCode = 1; }
