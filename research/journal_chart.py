"""Offline trade review with srlcarlg's default delta bubble filter.

Bubble strength follows OrderFlowTicks._bubbles_chart in
https://github.com/srlcarlg/srl-python-indicators/tree/25e5dfaaa8fa0aba36dc7b24490fdfd5cdffaf29
(Apache-2.0). Independently implemented for quantity-weighted recorded trades.
"""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from html import escape
from math import ceil, floor, isfinite
from pathlib import Path

from research.orderflow_report import auto_bucket

UPSTREAM = ('https://github.com/srlcarlg/srl-python-indicators/tree/'
            '25e5dfaaa8fa0aba36dc7b24490fdfd5cdffaf29')
GREEN, RED, INK = '#70e6d0', '#ff9097', '#edf3f6'
PANEL = '#111820'
MINUTE = 60000
HALF_HOUR = 30 * MINUTE


@dataclass
class Candle:
    t: int
    open: float
    high: float
    low: float
    close: float
    buy: float = 0
    sell: float = 0
    unknown: float = 0


@dataclass
class ProfileRow:
    volume: float = 0
    periods: set = field(default_factory=set)

    @property
    def visits(self):
        return len(self.periods)


@dataclass
class TickData:
    bars: list
    rows: dict
    bucket: float
    count: int
    last_time: int | None


