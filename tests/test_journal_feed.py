import tempfile
from pathlib import Path
import unittest

from research.journal_feed import Recovery, TapeWindow, apply_recovery, record_page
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


class SharedStreamTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'journal.sqlite3'
        self.j = Journal(self.path)
        self.addCleanup(self.j.close)
        self.tape = TapeWindow()

    def open(self, at):
        return self.j.open_trade(ticket(time=at), mode='live', source=SOURCE)

    def consume(self):
        for row in self.j.active('live', SOURCE):
            self.tape.advance(self.j, row)

    def prices(self, key):
        row, ticks = chart_data(self.path, key)
        return (row['status'], row['lastAggId'], [x['price'] for x in ticks])

    def test_warm_socket_seeds_all_tickets_and_preserves_same_ms_order(self):
        self.tape.observe(trade(40, 99, 100))
        first = self.open(100)
        second = self.open(101)
        for e in [trade(41, 100, 98), trade(42, 101, 100.5), trade(43, 102, 102.4), trade(44, 102, 98)]:
            self.tape.observe(e)
        self.consume()
        self.assertEqual(self.prices(first), ('target', 43, [100.5, 102.4]))
        self.assertEqual(self.prices(second), ('target', 43, [102.4]))

    def test_socket_gap_waits_for_rest_and_stale_page_never_duplicates_ticks(self):
        key = self.open(100)
        for e in [trade(1, 100, 100), trade(2, 101, 100.2)]:
            self.tape.observe(e)
        self.consume()
        self.tape.observe(trade(4, 103, 103))
        self.consume()
        self.assertEqual(self.prices(key), ('open', 2, [100.2]))
        # A missing execution crossed the stop before the later streamed target.
        params = dict(symbol='ETHUSDT', fromId=3)
        page = [trade(3, 102, 98.5), trade(4, 103, 103)]
        apply_recovery(self.j, params, page)
        self.consume()
        apply_recovery(self.j, params, page)
        self.assertEqual(self.prices(key), ('stop', 3, [100.2, 98.5]))

    def test_cold_socket_requires_time_bootstrap_and_hands_off_to_buffered_stream(self):
        first = self.open(100)
        second = self.open(101)
        self.j.commit()
        self.tape.observe(trade(53, 104, 102))
        self.consume()
        self.assertEqual(self.prices(first), ('open', None, []))
        apply_recovery(self.j, dict(symbol='ETHUSDT', startTime=101, endTime=103),
                       [trade(51, 101, 100.1), trade(52, 102, 100.2)])
        self.consume()
        self.assertEqual(self.prices(first), ('target', 53, [100.1, 100.2, 102.0]))
        self.assertEqual(self.prices(second), ('target', 53, [100.2, 102.0]))

    def test_pending_rest_does_not_block_socket_or_reapply_an_advanced_page(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from unittest.mock import patch
        key = self.open(100)
        self.j.commit()
        entered, release = Event(), Event()

        def slow_history(_):
            entered.set()
            release.wait(2)
            return [trade(51, 101, 100.1), trade(52, 102, 100.2), trade(53, 103, 100.3)]

        with patch('research.journal_feed.fetch_page', slow_history), ThreadPoolExecutor(1) as pool:
            recovery = Recovery(pool)
            rows = self.j.active('live', SOURCE)
            recovery.poll(self.j, rows, 10)
            try:
                self.assertTrue(entered.wait(1))
                recovery.poll(self.j, rows, 10.01)
                for event in [trade(50, 100, 100), trade(51, 101, 100.1), trade(52, 102, 100.2)]:
                    self.tape.observe(event)
                self.consume()
                self.assertEqual(self.prices(key), ('open', 52, [100.1, 100.2]))
            finally:
                release.set()
            recovery.pending[1].result(timeout=1)
            recovery.poll(self.j, [], 10.05)
            self.assertEqual(self.prices(key), ('open', 53, [100.1, 100.2, 100.3]))
