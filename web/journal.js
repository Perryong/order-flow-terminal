'use strict';

const el = id => document.getElementById(id);
const labels = {open: 'Open', target: 'Target hit', stop: 'Stopped', incomplete: 'Incomplete'};
const numbers = new Intl.NumberFormat('en-US', {maximumFractionDigits: 8});
const money = new Intl.NumberFormat('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 4});
const utc = new Intl.DateTimeFormat('en-GB', {
  day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
  second: '2-digit', hourCycle: 'h23', timeZone: 'UTC'
});
const modes = {
  live: {title: 'Live alerts', description: 'Paper trades from live profile confirmations.', empty: 'The next live confirmation will appear here.'},
  replay: {title: 'Historical replay', description: 'Paper trades reconstructed from recorded sessions.', empty: 'Replay a recording from the project directory to add historical tickets.'}
};
const isLocal = !MarketTraceBackend.origin && ['localhost', '127.0.0.1'].includes(location.hostname);
const params = new URLSearchParams(location.search);
let mode = params.get('mode') === 'replay' ? 'replay' : 'live';
let selected = params.get('id');
let recordingKind = params.get('kind') === 'synthetic' ? 'synthetic' : 'historical';
let tickets = [];
let snapshot = '';
let chartVersion = '';
let listRequest;
let chartRequest;
let lastChartLoad = 0;
let chartCursor;
let waitingForTicks = false;
const drafts = new Map();
const savingNotes = new Set();
const noteMessages = new Map();

const price = value => Number.isFinite(value) ? numbers.format(value) : '—';
const cash = value => Number.isFinite(value) ? money.format(value) : '—';
const time = value => Number.isFinite(value) ? utc.format(value) : '—';

function node(tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}

function outcome(ticket) {
  return labels[ticket.status] || ticket.status;
}

function pnlTone(element, value) {
  element.classList.toggle('up', value > 0);
  element.classList.toggle('dn', value < 0);
}

function updateAddress() {
  const url = new URL(location.href);
  url.searchParams.set('mode', mode);
  if (mode === 'replay' && recordingKind === 'synthetic') url.searchParams.set('kind', recordingKind);
  else url.searchParams.delete('kind');
  if (selected) url.searchParams.set('id', selected);
  else url.searchParams.delete('id');
  history.replaceState(null, '', url);
}

function paintLedger() {
  const completed = tickets.filter(t => t.status === 'target' || t.status === 'stop');
  el('total').textContent = tickets.length;
  const incomplete = tickets.filter(t => t.status === 'incomplete').length;
  el('incompleteCount').textContent = incomplete + ' incomplete';
  el('incompleteCount').hidden = !incomplete;
  el('open').textContent = tickets.filter(t => t.status === 'open').length;
  el('closed').textContent = completed.length;
  const realized = completed.reduce((sum, t) => sum + t.netPnl, 0);
  el('net').textContent = completed.length ? cash(realized) : '—';
  pnlTone(el('net'), realized);

  const focused = document.activeElement?.dataset.ticket;
  const rows = tickets.map(ticket => {
    const button = node('button', '');
    button.type = 'button';
    button.className = 'ticket';
    button.dataset.ticket = ticket.id;
    button.setAttribute('aria-pressed', String(ticket.id === selected));
    const first = node('span', '');
    first.append(node('b', ticket.symbol + ' · ' + ticket.side), node('small', outcome(ticket)));
    const second = node('span', '');
    const pnl = node('small', cash(ticket.netPnl));
    pnlTone(pnl, ticket.netPnl);
    second.append(node('time', time(ticket.confirmedAt)), pnl);
    button.append(first, second);
    return button;
  });
  el('ticketList').replaceChildren(...rows);
  if (focused) rows.find(button => button.dataset.ticket === focused)?.focus({preventScroll: true});
  el('emptyState').hidden = tickets.length > 0;
  el('emptyText').textContent = mode === 'replay' && recordingKind === 'synthetic'
    ? 'No synthetic tickets. Import a demo recording to review its paper results.' : modes[mode].empty;
  el('replayCommand').hidden = mode !== 'replay' || !isLocal;
}

async function fetchChart(ticket, keepVisible = false) {
  chartRequest?.abort();
  waitingForTicks = false;
  const request = chartRequest = new AbortController();
  lastChartLoad = Date.now();
  if (!keepVisible) {
    el('tradeChart').hidden = true;
    el('chartStatus').hidden = false;
    el('chartStatus').textContent = 'Loading trade chart…';
  }
  try {
    const endpoint = '/api/journal-chart?id=' + encodeURIComponent(ticket.id);
    const res = await fetch(MarketTraceBackend.url(endpoint), {signal: request.signal, cache: 'no-store'});
    if (res.status === 422) {
      const error = await res.json();
      if (request.signal.aborted) return;
      el('chartStatus').textContent = error.error || 'Waiting for recorded trades.';
      waitingForTicks = ticket.status === 'open';
      return;
    }
    if (!res.ok || !res.headers.get('content-type')?.includes('text/html')) throw Error();
    const html = await res.text();
    if (request.signal.aborted) return;
    el('tradeChart').srcdoc = html;
    chartCursor = ticket.lastAggId;
    el('tradeChart').hidden = false;
    el('chartStatus').hidden = true;
  } catch (error) {
    if (!request.signal.aborted) {
      el('chartStatus').hidden = false;
      el('chartStatus').textContent = 'Chart unavailable. Use Refresh chart to retry.';
    }
  } finally {
    if (request === chartRequest) chartRequest = null;
  }
}

function paintNote(ticket) {
  el('noteEditor').hidden = !isLocal;
  el('readOnlyNote').hidden = isLocal;
  if (!isLocal) {
    el('readOnlyNote').textContent = ticket.note || 'No trader note.';
    return;
  }
  const value = drafts.get(ticket.id) ?? ticket.note ?? '';
  if (el('noteText').value !== value) el('noteText').value = value;
  el('saveNote').disabled = savingNotes.has(ticket.id) || value === (ticket.note || '');
  el('noteStatus').textContent = noteMessages.get(ticket.id) || '';
}

el('noteText').addEventListener('input', () => {
  const ticket = tickets.find(t => t.id === selected);
  if (!ticket) return;
  if (el('noteText').value === (ticket.note || '')) drafts.delete(selected);
  else drafts.set(selected, el('noteText').value);
  noteMessages.delete(selected);
  paintNote(ticket);
});

el('saveNote').addEventListener('click', async () => {
  const id = selected;
  const ticket = tickets.find(t => t.id === id);
  if (!isLocal || !ticket || !drafts.has(id) || savingNotes.has(id)) return;
  const note = drafts.get(id);
  savingNotes.add(id);
  noteMessages.set(id, 'Saving…');
  paintNote(ticket);
  try {
    const response = await fetch('/api/journal-note', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({id, note})
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Unable to save note.');
    const current = tickets.find(t => t.id === id);
    if (current) current.note = note;
    if (drafts.get(id) === note) drafts.delete(id);
    noteMessages.set(id, result.message || 'Saved.');
    loadTickets();
  } catch (error) {
    noteMessages.set(id, error.message || 'Unable to save note.');
  } finally {
    savingNotes.delete(id);
    const current = tickets.find(t => t.id === selected);
    if (current) paintNote(current);
  }
});

function refreshOpenChart(ticket) {
  if (ticket?.status === 'open' && ticket.lastAggId !== chartCursor &&
      !chartRequest && Date.now() - lastChartLoad >= 30000) {
    fetchChart(ticket, true);
  }
}

function detail(ticket) {
  el('detailEmpty').hidden = !!ticket;
  el('details').hidden = !ticket;
  el('detailHeading').textContent = ticket ? ticket.symbol + ' · ' + ticket.side : 'Ticket details';
  el('outcome').textContent = ticket ? outcome(ticket) : '';
  if (!ticket) {
    chartRequest?.abort();
    chartVersion = '';
    waitingForTicks = false;
    el('tradeChart').removeAttribute('srcdoc');
    return;
  }
  paintNote(ticket);
  el('openChart').href = 'journal.html?chart=' + encodeURIComponent(ticket.id);
  const level = [ticket.level, ticket.action, Number.isFinite(ticket.levelPrice) ? 'at ' + price(ticket.levelPrice) : '']
    .filter(Boolean).join(' ');
  const setup = [level, ticket.trigger].filter(Boolean).join(' · ');
  el('setup').textContent = setup;
  el('incompleteReason').textContent = ticket.reason || '';
  el('incompleteReason').hidden = !ticket.reason;
  const fields = [
    ['Confirmed · UTC', time(ticket.confirmedAt)], ['Entry · USDT', price(ticket.entry)],
    ['Stop · USDT', price(ticket.stop)], ['Target · USDT', price(ticket.target)],
    ['Exit · UTC', time(ticket.exitTime)], ['Exit price · USDT', price(ticket.exitPrice)],
    ['Fees · USDT', cash(ticket.fees)], ['Net P&L · USDT', cash(ticket.netPnl)],
    ['Gross P&L · USDT', cash(ticket.grossPnl)], ['Notional · USDT', price(ticket.notional)],
    ['Quantity', price(ticket.quantity)], ['Fee per side · bps', price(ticket.feeBps)],
    ['Entry quote · UTC', time(ticket.quoteTime)], ['Source', ticket.source || '—']
  ];
  el('fields').replaceChildren(...fields.map(([label, value]) => {
    const group = node('div', '');
    const data = node('dd', value);
    if (label.startsWith('Net P&L')) pnlTone(data, ticket.netPnl);
    group.append(node('dt', label), data);
    return group;
  }));
  const nextVersion = [ticket.id, ticket.status, ticket.exitTime, ticket.exitPrice].join('/');
  if (nextVersion !== chartVersion) {
    chartVersion = nextVersion;
    fetchChart(ticket);
  } else refreshOpenChart(ticket);
}

async function loadTickets() {
  listRequest?.abort();
  const request = listRequest = new AbortController();
  try {
    const res = await fetch(MarketTraceBackend.url('/api/journal?mode=' + mode), {signal: request.signal, cache: 'no-store'});
    if (!res.ok) throw Error();
    const data = await res.json();
    if (request.signal.aborted) return;
    if (!Array.isArray(data) || data.some(ticket => ticket.mode !== mode)) throw Error();
    el('loadError').hidden = true;
    const visible = mode === 'live' ? data : data.filter(ticket =>
      (ticket.source?.startsWith('synthetic:') ? 'synthetic' : 'historical') === recordingKind);
    const nextSnapshot = JSON.stringify(visible);
    if (snapshot === nextSnapshot) {
      const ticket = tickets.find(t => t.id === selected);
      if (waitingForTicks && ticket) fetchChart(ticket);
      else refreshOpenChart(ticket);
      return;
    }
    snapshot = nextSnapshot;
    tickets = visible;
    const ticket = tickets.find(t => t.id === selected) || tickets[0];
    selected = ticket?.id || null;
    updateAddress();
    paintLedger();
    detail(ticket);
  } catch (error) {
    if (request.signal.aborted) return;
    el('loadError').textContent = 'Journal unavailable. Check the Market Trace server connection. Retrying automatically.';
    el('loadError').hidden = false;
    if (!snapshot) el('emptyText').textContent = 'Waiting for the journal.';
  } finally {
    if (request === listRequest) listRequest = null;
  }
}

function switchMode(nextMode, initial = false) {
  mode = nextMode;
  if (!initial) selected = null;
  tickets = [];
  snapshot = '';
  for (const button of document.querySelectorAll('[data-mode]')) {
    button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
  }
  el('ledgerHeading').textContent = mode === 'live' ? modes.live.title : 'Replay tickets';
  el('recordingKind').hidden = mode !== 'replay';
  el('recordingKind').value = recordingKind;
  el('modeDescription').textContent = modes[mode].description;
  el('replayTools').hidden = mode !== 'replay';
  el('replayForm').hidden = !isLocal;
  el('remoteReplay').hidden = isLocal;
  el('incompleteCount').hidden = true;
  el('loadError').hidden = true;
  for (const id of ['total', 'open', 'closed', 'net']) el(id).textContent = '—';
  pnlTone(el('net'), 0);
  el('ticketList').replaceChildren();
  el('emptyState').hidden = false;
  el('replayCommand').hidden = true;
  el('emptyText').textContent = 'Loading tickets…';
  detail(null);
  updateAddress();
  loadTickets();
}

for (const button of document.querySelectorAll('[data-mode]')) {
  button.addEventListener('click', () => {
    if (mode !== button.dataset.mode) switchMode(button.dataset.mode);
  });
}
el('ticketList').addEventListener('click', event => {
  const button = event.target.closest('button[data-ticket]');
  if (!button) return;
  const ticket = tickets.find(t => t.id === button.dataset.ticket);
  if (!ticket || ticket.id === selected) return;
  selected = ticket.id;
  updateAddress();
  for (const row of el('ticketList').children) row.setAttribute('aria-pressed', String(row === button));
  detail(ticket);
});
el('refreshChart').addEventListener('click', () => {
  const ticket = tickets.find(t => t.id === selected);
  if (ticket) fetchChart(ticket);
});
el('recordingKind').addEventListener('change', () => {
  recordingKind = el('recordingKind').value;
  switchMode('replay');
});
el('replayFile').addEventListener('change', () => {
  el('runReplay').disabled = !el('replayFile').files.length;
  el('importStatus').hidden = true;
});
el('replayForm').addEventListener('submit', async event => {
  event.preventDefault();
  const file = el('replayFile').files[0];
  if (!isLocal || !file || el('runReplay').disabled) return;
  if (file.size > 128 * 1024 * 1024) {
    el('importStatus').hidden = false;
    el('importStatus').textContent = 'This recording exceeds 128 MiB. Run python3 research/backtest_journal.py with its path on the Mac.';
    return;
  }
  el('runReplay').disabled = true;
  el('replayFile').disabled = true;
  el('importStatus').hidden = false;
  el('importStatus').textContent = 'Replaying ' + file.name + '…';
  try {
    const response = await fetch('/api/journal-replay', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: file
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Replay failed.');
    el('importStatus').textContent = result.message || 'Replay complete.';
    el('replayForm').reset();
    if (mode === 'replay') {
      recordingKind = result.source?.startsWith('synthetic:') ? 'synthetic' : 'historical';
      switchMode('replay');
    }
  } catch (error) {
    el('importStatus').textContent = error.message || 'Unable to import the recording.';
  } finally {
    el('replayFile').disabled = false;
    el('runReplay').disabled = !el('replayFile').files.length;
  }
});
if (params.has('chart')) {
  selected = params.get('chart');
  tickets = [{id: selected}];
  const heading = el('refreshChart').closest('.chart-head');
  el('openChart').remove();
  document.body.className = 'chart-standalone';
  document.title = 'Market Trace · Trade chart';
  document.body.replaceChildren(heading, el('chartStatus'), el('tradeChart'));
  fetchChart(tickets[0]);
} else {
  switchMode(mode, true);
  setInterval(() => { if (!document.hidden && !listRequest) loadTickets(); }, 5000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !listRequest) loadTickets(); });
}
