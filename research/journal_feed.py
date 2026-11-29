"""Follow durable watcher tickets using Binance's ordered USD-M aggregate-trade tape."""

import fcntl
import json
import logging
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from research.trade_journal import Journal, SOURCE

LOG = logging.getLogger(__name__)


def enqueue_saved(journal, status_path):
    """Recover the last ticket per symbol on installation and each durably spooled confirmation."""
    inbox = status_path.parent / 'journal-inbox'
    pending = sorted(inbox.glob('*.json'))
    # The status file follows the inbox write. It can also recover a ticket if that write failed.
    if status_path.is_file():
        for ticket in json.loads(status_path.read_text()).get('lastTickets', {}).values():
            journal.open_trade(ticket, mode='live', source=SOURCE)
    for path in pending:
        journal.open_trade(json.loads(path.read_text()), mode='live', source=SOURCE)
    journal.commit()
    for path in pending:
        path.unlink(missing_ok=True)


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


def follow(journal, row):
    params = dict(symbol=row['symbol'], limit=1000)
    if row['lastAggId'] is None:
        start = row['confirmedAt'] + 1
        # The API limits time-filtered requests to a one-hour interval.
        end = min(start + 3599999, int(time.time() * 1000) - 1000)
        if end < start:
            return
        params.update(startTime=start, endTime=end)
    else:
        params['fromId'] = row['lastAggId'] + 1
    request = Request(
        'https://fapi.binance.com/fapi/v1/aggTrades?' + urlencode(params),
        headers={'User-Agent': 'MarketTrace-Journal/1'},
    )
    with urlopen(request, timeout=10) as response:
        page = json.load(response)
    if not isinstance(page, list):
        raise ValueError('Unexpected Binance trade response')
    if not page and 'endTime' in params and end - start == 3599999:
        with journal.db:
            mark_incomplete(journal, row, 'No trade history returned in the first hour after confirmation')
        return
    record_page(journal, row, page)


def collect(db_path, status_path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Multiple local HTTP listeners can share the journal; only one requests trade pages.
    with db_path.with_suffix('.lock').open('a') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(10)
        journal = Journal(db_path)
        attempts = {}
        try:
            while True:
                delay = 1
                try:
                    enqueue_saved(journal, status_path)
                    rows = journal.active('live', SOURCE)
                    attempts = {r['id']: attempts.get(r['id'], 0) for r in rows}
                    if rows:
                        row = min(rows, key=lambda r: attempts[r['id']])
                        attempts[row['id']] = time.monotonic()
                        follow(journal, row)
                except HTTPError as err:
                    journal.db.rollback()
                    delay = 60 if err.code in (418, 429) else 5
                    retry = err.headers.get('Retry-After', '')
                    if retry.isdigit():
                        delay = max(delay, int(retry))
                    LOG.warning('Trade journal will retry Binance HTTP %s in %ss', err.code, delay)
                except Exception:
                    journal.db.rollback()
                    LOG.exception('Trade journal will retry after an input or storage error')
                    delay = 5
                time.sleep(delay)
        finally:
            journal.close()


def start_collector(db_path, status_path):
    threading.Thread(
        target=collect, args=(Path(db_path), Path(status_path)), name='trade-journal', daemon=True
    ).start()
