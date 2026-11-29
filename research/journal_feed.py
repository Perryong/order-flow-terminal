"""Follow durable watcher tickets using Binance's ordered USD-M aggregate-trade tape."""

import fcntl
import json
import logging
import os
import queue
import subprocess
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from research.trade_journal import Journal, SOURCE, SYMBOLS

LOG = logging.getLogger(__name__)


def enqueue_saved(journal, status_path, previous_stamp=None):
    """Recover the last ticket per symbol on installation and each durably spooled confirmation."""
    inbox = status_path.parent / 'journal-inbox'
    pending = sorted(inbox.glob('*.json'))
    # The status file follows the inbox write. It can also recover a ticket if that write failed.
    try:
        stamp = status_path.stat().st_mtime_ns
    except FileNotFoundError:
        stamp = None
    if stamp is not None and stamp != previous_stamp:
        for ticket in json.loads(status_path.read_text()).get('lastTickets', {}).values():
            journal.open_trade(ticket, mode='live', source=SOURCE)
    for path in pending:
        journal.open_trade(json.loads(path.read_text()), mode='live', source=SOURCE)
    journal.commit()
    for path in pending:
        path.unlink(missing_ok=True)
    return stamp


def mark_incomplete(journal, row, reason):
    journal.db.execute(
        "UPDATE trades SET status='incomplete',reason=? WHERE rowid=?", (reason, row['position'])
    )


def record_page(journal, row, page):
    last_id = row['lastAggId']
    with journal.db:
        observation = journal.db.execute(
            'SELECT t FROM ticks WHERE position=? ORDER BY rowid DESC LIMIT 1', (row['position'],)
        ).fetchone()
        last_time = observation['t'] if observation else row['confirmedAt']
        for event in page:
            event_id = event['a']
            if last_id is not None and event_id != last_id + 1:
                mark_incomplete(journal, row, f'Aggregate trade ID gap after {last_id}')
                break
            event_time = int(event['T'])
            if event_time < last_time:
                mark_incomplete(journal, row, 'Exchange trade time moved backwards')
                break
            last_id = event_id
            last_time = event_time
            if journal.record(row, event_time, float(event['p']), float(event['q']), event['m']):
                break
        journal.db.execute('UPDATE trades SET lastAggId=? WHERE rowid=?', (last_id, row['position']))


class TapeWindow:
    """The most recent contiguous suffix of one symbol's aggregate tape."""

    def __init__(self, capacity=8192):
        self.capacity = capacity
        self.events = OrderedDict()
        self.seen_at = 0.0

    def observe(self, event):
        event_id = event['a']
        if self.events:
            latest = next(reversed(self.events))
            if event_id <= latest:
                return
            if event_id != latest + 1:
                self.events.clear()
        self.events[event_id] = event
        if len(self.events) > self.capacity:
            self.events.popitem(last=False)
        self.seen_at = time.monotonic()

    def stale(self, now):
        if not self.events or now - self.seen_at > 2:
            return True
        latest = self.events[next(reversed(self.events))]
        return time.time() - latest['T'] / 1000 > 5

    def advance(self, journal, row):
        """Return False when the ticket needs REST to establish continuity."""
        if not self.events:
            return False
        first = next(iter(self.events))
        last = next(reversed(self.events))
        cursor = row['lastAggId']
        if cursor is None:
            # A print at or before confirmation proves the start boundary on
            # this contiguous tape. A socket opened later needs REST to seed it.
            if self.events[first]['T'] > row['confirmedAt']:
                return False
            start = next((i for i, e in self.events.items() if e['T'] > row['confirmedAt']), last + 1)
        else:
            start = cursor + 1
            if start < first or cursor > last:
                return False
        if start <= last:
            record_page(journal, row, (self.events[i] for i in range(start, last + 1)))
        return True


def recovery_params(row):
    params = dict(symbol=row['symbol'], limit=1000)
    if row['lastAggId'] is None:
        start = row['confirmedAt'] + 1
        end = min(start + 3599999, int(time.time() * 1000))
        if end < start:
            return None
        params.update(startTime=start, endTime=end)
    else:
        params['fromId'] = row['lastAggId'] + 1
    return params


def fetch_page(params):
    request = Request(
        'https://fapi.binance.com/fapi/v1/aggTrades?' + urlencode(params),
        headers={'User-Agent': 'MarketTrace-Journal/1'},
    )
    with urlopen(request, timeout=10) as response:
        page = json.load(response)
    if not isinstance(page, list):
        raise ValueError('Unexpected Binance trade response')
    return page


