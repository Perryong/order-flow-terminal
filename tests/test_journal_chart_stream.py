from pathlib import Path
import tempfile
import unittest

from research.journal_chart import chart_html
from research.journal_chart_stream import chart_events
from research.trade_journal import Journal, chart_data
from tests.test_trade_journal import ticket


class ChartStreamTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'journal.db'
        self.db = Journal(self.path)
        self.addCleanup(self.db.close)
        self.scope = dict(mode='live', source='fixture')
        self.key = self.db.open_trade(ticket(), **self.scope)
        self.db.commit()

    def trade(self, t, p):
        self.db.tick('ETHUSDT', t, p, .25, False, **self.scope)
        self.db.commit()

    def test_snapshot_watermark_and_new_commits_including_terminal(self):
        self.trade(101, 100)
        initial, ticks = chart_data(self.path, self.key)
        cursor = initial['chartCursor']
        self.trade(102, 101)
        self.assertEqual([t['t'] for t in ticks], [101])
        stream = chart_events((self.path, self.key, cursor))
        first = next(stream)
        self.assertEqual(first['ticks'], [[102,101,.25,0]])
        self.assertEqual(first['status'], 'open')
        stream.close()
        self.trade(103, 103)
        terminal = chart_events((self.path, self.key, first['cursor']))
        last = next(terminal)
        self.assertEqual((last['ticks'], last['status'], last['exitPrice']), ([[103,103,.25,0]], 'target', 103))
        self.assertEqual(list(terminal), [])

    def test_incomplete_at_same_cursor(self):
        self.db.interrupt('ETHUSDT', reason='trade gap', **self.scope)
        self.db.commit()
        [last] = list(chart_events((self.path,self.key,0)))
        self.assertEqual((last['ticks'], last['status'], last['reason']), ([], 'incomplete', 'trade gap'))

    def test_pending_live_bootstrap_and_offline_export(self):
        initial, ticks = chart_data(self.path, self.key)
        html = chart_html(initial, ticks, live=True)
        self.assertIn('JournalLiveChart.start', html)
        self.assertIn('journal-chart-events', html)
        self.assertNotIn('JournalLiveChart.start', chart_html(initial, []))

    def test_terminal_is_delivered_after_entire_backlog(self):
        with self.db.db:
            position = self.db.active(**self.scope)[0]['position']
            self.db.db.executemany('INSERT INTO ticks VALUES(?,?,?,?,?)',
                                   ((position, 200+i, 100, 1, 0) for i in range(2050)))
        self.trade(2250, 104)
        pages = list(chart_events((self.path, self.key, 0)))
        self.assertEqual([(len(p['ticks']), p['status']) for p in pages],
                         [(2048, 'open'), (3, 'target')])
        self.assertIsNone(pages[0]['exitTime'])
        self.assertEqual(pages[1]['exitTime'], 2250)
        self.assertEqual([p['cursor'] for p in pages], [2048, 2051])
