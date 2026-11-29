import tempfile
from pathlib import Path
import unittest

from research.journal_feed import record_page, enqueue_saved
from research.trade_journal import Journal, SOURCE, chart_data, list_trades
from tests.test_trade_journal import ticket


def trade(i, t, p):
    return {'a': i, 'T': t, 'p': str(p), 'q': '1.0', 'm': False}


class FeedTest(unittest.TestCase):
    def test_inconsistent_exchange_times_across_pages_leave_trade_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'journal.sqlite3'
            journal = Journal(path)
            try:
                journal.open_trade(ticket(), mode='live', source=SOURCE)
                record_page(journal, journal.active('live', SOURCE)[0], [trade(50, 105, 100)])
                record_page(journal, journal.active('live', SOURCE)[0], [trade(51, 104, 103)])
                row = list_trades(path, 'live')[0]
                self.assertEqual(row['status'], 'incomplete')
                self.assertIsNone(row['netPnl'])
            finally:
                journal.close()

    def test_resume_exactly_once_and_preserve_first_crossing(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'journal.sqlite3'
            j = Journal(path)
            key = j.open_trade(ticket(), mode='live', source=SOURCE)
            j.commit()
            record_page(j, j.active('live', SOURCE)[0], [trade(50, 101, 100), trade(51, 101, 100.5)])
            j.close()
            j = Journal(path)
            row = j.active('live', SOURCE)[0]
            self.assertEqual(row['lastAggId'], 51)
            record_page(j, row, [trade(52, 102, 102.3), trade(53, 102, 98)])
            j.close()
            r, ticks = chart_data(path, key)
            self.assertEqual((r['status'], r['exitPrice']), ('target', 102.3))
            self.assertEqual(len(list(ticks)), 3)

    def test_missing_trade_before_trigger_makes_outcome_unknown(self):
        with tempfile.TemporaryDirectory() as d:
            j = Journal(Path(d) / 'x')
            j.open_trade(ticket(), mode='live', source=SOURCE)
            record_page(j, j.active('live', SOURCE)[0], [trade(10, 101, 100), trade(12, 102, 103)])
            j.close()
            self.assertEqual(list_trades(Path(d) / 'x', 'live')[0]['status'], 'incomplete')
