import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from server import Handler
from research.trade_journal import Journal, list_trades
from tests.test_trade_journal import ticket


class JournalWriteTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'journal.sqlite3'
        j = Journal(self.db)
        self.key = j.open_trade(ticket(), mode='live', source='test')
        j.commit()
        j.close()
        p = patch('server.JOURNAL_DB', self.db)
        p.start()
        self.addCleanup(p.stop)

        class Quiet(Handler):
            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Quiet)
        th = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        th.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(th.join)
        self.addCleanup(self.server.shutdown)
        self.origin = 'http://127.0.0.1:' + str(self.server.server_port)

    def post(self, path, data, origin=None):
        c = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        try:
            c.request(
                'POST',
                path,
                json.dumps(data),
                {'Content-Type': 'application/json', 'Origin': origin or self.origin},
            )
            r = c.getresponse()
            r.read()
            return r.status
        finally:
            c.close()

    def test_note_persists_after_reload_and_rejects_foreign_origin(self):
        url = '/api/journal-note'
        data = {'id': self.key, 'note': 'Reviewed the sweep.'}
        self.assertEqual(self.post(url, data, 'https://example.org'), 403)
        self.assertEqual(self.post(url, data), 200)
        self.assertEqual(list_trades(self.db, 'live')[0]['note'], data['note'])
        self.assertEqual(self.post(url, {**data, 'note': 'x' * 4001}), 400)

    def test_browser_replay_rejects_invalid_session_and_accepts_real_session_format(self):
        url = '/api/journal-replay'
        self.assertEqual(self.post(url, {}, 'https://example.org'), 403)
        self.assertEqual(self.post(url, {}), 400)
        session = {
            'version': 1,
            'symbol': 'ETHUSDT',
            'events': [
                {'type': 'depth', 't': 1, 'bids': [[99, 1]], 'asks': [[101, 1]]},
                {'type': 'trade', 't': 1, 'price': 100, 'qty': 1, 'sell': True},
            ],
        }
        self.assertEqual(self.post(url, session), 200)
        self.assertEqual(self.post(url, session), 200)
