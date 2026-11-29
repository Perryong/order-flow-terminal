import http.client
import json
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from server import Handler, JOURNAL_DB, ThreadingHTTPServer


class JournalHTTPTest(unittest.TestCase):
    def setUp(self):
        class QuietHandler(Handler):
            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01})
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.lists = Mock(side_effect=lambda db, mode: [{'id': mode + '-ticket', 'mode': mode}])
        self.data = Mock(return_value=({'id': 'ticket'}, []))
        self.html = Mock(return_value='<!doctype html><p>Trade chart</p>')
        modules = {'research.trade_journal': SimpleNamespace(list_trades=self.lists, chart_data=self.data),
                   'research.journal_chart': SimpleNamespace(chart_html=self.html)}
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, path, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=2)
        try:
            connection.request('GET', path, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.headers, response.read().decode()
        finally:
            connection.close()

    def test_separate_modes_and_chart_contract(self):
        for mode in ('live', 'replay'):
            status, headers, body = self.get('/api/journal?mode=' + mode)
            self.assertEqual(status, 200)
            self.assertEqual(headers.get('Cache-Control'), 'no-store')
            self.assertEqual(json.loads(body), [{'id': mode + '-ticket', 'mode': mode}])
            self.lists.assert_called_with(JOURNAL_DB, mode)
        status, headers, body = self.get('/api/journal-chart?id=ticket')
        self.assertEqual(status, 200)
        self.assertIn('text/html', headers.get('Content-Type'))
        self.assertEqual(body, self.html.return_value)
        self.data.assert_called_once_with(JOURNAL_DB, 'ticket')
        self.html.assert_called_once_with(*self.data.return_value, live=True)

    def test_validation_origins_and_missing_tickets(self):
        for query in ('', '?mode=other', '?mode=live&mode=replay'):
            self.assertEqual(self.get('/api/journal' + query)[0], 400)
        for query in ('', '?id=', '?id=a&id=b'):
            self.assertEqual(self.get('/api/journal-chart' + query)[0], 400)
        for path in ('/api/journal?mode=live', '/api/journal-chart?id=a',
                     '/api/journal-events', '/api/journal-chart-events?id=a&after=42'):
            self.assertEqual(self.get(path, {'Origin': 'https://other.test'})[0], 403)
        for query in ('?after=0', '?id=a&after=-1', '?id=a&after=0&after=1',
                      '?id=a&after=9223372036854775808'):
            self.assertEqual(self.get('/api/journal-chart-events' + query)[0], 400)
        self.data.side_effect = KeyError('missing')
        self.assertEqual(self.get('/api/journal-chart?id=missing')[0], 404)
        self.data.side_effect = None
        self.html.side_effect = ValueError('no recorded trades')
        status, _, body = self.get('/api/journal-chart?id=open')
        self.assertEqual(status, 422)
        self.assertEqual(json.loads(body)['error'], 'no recorded trades')

    def test_navigation_and_allowlisted_assets(self):
        for path in ('/', '/swing.html'):
            self.assertIn('href="journal.html"', self.get(path)[2])
        for path in ('/journal.html', '/journal.js', '/journal.css', '/journal-live.js', '/journal-live-chart.js'):
            self.assertEqual(self.get(path)[0], 200)
        self.assertEqual(self.get('/journal.sqlite3')[0], 404)
