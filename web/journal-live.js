(function(root) {
  'use strict';

  function reconcile(previous, next) {
    if (!previous) return next;
    if (previous.status !== 'open') {
      // A trader note can still change after the final fill.
      if (next.status === previous.status && next.note !== previous.note) return {...previous, note: next.note};
      return previous;
    }
    if (next.status !== 'open') return next;
    if (Number.isFinite(previous.lastAggId) &&
        (!Number.isFinite(next.lastAggId) || next.lastAggId < previous.lastAggId)) return previous;
    if (Number.isFinite(previous.lastTradeTime) &&
        (!Number.isFinite(next.lastTradeTime) || next.lastTradeTime < previous.lastTradeTime)) return previous;
    return next;
  }

  function mergeTickets(previous, incoming, full) {
    const known = new Map(previous.map(ticket => [ticket.id, ticket]));
    const result = full ? new Map() : new Map(known);
    for (const ticket of incoming) {
      const latest = reconcile(result.get(ticket.id) || known.get(ticket.id), ticket);
      result.set(ticket.id, latest);
    }
    return Array.from(result.values()).sort((a, b) => b.confirmedAt - a.confirmedAt || a.id.localeCompare(b.id));
  }

  function subscribe(url, onTickets, onState, open = path => new EventSource(path), now = Date.now) {
    let source, lastMessage, state;
    function setState(next) {
      if (state === next) return;
      state = next;
      onState(next);
    }
    function connect(connectionState) {
      source?.close();
      setState(connectionState);
      lastMessage = now();
      const current = source = open(url);
      let synced = false;
      current.onerror = () => {
        if (source !== current) return;
        synced = false;
        setState('reconnecting');
      };
      current.onmessage = event => {
        if (source !== current) return;
        let message;
        try { message = JSON.parse(event.data); } catch { return; }
        if (message?.type === 'heartbeat' && synced) {
          lastMessage = now();
          return;
        }
        const full = message?.type === 'snapshot';
        if (!full && (!synced || message?.type !== 'update')) return;
        if (!Array.isArray(message.tickets) || message.tickets.some(t => !t || t.mode !== 'live' || !t.id)) return;
        lastMessage = now();
        synced = true;
        setState('connected');
        onTickets(message.tickets, full);
      };
    }
    connect('connecting');
    return {
      check() {
        if (source && now() - lastMessage >= 12000) connect('stale');
      },
      close() {
        source?.close();
        source = null;
      }
    };
  }

  const api = {mergeTickets, subscribe};
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.JournalLive = api;
})(globalThis);
