"""Paper trades at the confirmed quote, valued at the first subsequent bracket-crossing print."""

import hashlib
import json
import math
import sqlite3
import time
from contextlib import closing
from pathlib import Path

SYMBOLS = ('BTCUSDT', 'ETHUSDT', 'SOLUSDT')
NOTIONAL = 1000
FEE_BPS = 5
SOURCE = 'Binance USD-M watcher'
FIELDS = (
    'symbol',
    'side',
    'entry',
    'stop',
    'target',
    'confirmedAt',
    'quoteTime',
    'level',
    'action',
    'trigger',
)


def read_db(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def trade_value(row, price):
    direction = 1 if row['side'] == 'BUY' else -1
    gross = direction * (price - row['entry']) * row['quantity']
    fees = (row['entry'] + price) * row['quantity'] * row['feeBps'] / 10000
    return gross, fees


def live_tickets(db):
    rows = db.execute("""
        SELECT trades.*, COALESCE(notes.note, '') AS note,
               COALESCE(tick.price, trades.exitPrice) AS lastPrice,
               COALESCE(tick.t, trades.exitTime) AS lastTradeTime
        FROM trades LEFT JOIN notes USING(id)
        LEFT JOIN ticks tick ON tick.rowid = CASE WHEN trades.status='open' THEN (
            SELECT rowid FROM ticks WHERE position=trades.rowid ORDER BY rowid DESC LIMIT 1
        ) END
        WHERE trades.mode='live' ORDER BY confirmedAt DESC, id
    """)
    result = []
    for row in rows:
        ticket = dict(row)
        ticket['openNetPnl'] = None
        if row['status'] == 'open' and row['lastPrice'] is not None:
            gross, fees = trade_value(row, row['lastPrice'])
            ticket['openNetPnl'] = gross - fees
        result.append(ticket)
    return result


def journal_events(db_path):
    """Start each subscription with an atomic snapshot. Coalesce commits for slow displays."""
    snapshot_sent = False
    while not Path(db_path).is_file():
        yield {'type': 'heartbeat'} if snapshot_sent else {'type': 'snapshot', 'tickets': []}
        snapshot_sent = True
        time.sleep(1)
    with closing(read_db(db_path)) as db:
        previous = {}
        version = None
        heartbeat = time.monotonic()
        while True:
            current_version = db.execute('PRAGMA data_version').fetchone()[0]
            if version != current_version:
                # Read the version first. A concurrent commit then appears here or on the next pass.
                version = current_version
                tickets = live_tickets(db)
                if not snapshot_sent:
                    yield {'type': 'snapshot', 'tickets': tickets}
                    snapshot_sent = True
                else:
                    changed = [row for row in tickets if row != previous.get(row['id'])]
                    if changed:
                        yield {'type': 'update', 'tickets': changed}
                previous = {row['id']: row for row in tickets}
            if time.monotonic() - heartbeat >= 4:
                yield {'type': 'heartbeat'}
                heartbeat = time.monotonic()
            time.sleep(0.1)


def list_trades(db_path, mode):
    if mode not in ('live', 'replay'):
        raise ValueError('Unknown journal mode')
    if not Path(db_path).is_file():
        return []
    with closing(read_db(db_path)) as db:
        if mode == 'live':
            return live_tickets(db)
        return [
            dict(r)
            for r in db.execute(
                "SELECT trades.*,COALESCE(notes.note,'') AS note FROM trades LEFT JOIN notes USING(id) "
                'WHERE mode=? ORDER BY confirmedAt DESC,id',
                (mode,),
            )
        ]


def chart_data(db_path, key):
    if not Path(db_path).is_file():
        raise KeyError(key)
    db = read_db(db_path)
    db.execute('BEGIN')
    row = db.execute('SELECT rowid AS position,* FROM trades WHERE id=?', (key,)).fetchone()
    if row is None:
        db.close()
        raise KeyError(key)
    cursor = db.execute('SELECT COALESCE(MAX(rowid), 0) FROM ticks WHERE position=?',
                        (row['position'],)).fetchone()[0]

    def ticks():
        try:
            for t, price, qty, sell in db.execute(
                'SELECT t,price,qty,sell FROM ticks WHERE position=? ORDER BY rowid', (row['position'],)
            ):
                yield dict(t=t, price=price, qty=qty, sell=None if sell is None else bool(sell))
        finally:
            db.close()

    return {**row, 'chartCursor': cursor}, ticks()


class Journal:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=60)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS trades (
              id TEXT NOT NULL UNIQUE,mode TEXT NOT NULL,source TEXT NOT NULL,symbol TEXT NOT NULL,side TEXT NOT NULL,
              entry REAL NOT NULL,stop REAL NOT NULL,target REAL NOT NULL,confirmedAt INTEGER NOT NULL,quoteTime INTEGER,
              level TEXT,levelPrice REAL,action TEXT,trigger TEXT,quantity REAL NOT NULL,notional REAL NOT NULL,feeBps REAL NOT NULL,
              status TEXT NOT NULL DEFAULT 'open',exitTime INTEGER,exitPrice REAL,grossPnl REAL,fees REAL,netPnl REAL,reason TEXT,
              lastAggId INTEGER);
            CREATE INDEX IF NOT EXISTS open_positions ON trades(mode,source,symbol,status);
            CREATE TABLE IF NOT EXISTS ticks(position INTEGER NOT NULL,t INTEGER NOT NULL,price REAL NOT NULL,qty REAL NOT NULL,sell INTEGER);
            CREATE INDEX IF NOT EXISTS ticks_by_position ON ticks(position);
            CREATE TABLE IF NOT EXISTS imports(source TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY,note TEXT NOT NULL);
        """)

    def open_trade(self, ticket, *, mode, source):
        data = {key: ticket[key] for key in FIELDS}
        symbol, side, entry, stop, target = (data[k] for k in FIELDS[:5])
        if mode not in ('live', 'replay') or symbol not in SYMBOLS or side not in ('BUY', 'SELL'):
            raise ValueError('Invalid paper trade')
        if not all(math.isfinite(p) and p > 0 for p in (entry, stop, target)):
            raise ValueError('Invalid bracket prices')
        if not (stop < entry < target if side == 'BUY' else target < entry < stop):
            raise ValueError('Brackets must straddle entry in the trade direction')
        identity = (mode, source, symbol, ticket['confirmedAt'], side, ticket['level'], ticket['trigger'])
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        data.update(
            id=key,
            mode=mode,
            source=source,
            quantity=NOTIONAL / entry,
            notional=NOTIONAL,
            feeBps=FEE_BPS,
            levelPrice=ticket.get('levelPrice'),
        )
        columns = ','.join(data)
        self.db.execute(
            f'INSERT INTO trades ({columns}) VALUES ({",".join(":" + k for k in data)}) ON CONFLICT(id) DO NOTHING',
            data,
        )
        return key

    def active(self, mode, source, symbol=None):
        sql = "SELECT rowid AS position,* FROM trades WHERE status='open' AND mode=? AND source=?"
        if symbol is not None:
            return self.db.execute(sql + ' AND symbol=?', (mode, source, symbol)).fetchall()
        return self.db.execute(sql + ' ORDER BY confirmedAt,id', (mode, source)).fetchall()

    def record(self, row, t, price, qty, sell):
        """Call in observed order on an open row. Return True only on closure."""
        if t <= row['confirmedAt']:
            return False
        if not all(math.isfinite(x) and x > 0 for x in (qty, price)) or sell not in (True, False, None):
            raise ValueError('Invalid observed trade')
        position = row['position']
        self.db.execute('INSERT INTO ticks VALUES(?,?,?,?,?)', (position, t, price, qty, sell))
        direction = 1 if row['side'] == 'BUY' else -1
        if direction * (price - row['stop']) <= 0:
            status = 'stop'
        elif direction * (price - row['target']) >= 0:
            status = 'target'
        else:
            return False
        gross, fees = trade_value(row, price)
        self.db.execute(
            'UPDATE trades SET status=?,exitTime=?,exitPrice=?,grossPnl=?,fees=?,netPnl=? WHERE rowid=?',
            (status, t, price, gross, fees, gross - fees, position),
        )
        return True

    def tick(self, symbol, t, price, qty, sell, *, mode, source):
        rows = self.active(mode, source, symbol)
        return len(rows) - sum(self.record(r, t, price, qty, sell) for r in rows)

    def interrupt(self, symbol, *, mode, source, reason):
        self.db.execute(
            "UPDATE trades SET status='incomplete',reason=? WHERE mode=? AND source=? AND symbol=? AND status='open'",
            (reason, mode, source, symbol),
        )

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.close()


def replay_imported(path, source):
    if not Path(path).is_file():
        return False
    with closing(read_db(path)) as db:
        return bool(db.execute('SELECT 1 FROM imports WHERE source=?', (source,)).fetchone())


def import_replay(dest_path, staged_path, source):
    """Publish a finished replay in one transaction; other readers never see a half-import."""
    journal = Journal(dest_path)
    db = journal.db
    try:
        db.execute('ATTACH DATABASE ? AS batch', (str(staged_path),))
        db.execute('BEGIN IMMEDIATE')
        if db.execute('INSERT OR IGNORE INTO imports VALUES(?)', (source,)).rowcount:
            db.execute(
                "INSERT INTO trades SELECT * FROM batch.trades WHERE source=? AND mode='replay'", (source,)
            )
            db.execute(
                """INSERT INTO ticks SELECT dest.rowid,t.t,t.price,t.qty,t.sell FROM batch.ticks t
                         JOIN batch.trades src ON src.rowid=t.position
                         JOIN main.trades dest ON dest.id=src.id WHERE src.source=? AND src.mode='replay' ORDER BY t.rowid""",
                (source,),
            )
        journal.commit()
    finally:
        journal.close()


def save_note(path, key, note):
    if not isinstance(key, str) or not isinstance(note, str) or len(note) > 4000:
        raise ValueError('Use a ticket ID and a note up to 4,000 characters.')
    journal = Journal(path)
    try:
        if not journal.db.execute('SELECT 1 FROM trades WHERE id=?', (key,)).fetchone():
            raise KeyError(key)
        journal.db.execute(
            'INSERT INTO notes VALUES (?,?) ON CONFLICT(id) DO UPDATE SET note=excluded.note', (key, note)
        )
        journal.commit()
    finally:
        journal.close()
