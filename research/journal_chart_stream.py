"""Stream newly committed journal prints after an initial chart snapshot."""

import time
from contextlib import closing

from research.trade_journal import read_db


def chart_events(request):
    path, key, after = request
    limit = 2048
    heartbeat = 0
    with closing(read_db(path)) as db:
        while True:
            # Read prints and terminal status from the same committed snapshot.
            # No transaction stays open while waiting for the next commit.
            db.execute('BEGIN')
            ticket = db.execute('SELECT rowid,status,exitTime,exitPrice,reason FROM trades WHERE id=?',
                                (key,)).fetchone()
            if ticket is None:
                db.rollback()
                yield dict(cursor=after, ticks=[], status='unavailable', reason='Ticket no longer available')
                return
            rows = db.execute(
                'SELECT rowid,t,price,qty,sell FROM ticks WHERE position=? AND rowid>? ORDER BY rowid LIMIT ?',
                (ticket['rowid'], after, limit + 1)).fetchall()
            db.commit()
            more = len(rows) > limit
            page = rows[:limit]
            status = 'open' if more else ticket['status']
            if page or status != 'open':
                if page:
                    after = page[-1]['rowid']
                yield dict(cursor=after, ticks=[list(row)[1:] for row in page], status=status,
                           exitTime=None if more else ticket['exitTime'],
                           exitPrice=None if more else ticket['exitPrice'], reason=None if more else ticket['reason'])
                heartbeat = time.monotonic()
            elif time.monotonic() - heartbeat >= 10:
                heartbeat = time.monotonic()
                yield None
            if status != 'open':
                return
            if not more:
                time.sleep(0.5)