def apply_recovery(journal, params, page):
    # Re-read durable cursors: WebSocket ticks can advance or close tickets
    # while the HTTP request is in flight. Share the response across tickets.
    for row in journal.active('live', SOURCE, params['symbol']):
        cursor = row['lastAggId']
        if not page:
            if (cursor is None and params.get('startTime') == row['confirmedAt'] + 1
                    and params['endTime'] - params['startTime'] == 3599999):
                with journal.db:
                    mark_incomplete(journal, row, 'No trade history returned in the first hour after confirmation')
            continue
        if cursor is None:
            start = row['confirmedAt'] + 1
            if params.get('startTime', float('inf')) > start and page[0]['T'] >= start:
                continue
            index = next((i for i, e in enumerate(page) if e['T'] >= start), len(page))
        else:
            wanted = cursor + 1
            if page[0]['a'] > wanted and params.get('fromId') != wanted:
                continue
            index = next((i for i, e in enumerate(page) if e['a'] >= wanted), len(page))
        if index < len(page):
            record_page(journal, row, page[index:])


class Recovery:
    """Keep Binance HTTP waits and rate limits off the socket and SQLite writer."""

    def __init__(self, pool):
        self.pool = pool
        self.pending = None
        self.next_request = 0
        self.attempts = {}

    def poll(self, journal, rows, now):
        if self.pending:
            params, future = self.pending
            if not future.done():
                return
            self.pending = None
            try:
                page = future.result()
            except HTTPError as err:
                retry = (err.headers.get('Retry-After') or '') if err.headers else ''
                delay = 60 if err.code in (418, 429) else 5
                self.next_request = now + max(delay, int(retry) if retry.isdigit() else 0)
                LOG.warning('Trade journal REST recovery received HTTP %s', err.code)
            except (OSError, HTTPException, ValueError):
                self.next_request = now + 5
                LOG.exception('Trade journal will retry Binance REST recovery')
            else:
                apply_recovery(journal, params, page)
            return
        self.attempts = {r['id']: self.attempts.get(r['id'], 0) for r in rows}
        if rows and now >= self.next_request:
            row = min(rows, key=lambda r: self.attempts[r['id']])
            params = recovery_params(row)
            self.attempts[row['id']] = now
            if params:
                self.pending = (params, self.pool.submit(fetch_page, params))
                self.next_request = now + 1


def receive_socket(incoming):
    relay = Path(__file__).resolve().parents[1] / 'scripts/journal_stream.js'
    while True:
        try:
            command = [os.environ.get('MARKET_TRACE_NODE') or 'node', str(relay)]
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
                try:
                    for line in process.stdout:
                        incoming.put(json.loads(line))
                finally:
                    process.terminate()
        except (OSError, ValueError):
            LOG.exception('Trade journal will retry its Binance WebSocket relay')
        time.sleep(2)


def collect(db_path, status_path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with db_path.with_suffix('.lock').open('a') as lock:
        # Only the elected listener owns the socket, recovery worker and cursors.
        fcntl.flock(lock, fcntl.LOCK_EX)
        incoming = queue.Queue(maxsize=8192)
        threading.Thread(target=receive_socket, args=(incoming,), name='journal-websocket', daemon=True).start()
        journal = Journal(db_path)
        tapes = {symbol: TapeWindow() for symbol in SYMBOLS}
        next_inbox = 0
        status_stamp = None
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='journal-rest') as pool:
            recovery = Recovery(pool)
            try:
                while True:
                    try:
                        now = time.monotonic()
                        if now >= next_inbox:
                            try:
                                status_stamp = enqueue_saved(journal, status_path, status_stamp)
                                next_inbox = now + 0.25
                            except Exception:
                                journal.db.rollback()
                                LOG.exception('Trade journal will retry its watcher inbox')
                                next_inbox = now + 2
                        for _ in range(8192):
                            try:
                                event = incoming.get_nowait()
                            except queue.Empty:
                                break
                            tapes[event['s']].observe(event)
                        missing = []
                        for row in journal.active('live', SOURCE):
                            tape = tapes[row['symbol']]
                            if not tape.advance(journal, row) or tape.stale(now):
                                missing.append(row)
                        recovery.poll(journal, missing, now)
                    except Exception:
                        journal.db.rollback()
                        LOG.exception('Trade journal will retry after an input or storage error')
                        time.sleep(1)
                    time.sleep(0.05)
            finally:
                journal.close()


def start_collector(db_path, status_path):
    threading.Thread(
        target=collect, args=(Path(db_path), Path(status_path)), name='trade-journal', daemon=True
    ).start()
