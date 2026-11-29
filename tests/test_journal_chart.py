import unittest
from html.parser import HTMLParser

from research.journal_chart import aggregate_ticks, bubble_ranks, chart_figure, chart_html


TICKET = dict(symbol='BTCUSDT', side='BUY', entry=100, stop=98, target=104,
              confirmedAt=10000, exitTime=1800300, exitPrice=104.5, status='TARGET')
TICKS = [
    dict(t=2000, price=100.0, qty=1, sell=False),
    dict(t=4000, price=100.5, qty=2, sell=True),
    dict(t=5000, price=99.5, qty=4, sell=None),
    dict(t=11000, price=100, qty=1, sell=False),
    dict(t=1800300, price=104.5, qty=3, sell=False),
    dict(t=1800400, price=100, qty=1, sell=False),
]


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.external = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and 'src' in dict(attrs):
            self.external.append(dict(attrs)['src'])


class JournalChartTests(unittest.TestCase):
    def test_real_ohlc_volume_side_and_distinct_periods(self):
        data = aggregate_ticks(iter(TICKS), bucket=1)
        self.assertEqual(len(data.bars), 2)
        bar = data.bars[0]
        self.assertEqual((bar.t, bar.open, bar.high, bar.low, bar.close),
                         (0, 100, 100.5, 99.5, 100))
        self.assertEqual((bar.buy, bar.sell, bar.unknown), (2, 2, 4))
        row = data.rows[100]
        self.assertEqual((row.volume, row.visits), (5, 2))
        self.assertEqual([r.visits for r in data.rows.values()], [2, 1, 1])
        self.assertEqual(sum(r.volume for r in data.rows.values()), 12)

    def test_bubble_ranks_match_upstream_after_warmup(self):
        # OrderFlowTicks._bubbles_chart, default BubblesFilter (see pinned source).
        delta = [((i * 13) % 23 - 11) * (1 + i % 3) for i in range(45)]
        self.assertEqual(bubble_ranks(delta)[19:], [
            70, 70, 50, 15, 100, 10, 75, 70, 25, 80, 25, 55, 20,
            90, 25, 70, 90, 20, 85, 5, 50, 45, 90, 40, 50, 95,
        ])

    def test_figure_marks_actual_trigger_levels_and_exit(self):
        fig = chart_figure(TICKET, iter(TICKS))
        traces = {tr.name: tr for tr in fig.data}
        self.assertEqual(traces['OHLC'].type, 'candlestick')
        self.assertEqual(tuple(traces['Entry'].y), (100,))
        self.assertEqual(tuple(traces['Exit'].y), (104.5,))
        self.assertEqual([shape.y0 for shape in fig.layout.shapes], [100, 98, 104])
        self.assertEqual(sum(traces['Volume profile'].x), 4)
        self.assertEqual(len(traces['Delta bubbles'].y), 2)
        self.assertIn('TPO', traces)

    def test_open_short_and_offline_html(self):
        ticket = {**TICKET, 'side': 'SELL', 'exitPrice': None, 'exitTime': None,
                  'status': 'OPEN', 'symbol': '</script><img src=x>'}
        fig = chart_figure(ticket, TICKS)
        self.assertFalse(any(t.name == 'Exit' for t in fig.data))
        self.assertEqual(next(t for t in fig.data if t.name == 'Entry').marker.symbol, 'triangle-down')
        html = chart_html(ticket, TICKS)
        parser = Scripts()
        parser.feed(html)
        self.assertEqual(parser.external, [])
        self.assertNotIn('</script><img src=x>', html)
        self.assertIn('Plotly.newPlot', html)
        self.assertIn('srlcarlg/srl-python-indicators', html)

    def test_waiting_and_incomplete_tickets_without_trades(self):
        for status, note in [('open', 'Waiting for the first recorded trade'), ('incomplete', 'No trades recorded')]:
            ticket = {**TICKET, 'status': status, 'exitPrice': None, 'exitTime': None}
            fig = chart_figure(ticket, [])
            self.assertFalse(any(trace.type == 'candlestick' for trace in fig.data))
            self.assertEqual([shape.y0 for shape in fig.layout.shapes], [100, 98, 104])
            self.assertTrue(any(note in annotation.text for annotation in fig.layout.annotations))

    def test_reject_out_of_order_recording(self):
        with self.assertRaisesRegex(ValueError, 'ordered'):
            chart_figure(TICKET, reversed(TICKS))

    def test_own_price_bars_keep_flow_and_boundary_candles(self):
        ticket = {**TICKET, 'confirmedAt': 10000, 'exitTime': 126000}
        ticks = [dict(t=t, price=p, qty=2, sell=False)
                 for t, p in [(5000, 150), (20000, 101), (70000, 102), (126000, 103), (128000, 200)]]
        own = [dict(time_ms=t, open=110, high=115, low=105, close=112)
               for t in [0, '1970-01-01T08:01:00+08:00', 120000, 180000]]
        native = {tr.name: tr for tr in chart_figure(ticket, ticks).data}
        traces = {tr.name: tr for tr in chart_figure(ticket, ticks, ohlc=iter(own)).data}
        self.assertEqual(list(traces['OHLC'].open), [101, 110, 103])
        self.assertEqual(list(traces['OHLC'].high), [101, 115, 103])
        for name in ['TPO', 'Volume profile', 'Delta bubbles', 'Entry', 'Exit']:
            self.assertEqual(traces[name].to_plotly_json(), native[name].to_plotly_json())
        self.assertEqual(sum(traces['Volume profile'].x), 6)

    def test_own_candles_validate_rows_and_window(self):
        valid = dict(t=60000, open='99', high=105, low=98, close=102)
        for rows, problem in [
                ([], 'empty'), ([{**valid, 't': '1970-01-01T00:01:00'}], 'timezone'),
                ([{**valid, 't': 60001}], 'minute'), ([valid, valid], 'increasing'),
                ([valid, {**valid, 't': 0}], 'increasing'), ([{**valid, 't': -1}], 'timestamp'),
                ([{**valid, 'close': 'nan'}], 'prices'), ([{**valid, 'low': 110}], 'prices'),
                ([{**valid, 'symbol': 'ETHUSDT'}], 'symbol'),
                ([{**valid, 't': 3600000}], 'overlap')]:
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, problem):
                chart_figure(TICKET, TICKS, ohlc=rows)

    def test_export_from_database_with_and_without_csv(self):
        import tempfile
        from pathlib import Path
        from research.journal_chart import main
        from research.trade_journal import Journal

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            db = path / 'tickets.sqlite3'
            journal = Journal(db)
            ticket = {**TICKET, 'level': 'POC', 'action': 'reclaim', 'trigger': 'sweep', 'quoteTime': 9999}
            ticket_id = journal.open_trade(ticket, mode='replay', source='test')
            for trade in TICKS:
                journal.tick(ticket['symbol'], trade['t'], trade['price'], trade['qty'], trade['sell'],
                             mode='replay', source='test')
            journal.commit()
            journal.close()
            csv = path / 'bars.csv'
            csv.write_text('time_ms,open,high,low,close\n60000,99,100,98,100\n')
            for own in [[], ['--ohlc', str(csv)]]:
                dest = path / 'chart.html'
                main(['--database', str(db), '--trade-id', ticket_id, '--output', str(dest), *own])
                self.assertIn('Supplied OHLC' if own else 'recorded trades in one UTC minute',
                              dest.read_text())
