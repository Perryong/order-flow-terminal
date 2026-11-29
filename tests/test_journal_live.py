import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from research.trade_journal import Journal, SOURCE, list_trades
from server import Handler, ThreadingHTTPServer
from tests.test_trade_journal import ticket


class LiveJournalTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'journal.sqlite3'
        self.writer = Journal(self.path)
        self.addCleanup(self.writer.close)

    def open(self, side, when, mode='live'):
        key = self.writer.open_trade(ticket(side, when), mode=mode, source=SOURCE)
        self.writer.commit()
        return key

    def test_open_net_marks_use_last_recorded_trade_and_both_fees(self):
        self.open('BUY', 100)
        self.open('SELL', 101)
        self.assertIsNone(list_trades(self.path, 'live')[0]['openNetPnl'])
        self.writer.tick('ETHUSDT', 102, 100.5, 3, False, mode='live', source=SOURCE)
        self.writer.commit()
        short, long = list_trades(self.path, 'live')
        for row, expected in [(short, -6.0025), (long, 3.9975)]:
            self.assertEqual((row['lastPrice'], row['lastTradeTime']), (100.5, 102))
            self.assertAlmostEqual(row['openNetPnl'], expected)
            self.assertIsNone(row['netPnl'])

    def test_event_stream_pushes_new_confirmations_marks_and_only_the_first_close(self):
        class Quiet(Handler):
            def log_message(self, *args):
                pass

        with patch('server.JOURNAL_DB', self.path):
            server = ThreadingHTTPServer(('127.0.0.1', 0), Quiet)
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(thread.join)
            self.addCleanup(server.shutdown)
            conn = http.client.HTTPConnection(*server.server_address, timeout=3)
            self.addCleanup(conn.close)
            self.open('SELL', 100, mode='replay')
            conn.request('GET', '/api/journal-events')
            response = conn.getresponse()
            self.addCleanup(response.close)
            self.assertEqual(response.getheader('Content-Type'), 'text/event-stream')

            def receive():
                while line := response.readline():
                    if line.startswith(b'data:'):
                        event = json.loads(line[5:])
                        if event['type'] != 'heartbeat':
                            return event
                self.fail('Unexpected end of journal stream')

            self.assertEqual(receive(), {'type': 'snapshot', 'tickets': []})
            key = self.open('SELL', 101)
            opened = receive()
            self.assertEqual((opened['type'], opened['tickets'][0]['id']), ('update', key))
            self.writer.tick('ETHUSDT', 102, 100.5, 1, False, mode='live', source=SOURCE)
            self.writer.commit()
            self.assertAlmostEqual(receive()['tickets'][0]['openNetPnl'], -6.0025)
            for t, p in [(103, 97), (104, 104)]:
                self.writer.tick('ETHUSDT', t, p, 1, False, mode='live', source=SOURCE)
            self.writer.commit()
            closed = receive()['tickets'][0]
            self.assertEqual(
                (closed['status'], closed['exitTime'], closed['exitPrice']), ('target', 103, 97)
            )
            self.assertAlmostEqual(closed['netPnl'], 29.015)
            self.assertIsNone(closed['openNetPnl'])
