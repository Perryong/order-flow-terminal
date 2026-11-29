/* In the journal this bridges a sandboxed chart iframe. In the chart it updates
   the existing Plotly graph from the SQLite snapshot and later committed prints. */
(function (root) {
  'use strict';
  const minute = 60000;
  const buy = '#70e6d0', sell = '#ff9097';
  const iso = t => new Date(t).toISOString();

  function createState(seed) {
    return {
      id: seed.id, start: seed.start, cursor: seed.cursor, last: seed.last, bucket: seed.bucket,
      bars: seed.bars.map(bar => [...bar]), status: 'open',
      rows: new Map(seed.rows.map(([key, volume, periods]) => [key, {volume, periods:new Set(periods)}]))
    };
  }

  function applyBatch(state, batch) {
    if (batch.cursor < state.cursor) return;
    if (batch.cursor > state.cursor) {
      for (const [t, price, qty, side] of batch.ticks) {
        if (t < state.start || (batch.exitTime != null && t > batch.exitTime)) continue;
        if (!state.bucket) {
          const target = price * 0.0001, scale = 10 ** Math.floor(Math.log10(target));
          state.bucket = scale * (target / scale >= 5 ? 5 : target / scale >= 2 ? 2 : 1);
        }
        const time = Math.floor(t / minute) * minute;
        let bar = state.bars.at(-1);
        if (!bar || time !== bar[0]) {
          bar = [time, price, price, price, price, 0, 0, 0];
          state.bars.push(bar);
        }
        bar[2] = Math.max(bar[2], price);
        bar[3] = Math.min(bar[3], price);
        bar[4] = price;
        bar[side == null ? 7 : side ? 6 : 5] += qty;
        const key = Math.floor(price / state.bucket + 1e-9);
        let row = state.rows.get(key);
        if (!row) {
          row = {volume:0, periods:new Set()};
          state.rows.set(key,row);
        }
        row.volume += qty;
        row.periods.add(Math.floor(t / (30 * minute)));
        state.last = t;
      }
      state.cursor = batch.cursor;
    }
    state.status = batch.status;
    state.exitTime = batch.exitTime;
    state.exitPrice = batch.exitPrice;
    state.reason = batch.reason;
  }

  function chartView(state) {
    const candles = {x:[],open:[],high:[],low:[],close:[]};
    const bubbles = {x:[],y:[],customdata:[],size:[],color:[]};
    let average;
    const ratios = [];
    for (const [t,o,h,l,c,bought,sold,unknown] of state.bars) {
      const x = iso(t);
      candles.x.push(x); candles.open.push(o); candles.high.push(h); candles.low.push(l); candles.close.push(c);
      const delta = bought - sold, magnitude = Math.abs(delta);
      average = average == null ? magnitude : 2 / 21 * magnitude + (1 - 2 / 21) * average;
      const ratio = average ? magnitude / average : 0;
      // Match Python round(..., 2) on exact half-cent ties representable in binary.
      const scaled = ratio * 100;
      const strength = Number.isInteger(ratio * 8) && scaled % 1 === 0.5
        ? 2 * Math.round(scaled / 2) / 100 : Number(ratio.toFixed(2));
      ratios.push(strength);
      if (ratios.length > 20) ratios.shift();
      if (!delta) continue;
      const rank = Number((100 * ratios.filter(v => v <= strength).length / ratios.length).toFixed(1));
      bubbles.x.push(x); bubbles.y.push(c);
      bubbles.customdata.push([delta,rank,bought,sold,unknown]);
      bubbles.size.push(6 + 4 * [40,70,90,97].filter(v => rank >= v).length);
      bubbles.color.push(delta > 0 ? buy : sell);
    }
    const keys = [...state.rows.keys()].sort((a,b) => a-b);
    const stride = keys.length ? Math.max(1,Math.ceil((keys.at(-1) - keys[0] + 1)/72)) : 1;
    const width = state.bucket * stride, grouped = new Map();
    for (const key of keys) {
      const index = Math.floor(key / stride), row = state.rows.get(key);
      let value = grouped.get(index);
      if (!value) {
        value = {volume:0,periods:new Set()};
        grouped.set(index,value);
      }
      value.volume += row.volume;
      for (const period of row.periods) value.periods.add(period);
    }
    const y = [], quantities = [], visits = [], customdata = [];
    for (const [index, group] of grouped) {
      y.push((index + .5) * width);
      customdata.push([index * width,(index + 1) * width]);
      quantities.push(group.volume); visits.push(group.periods.size);
    }
    return {candles,bubbles,volume:{x:quantities,y,width:.92*width,customdata},
      tpo:{x:visits,y,width:.92*width,customdata}};
  }

  function subscribe(id, after, url, onBatch, onStatus, open = u => new EventSource(u),
                     schedule = setTimeout, cancel = clearTimeout) {
    let source, timer, stopped = false, delay = 750;
    function close() {
      stopped = true;
      source?.close();
      cancel(timer);
    }
    function connect() {
      if (stopped) return;
      source = open(url('/api/journal-chart-events?id=' + encodeURIComponent(id) + '&after=' + after));
      source.onopen = () => { delay = 750; onStatus('Live'); };
      source.onmessage = event => {
        if (stopped) return;
        const batch = JSON.parse(event.data);
        if (!Number.isSafeInteger(batch.cursor) || batch.cursor < after) return;
        onBatch(batch);
        after = batch.cursor;
        if (batch.status !== 'open') close();
      };
      source.onerror = () => {
        if (stopped) return;
        source.close();
        source.onerror = null;
        onStatus('Reconnecting…');
        timer = schedule(connect, delay);
        delay = Math.min(10000, delay * 2);
      };
    }
    connect();
    return close;
  }

  function attach(frame, id) {
    let stop;
    function ready(event) {
      const m = event.data;
      if (event.source !== frame.contentWindow || event.origin !== 'null' ||
          m?.type !== 'journal-chart-ready' || m.id !== id || !Number.isSafeInteger(m.cursor)) return;
      stop?.();
      const send = (type, data) => frame.contentWindow?.postMessage({type,id,token:m.token,data}, '*');
      stop = subscribe(id, m.cursor, path => root.MarketTraceBackend.url(path),
        batch => send('journal-chart-batch', batch), msg => send('journal-chart-status', msg));
    }
    root.addEventListener('message', ready);
    return () => { root.removeEventListener('message', ready); stop?.(); };
  }

  async function draw(graph, state) {
    const view = chartView(state);
    const traces = graph.data.map(trace => {
      switch (trace.name) {
        case 'OHLC': return {...trace,...view.candles};
        case 'Delta bubbles': {
          const {size,color,...points} = view.bubbles;
          return {...trace,...points,marker:{...trace.marker,size,color}};
        }
        case 'Volume profile': return {...trace,...view.volume};
        case 'TPO': return {...trace,...view.tpo};
        case 'Exit': return state.exitTime == null ? trace :
          {...trace, x:[iso(state.exitTime)], y:[state.exitPrice]};
        default: return trace;
      }
    });
    const end = state.exitTime ?? state.last ?? state.start + minute;
    const layout = {...graph.layout, shapes:graph.layout.shapes.map(shape => ({...shape,x1:iso(end)}))};
    if (state.bars.length) {
      layout.annotations = layout.annotations.filter(a => a.name !== 'empty-recording');
      for (const key of ['xaxis2','yaxis2','xaxis3','yaxis3']) layout[key] = {...layout[key],visible:true};
      layout.xaxis3.dtick = Math.max(0, ...view.tpo.x) < 6 ? 1 : null;
    } else if (state.status !== 'open') {
      layout.annotations = layout.annotations.map(a => a.name === 'empty-recording'
        ? {...a,text:'No trades recorded for this ticket'} : a);
    }
    await root.Plotly.react(graph,traces,layout,{responsive:true,displaylogo:false,displayModeBar:false});
  }

  function start(graph) {
    const state = createState(graph.layout.meta);
    const status = document.getElementById('chartStreamStatus');
    let scheduled = false, dirty = false, stop;
    const show = text => { status.textContent = text; };
    async function render() {
      dirty = false;
      try { await draw(graph,state); }
      catch { show('Chart update failed. Refresh to reconnect.'); }
      if (dirty) setTimeout(render, 80);
      else scheduled = false;
    }
    function receive(batch) {
      applyBatch(state, batch);
      if (state.status !== 'open') {
        const label = {target:'Target hit', stop:'Stopped', incomplete:'Incomplete', unavailable:'Unavailable'};
        show((label[state.status] || state.status) + (state.reason ? ' · ' + state.reason : ''));
        if (state.exitPrice != null && !document.querySelector('header .exitPrice')) {
          const span = document.createElement('span');
          span.className = 'exitPrice'; span.textContent = 'Exit ' + state.exitPrice;
          status.before(span);
        }
      }
      dirty = true;
      if (!scheduled) { scheduled = true; setTimeout(render, 80); }
    }
    function connect() {
      if (state.status !== 'open') return;
      if (root.parent === root) {
        stop = subscribe(state.id,state.cursor,path => path,receive,show);
        return;
      }
      const token = Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
      const handle = event => {
        const m = event.data;
        if (event.source !== root.parent || m?.token !== token || m.id !== state.id) return;
        if (m.type === 'journal-chart-batch') receive(m.data);
        else if (m.type === 'journal-chart-status') show(m.data);
      };
      root.addEventListener('message', handle);
      root.parent.postMessage({type:'journal-chart-ready',id:state.id,cursor:state.cursor,token}, '*');
      stop = () => root.removeEventListener('message', handle);
    }
    connect();
    root.addEventListener('pagehide', () => stop?.());
    root.addEventListener('pageshow', event => { if (event.persisted) connect(); });
  }

  const api = {attach,start,subscribe,createState,applyBatch,chartView};
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.JournalLiveChart = api;
})(globalThis);