def aggregate_ticks(ticks, bucket=None, start=0, end=None):
    """Read an ordered stream once. Memory tracks candles and price-row visits."""
    bars, rows = [], {}
    last = -1
    count = 0
    last_time = None
    for tick in ticks:
        t, price, qty = int(tick['t']), float(tick['price']), float(tick['qty'])
        if t < last:
            raise ValueError('recorded trades must be time ordered')
        if t < 0 or not (0 < price < float('inf') and 0 < qty < float('inf')):
            raise ValueError('invalid recorded trade')
        last = t
        if t < start or (end is not None and t > end):
            continue
        count += 1
        last_time = t
        if bucket is None:
            bucket = float(auto_bucket(Decimal(str(price))))
        minute = t // MINUTE * MINUTE
        if not bars or minute != bar.t:
            bar = Candle(minute, price, price, price, price)
            bars.append(bar)
        bar.high = max(bar.high, price)
        bar.low = min(bar.low, price)
        bar.close = price
        side = tick.get('sell')
        if side in (True, 1):
            bar.sell += qty
        elif side in (False, 0):
            bar.buy += qty
        else:
            bar.unknown += qty
        idx = floor(price / bucket + 1e-9)
        row = rows.get(idx)
        if row is None:
            row = rows[idx] = ProfileRow()
        row.volume += qty
        row.periods.add(t // HALF_HOUR)
    if not count:
        return TickData([], {}, 0, 0, None)
    return TickData(bars, rows, bucket, count, last_time)


def compact_profile(data):
    # Merge adjacent fine bins for legibility. Deduplicate periods across bins.
    rows = data.rows
    if not rows:
        return data
    stride = max(1, ceil((max(rows) - min(rows) + 1) / 72))
    if stride > 1:
        merged = {}
        for idx, row in rows.items():
            group = merged.setdefault(idx // stride, ProfileRow())
            group.volume += row.volume
            group.periods.update(row.periods)
        return TickData(data.bars, merged, data.bucket * stride, data.count, data.last_time)
    return data


def bubble_ranks(deltas):
    """20-bar EMA-normalized absolute delta, ranked against the latest 20 ratios."""
    ema = None
    ratios = deque(maxlen=20)
    ranks = []
    for delta in deltas:
        magnitude = abs(delta)
        ema = magnitude if ema is None else 2 / 21 * magnitude + (1 - 2 / 21) * ema
        ratio = round(magnitude / ema, 2) if ema else 0
        ratios.append(ratio)
        # Short recordings use their available bars during the upstream warm-up.
        ranks.append(round(100 * sum(r <= ratio for r in ratios) / len(ratios), 1))
    return ranks


def utc_time(timestamp):
    return datetime.fromtimestamp(float(timestamp) / 1000, timezone.utc).isoformat()


def minute_start(value):
    """Accept integer Unix milliseconds or timezone-qualified ISO 8601."""
    text = str(value)
    if text.isascii() and text.isdigit():
        t = int(text)
    else:
        try:
            date = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except ValueError as exc:
            raise ValueError('invalid timestamp') from exc
        if date.utcoffset() is None:
            raise ValueError('ISO timestamp requires an explicit timezone offset')
        elapsed = date - datetime(1970, 1, 1, tzinfo=timezone.utc)
        if elapsed.microseconds:
            raise ValueError('expected a UTC minute start')
        t = elapsed // timedelta(milliseconds=1)
    if not 0 <= t <= 253402300799999:
        raise ValueError('invalid timestamp')
    if t % MINUTE:
        raise ValueError('expected a UTC minute start')
    return t


def supplied_candles(rows, symbol, start, end, recorded):
    bars = []
    previous = None
    overlaps = False
    for index, row in enumerate(rows, 1):
        try:
            t = minute_start(row['time_ms'] if 'time_ms' in row else row['t'])
            if previous is not None and t <= previous:
                raise ValueError('minute timestamps must be strictly increasing')
            previous = t
            if 'symbol' in row and row['symbol'] != symbol:
                raise ValueError('bar symbol differs from the journal ticket')
            o, h, l, c = (float(row[k]) for k in ('open', 'high', 'low', 'close'))
            if not all(isfinite(p) for p in (o, h, l, c)) or not (0 < l <= min(o, c) <= max(o, c) <= h):
                raise ValueError('prices require positive finite OHLC with low ≤ open/close ≤ high')
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f'OHLC row {index}: {exc}') from exc
        if t <= end and t + MINUTE > start:
            overlaps = True
            if t >= start and t + MINUTE - 1 <= end:
                bars.append(Candle(t, o, h, l, c))
    if previous is None:
        raise ValueError('supplied OHLC is empty')
    if not overlaps:
        raise ValueError('supplied OHLC does not overlap the ticket window')
    # A full external candle at either edge can contain trades before entry or
    # after exit. Reconstruct only those partial minutes from in-window prints.
    bars.extend(bar for bar in recorded if bar.t < start or bar.t + MINUTE - 1 > end)
    return sorted(bars, key=lambda bar: bar.t)


def add_candles(fig, bars):
    import plotly.graph_objects as go

    fig.add_trace(go.Candlestick(
        name='OHLC', x=[utc_time(b.t) for b in bars], open=[b.open for b in bars], high=[b.high for b in bars],
        low=[b.low for b in bars], close=[b.close for b in bars],
        increasing_line_color=GREEN, decreasing_line_color=RED, whiskerwidth=0.4,
    ), row=1, col=1)


def add_recorded_traces(fig, data):
    import plotly.graph_objects as go

    bars = data.bars
    times = [utc_time(b.t) for b in bars]
    delta = [b.buy - b.sell for b in bars]
    ranks = bubble_ranks(delta)
    visible = [i for i, d in enumerate(delta) if d]
    fig.add_trace(go.Scatter(
        name='Delta bubbles', mode='markers', x=[times[i] for i in visible],
        y=[bars[i].close for i in visible],
        marker=dict(size=[6 + 4 * sum(ranks[i] >= threshold for threshold in (40, 70, 90, 97))
                          for i in visible], color=[GREEN if delta[i] > 0 else RED for i in visible],
                    opacity=0.52, line=dict(color=PANEL, width=0.7)),
        customdata=[[delta[i], ranks[i], bars[i].buy, bars[i].sell, bars[i].unknown]
                    for i in visible],
        hovertemplate=('%{x|%H:%M UTC}<br>Close %{y}<br>Delta %{customdata[0]:+.6g}'
                       '<br>Strength percentile %{customdata[1]}<br>Buy %{customdata[2]:.6g}'
                       ' · Sell %{customdata[3]:.6g} · Unknown %{customdata[4]:.6g}<extra></extra>'),
    ), row=1, col=1)

    keys = sorted(data.rows)
    prices = [(k + 0.5) * data.bucket for k in keys]
    intervals = [[k * data.bucket, (k + 1) * data.bucket] for k in keys]
    for col, name, field_name, color, caption in [
            (1, 'Volume profile', 'volume', '#6aa3c5', 'Traded quantity'),
            (2, 'TPO', 'visits', '#bea371', 'Half-hour periods')]:
        fig.add_trace(go.Bar(
            name=name, orientation='h', y=prices,
            x=[getattr(data.rows[k], field_name) for k in keys],
            width=data.bucket * 0.92, marker_color=color, customdata=intervals,
            hovertemplate=('Price [%{customdata[0]:.9g}, %{customdata[1]:.9g})<br>'
                           + caption + ' %{x:.8g}<extra></extra>'),
        ), row=2, col=col)
        fig.update_xaxes(title_text=caption, rangemode='tozero', row=2, col=col)
    fig.update_yaxes(matches='y2', showticklabels=False, row=2, col=2)


def chart_figure(ticket, ticks, ohlc=None, *, live=False):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    start = ticket['confirmedAt']
    exit_time = ticket.get('exitTime')
    if exit_time is not None and exit_time < start:
        raise ValueError('ticket exit precedes entry')
    data = aggregate_ticks(ticks, start=start, end=exit_time)
    profile = compact_profile(data)
    end = exit_time if exit_time is not None else (data.last_time if data.count else start)
    candles = (data.bars if ohlc is None
               else supplied_candles(ohlc, ticket['symbol'], start, end, data.bars))
    fig = make_subplots(
        rows=2, cols=2, specs=[[{'colspan': 2}, None], [{}, {}]],
        row_heights=[0.59, 0.41], vertical_spacing=0.19, horizontal_spacing=0.12,
        subplot_titles=['Price and order flow', 'Volume profile', 'TPO · 30 min'],
    )
    if candles or live:
        add_candles(fig, candles)
    if data.count or live:
        add_recorded_traces(fig, profile)
    if not data.count:
        waiting = str(ticket.get('status', '')).lower() == 'open'
        note = 'Waiting for the first recorded trade' if waiting else 'No trades recorded for this ticket'
        fig.add_annotation(name='empty-recording', x=0.5, y=0.18, xref='paper', yref='paper', text=note,
                           showarrow=False, bgcolor=PANEL, borderpad=4)
        for col in (1, 2):
            fig.update_xaxes(visible=False, row=2, col=col)
            fig.update_yaxes(visible=False, row=2, col=col)

    # Give the pending bracket a visible width before the first observation.
    if exit_time is None and end == start:
        end = start + MINUTE
    for key, color in [('entry', INK), ('stop', RED), ('target', GREEN)]:
        if ticket.get(key) is None:
            continue
        price = float(ticket[key])
        fig.add_shape(type='line', x0=utc_time(start), x1=utc_time(end), y0=price, y1=price,
                      line=dict(color=color, width=1.2, dash='dot'), row=1, col=1)
    marker = 'triangle-up' if ticket['side'] == 'BUY' else 'triangle-down'
    for name, t, price, symbol in [('Entry', ticket['confirmedAt'], ticket['entry'], marker),
                                    ('Exit', ticket.get('exitTime'), ticket.get('exitPrice'), 'x')]:
        if (t is not None and price is not None) or (live and name == 'Exit'):
            fig.add_trace(go.Scatter(
                name=name, x=[utc_time(t)] if t is not None else [],
                y=[float(price)] if price is not None else [], mode='markers',
                marker=dict(symbol=symbol, size=13, color=INK, line=dict(color=PANEL, width=1)),
                hovertemplate=name + ' %{y:.9g}<br>%{x|%Y-%m-%d %H:%M:%S UTC}<extra></extra>',
            ), row=1, col=1)
    fig.update_xaxes(rangeslider_visible=False, type='date', title_text='UTC',
                     tickformatstops=[dict(dtickrange=[None, MINUTE], value='%H:%M:%S\n%b %d'),
                                      dict(dtickrange=[MINUTE, None], value='%H:%M\n%b %d')],
                     row=1, col=1)
    fig.update_yaxes(title_text='Price', row=1, col=1)
    fig.update_layout(template='plotly_dark', paper_bgcolor=PANEL, plot_bgcolor=PANEL,
                      margin=dict(l=57, r=15, t=28, b=37),
                      showlegend=False, font=dict(family='Arial, sans-serif', size=11, color=INK),
                      hoverlabel=dict(namelength=-1), bargap=0)
    fig.update_annotations(selector=dict(showarrow=False, yref='paper'), font_size=13)
    fig.update_xaxes(gridcolor='#28323d', zerolinecolor='#445261')
    fig.update_yaxes(gridcolor='#28323d', zerolinecolor='#445261')
    fig.update_xaxes(dtick=1 if max((r.visits for r in profile.rows.values()), default=0) < 6 else None,
                     row=2, col=2)
    if live:
        fig.update_layout(uirevision=ticket['id'], meta=dict(
            id=ticket['id'], cursor=ticket['chartCursor'], start=start, bucket=data.bucket,
            last=data.last_time, bars=[[b.t,b.open,b.high,b.low,b.close,b.buy,b.sell,b.unknown] for b in data.bars],
            rows=[[idx, row.volume, sorted(row.periods)] for idx, row in data.rows.items()]))
    return fig


def chart_html(ticket, ticks, ohlc=None, *, live=False):
    """Render a standalone HTML chart with optional one-minute t/open/high/low/close rows."""
    live = live and ticket.get('mode') == 'live' and ticket.get('status') == 'open' and ohlc is None
    fig = chart_figure(ticket, ticks, ohlc, live=live)
    script = """const graph = document.getElementById('{plot_id}');
        const frame = graph.closest('main');
        new ResizeObserver(() => Plotly.Plots.resize(graph)).observe(frame);"""
    if live:
        script += (Path(__file__).resolve().parents[1] / 'web/journal-live-chart.js').read_text(encoding='utf-8')
        script += '\nJournalLiveChart.start(graph);'
    graph = fig.to_html(full_html=False, include_plotlyjs=True, include_mathjax=False,
                        default_height='100%',
                        post_script=script,
                        config=dict(responsive=True, displaylogo=False,
                                    displayModeBar=False))
    title = escape(f"{ticket['symbol']} {ticket['side']} trade chart")
    candles_note = ('Each candle groups the recorded trades in one UTC minute.' if ohlc is None else
                    'Supplied OHLC provides complete one-minute candles inside the ticket window. '
                    'Partial entry and final minutes use recorded executions. Missing candles are left blank.')
    levels = ' '.join(f'<span class="{key}">{label} {float(ticket[key]):.9g}</span>'
                      for key, label in [('entry', 'Entry'), ('stop', 'Stop'), ('target', 'Target'),
                                         ('exitPrice', 'Exit')] if ticket.get(key) is not None)
    live_label = '<span id="chartStreamStatus" role="status">Connecting…</span>' if live else ''
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>
*{{box-sizing:border-box}}html,body{{height:100%}}body{{display:flex;flex-direction:column;margin:0;
background:{PANEL};font:12px/1.45 -apple-system,BlinkMacSystemFont,Arial,sans-serif;color:#aab9c5}}
header{{flex:none;padding:8px 16px;display:flex;flex-wrap:wrap;gap:4px 16px;color:{INK};
font:11px/1.45 ui-monospace,Menlo,monospace}}header span:before{{content:'⋯ ';font-weight:bold}}
header .stop{{color:{RED}}}header .target{{color:{GREEN}}}header .exitPrice:before{{content:'× '}}
main{{flex:1;min-height:390px;position:relative}}main>div{{position:absolute;inset:0}}
footer{{flex:none;padding:5px 16px 8px}}p{{margin:2px 0}}a{{color:{GREEN}}}
</style></head><body><header>{levels}{live_label}</header><main aria-label="{title}">{graph}</main><footer>
<p>{candles_note} Green and red bubbles mark net buying and selling at the recorded minute close.</p>
<p>Bubble size ranks absolute delta relative to its 20-bar exponential average and recent percentile. Short windows use the available bars.
Volume sums traded quantity. TPO counts distinct half hours with trades in each row.
<a href="{UPSTREAM}" target="_blank" rel="noreferrer">Adapted from srlcarlg/srl-python-indicators</a>.</p>
</footer></body></html>"""


def csv_bars(path):
    import csv

    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, strict=True)
        header = reader.fieldnames or []
        required = {'time_ms', 'open', 'high', 'low', 'close'}
        if not required.issubset(header) or len(set(header)) != len(header):
            raise ValueError('expected unique CSV columns time_ms,open,high,low,close')
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f'CSV line {reader.line_num}: inconsistent number of fields')
            yield row


def main(argv=None):
    import argparse
    import csv
    import os
    import sqlite3
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from research.backtest_journal import DEFAULT_DATABASE
    from research.trade_journal import chart_data

    parser = argparse.ArgumentParser(
        description='Export a journal ticket as an interactive offline Plotly chart.',
        epilog='OHLC CSV columns: time_ms,open,high,low,close. Supply one row per UTC minute '
               'in increasing order, using Unix milliseconds or an ISO timestamp with Z or a UTC offset. '
               'An optional symbol column must match the ticket. Only full minutes within the trade '
               'use supplied OHLC. Partial boundary minutes use the recorded trades. For open and '
               'incomplete tickets, the final observation bounds the chart. All flow indicators use the '
               'journal executions. Omit --ohlc for entirely tick-derived candles.')
    parser.add_argument('--database', type=Path, default=DEFAULT_DATABASE,
                        help='read-only journal SQLite file (default: watcher database)')
    parser.add_argument('--trade-id', required=True, help='journal ticket id')
    parser.add_argument('--ohlc', type=Path, metavar='BARS.csv', help='optional one-minute price candles')
    parser.add_argument('--output', type=Path, required=True, metavar='CHART.html')
    args = parser.parse_args(argv)
    database = args.database.expanduser()
    csv_path = args.ohlc.expanduser() if args.ohlc else None
    output = args.output.expanduser()
    try:
        for source in [database, csv_path]:
            if source and (output.resolve() == source.resolve() or
                           (output.exists() and source.exists() and output.samefile(source))):
                raise ValueError('output would overwrite an input file')
        if output.suffix.lower() not in {'.html', '.htm'}:
            raise ValueError('choose an .html or .htm output file')
        if not database.is_file():
            raise ValueError(f'journal database not found: {database}')
        ticket, ticks = chart_data(database, args.trade_id)
        document = chart_html(ticket, ticks, csv_bars(csv_path) if csv_path else None)
        with TemporaryDirectory(dir=output.parent) as staging:
            draft = Path(staging) / 'chart.html'
            draft.write_text(document, encoding='utf-8')
            os.replace(draft, output)
        print(output)
    except KeyError:
        parser.exit(2, f'{parser.prog}: journal ticket not found: {args.trade_id}\n')
    except (ValueError, OSError, csv.Error, sqlite3.Error) as exc:
        parser.exit(2, f'{parser.prog}: {exc}\n')


if __name__ == '__main__':
    main()
