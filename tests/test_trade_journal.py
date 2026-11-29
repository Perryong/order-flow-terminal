import tempfile
import unittest
from pathlib import Path

from research.trade_journal import Journal, chart_data, list_trades


def ticket(side='BUY', time=100):
    return dict(
        symbol='ETHUSDT',
        confirmedAt=time,
        quoteTime=time - 1,
        entry=100,
        stop=99 if side == 'BUY' else 101,
        target=102 if side == 'BUY' else 98,
        side=side,
        level='POC',
        action='reclaim',
        trigger='sweep',
    )


class JournalTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / 'journal.sqlite3'
        self.j = Journal(self.db)
        self.addCleanup(self.j.close)

    def test_first_subsequent_tick_wins_and_fees_use_both_fills(self):
        key = self.j.open_trade(ticket(), mode='replay', source='sessionA')
        for t, p in [(99, 98), (100, 103), (101, 100.5), (102, 98.5), (102, 103)]:
            self.j.tick('ETHUSDT', t, p, 1, False, mode='replay', source='sessionA')
        self.j.commit()
        row, ticks = chart_data(self.db, key)
        self.assertEqual((row['status'], row['exitTime'], row['exitPrice']), ('stop', 102, 98.5))
        self.assertAlmostEqual(row['grossPnl'], -15)
        self.assertAlmostEqual(row['fees'], 0.9925)
        self.assertAlmostEqual(row['netPnl'], -15.9925)
        self.assertEqual([x['price'] for x in ticks], [100.5, 98.5])
        self.assertEqual(self.j.open_trade(ticket(), mode='replay', source='sessionA'), key)
        self.assertEqual(len(list_trades(self.db, 'replay')), 1)

    def test_short_target_and_independent_overlapping_trades(self):
        for t in [100, 101]:
            self.j.open_trade(ticket('SELL', t), mode='replay', source='file')
        self.j.open_trade(ticket(), mode='live', source='watcher')
        self.j.tick('ETHUSDT', 102, 98, 0.5, True, mode='replay', source='file')
        self.j.commit()
        rows = list_trades(self.db, 'replay')
        self.assertEqual([r['status'] for r in rows], ['target', 'target'])
        self.assertAlmostEqual(rows[0]['netPnl'], 19.01)
        self.assertEqual(list_trades(self.db, 'live')[0]['status'], 'open')

    def test_gap_has_no_imputed_exit_and_history_survives_reopen(self):
        key = self.j.open_trade(ticket(), mode='replay', source='gap')
        self.j.interrupt('ETHUSDT', mode='replay', source='gap', reason='recording gap')
        self.j.commit()
        row, _ = chart_data(self.db, key)
        self.assertEqual(row['status'], 'incomplete')
        self.assertIsNone(row['netPnl'])
        self.assertEqual(row['reason'], 'recording gap')
        with self.assertRaises(KeyError):
            chart_data(self.db, 'missing')
