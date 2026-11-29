"""Replay Market Trace crypto session exports into the paper trade journal."""
import argparse
from itertools import islice
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE = Path.home() / "Library/Application Support/Market Trace/crypto-alerts/journal.sqlite3"


def replay_file(journal, path, imported=None):
    command = [os.environ.get("MARKET_TRACE_NODE") or "node", str(ROOT / "scripts/journal_session.js"), str(path)]
    confirmations = 0
    active = False
    ended = False
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf-8") as worker:
        try:
            with worker.stdout as stream:
                header = stream.readline()
                if not header:
                    if worker.wait():
                        raise subprocess.CalledProcessError(worker.returncode, command)
                    raise ValueError(f"No replay header in {path}")
                tag, symbol, source = json.loads(header)
                if tag != "session":
                    raise ValueError(f"Invalid replay header in {path}")
                if imported and imported(source):
                    worker.kill()
                    return symbol, source, None
                context = dict(mode="replay", source=source)
                # Keep the staging transaction bounded even on a full-day recording.
                while batch := list(islice(stream, 512)):
                    for line in batch:
                        kind, *data = json.loads(line)
                        if kind == "ticket":
                            journal.open_trade(data[0], **context)
                            active = True
                            confirmations += 1
                        elif kind == "tick":
                            if active:
                                active = journal.tick(symbol, *data, **context) > 0
                        elif kind in ("gap", "end"):
                            reason = data[0] if kind == "gap" else "end of recording"
                            journal.interrupt(symbol, reason=reason, **context)
                            active = False
                            ended = kind == "end"
                        else:
                            raise ValueError(f"Unknown replay event {kind!r}")
                    journal.commit()
            if worker.wait():
                raise subprocess.CalledProcessError(worker.returncode, command)
            if not ended:
                raise ValueError(f"Replay did not finish for {path}")
        except BaseException:
            worker.kill()
            raise
    return symbol, source, confirmations


def import_recording(path, database):
    """Atomically import one complete recording. A repeated source returns a count of None."""
    from research.trade_journal import Journal, import_replay, replay_imported
    database = Path(database).expanduser()
    # A crashed replay leaves the destination untouched. Only the completed
    # recording needs a write transaction in the live watcher's database.
    with TemporaryDirectory(prefix="market-trace-replay-") as directory:
        staged = Path(directory) / "journal.sqlite3"
        journal = Journal(staged)
        try:
            symbol, source, count = replay_file(journal, path, lambda s: replay_imported(database, s))
        finally:
            journal.close()
        if count is not None:
            import_replay(database, staged, source)
        return symbol, source, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", nargs="+", type=Path, metavar="SESSION.json")
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE,
                        help="SQLite journal path (defaults to the Market Trace watcher database)")
    args = parser.parse_args()
    for path in args.recordings:
        symbol, source, count = import_recording(path, args.database)
        status = "already imported" if count is None else f"{count} confirmations"
        print(f"{path} — {symbol}, {source.split(':')[0]} replay, {status}", flush=True)


if __name__ == "__main__":
    # Support both python3 research/backtest_journal.py and python3 -m research.backtest_journal.
    if __package__ in (None, ""):
        sys.path.insert(0, str(ROOT))
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
