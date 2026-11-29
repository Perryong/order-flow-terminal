import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from research.backtest_journal import ROOT, replay_file


T = 1_801_000


def trade(t, price, qty=1, **more):
    return dict(type="trade", t=t, price=price, qty=qty, sell=False, **more)


def recording(*tail, quote_time=T):
    book = dict(type="depth", t=quote_time, bids=[[99, 50]], asks=[[101, 50]])
    return dict(version=1, symbol="BTCUSDT", rowSize=1, synthetic=True, events=[
        trade(0, 100), trade(2000, 100, 100), trade(2001, 99), trade(2002, 101), book,
        *(trade(T + i * 10 + 10, 100 + i, 500) for i in range(4)), *tail,
    ])


class Observer:
    def __init__(self):
        self.tickets = []
        self.trades = []
        self.interruptions = []

    def open_trade(self, ticket, **context):
        self.tickets.append((ticket, context))
        return 1

    def tick(self, symbol, t, price, qty, sell, **context):
        self.trades.append((symbol, t, price, qty, sell, context))
        return int(price != 102)  # Simulate a completed bracket.

    def interrupt(self, symbol, reason, **context):
        self.interruptions.append((symbol, reason, context))

    def commit(self):
        pass


class JournalReplayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "session.json"

    def run_recording(self, session):
        self.file.write_text(json.dumps(session))
        result = Observer()
        replay_file(result, self.file)
        return result

    def test_scanner_quote_and_only_observable_subsequent_trades(self):
        result = self.run_recording(recording(
            trade(T + 40, 199), trade(T + 41, 200, exchangeTime=T + 20),
            trade(T + 50, 101.1), trade(T + 60, 102), trade(T + 70, 999)))
        (ticket, context), = result.tickets
        self.assertEqual((ticket["side"], ticket["entry"], ticket["stop"], ticket["target"]),
                         ("BUY", 101, 100.8, 101.4))
        self.assertEqual((ticket["confirmedAt"], ticket["quoteTime"], ticket["trigger"]), (T+40, T, "sweep"))
        self.assertEqual([(r[1], r[2]) for r in result.trades], [(T+50, 101.1), (T+60, 102)])
        self.assertTrue(all(r[-1] == context for r in result.trades))
        self.assertEqual(context["mode"], "replay")
        self.assertTrue(context["source"].startswith("synthetic:sha256:"))

    def test_fresh_short_confirmations_use_the_bid_across_all_contracts(self):
        for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
            with self.subTest(symbol=symbol):
                session = recording()
                session["symbol"] = symbol
                for event in session["events"]:
                    if event["type"] == "trade":
                        event["price"] = 200 - event["price"]
                        event["sell"] = True
                (ticket, _), = self.run_recording(session).tickets
                self.assertEqual((ticket["side"], ticket["entry"], ticket["quoteTime"]), ("SELL", 99, T))
                self.assertLess(ticket["target"], ticket["entry"])
                self.assertGreater(ticket["stop"], ticket["entry"])

    def test_trade_only_recording_has_zero_confirmations(self):
        session = recording()
        session["events"] = [ev for ev in session["events"] if ev["type"] == "trade"]
        self.assertEqual(self.run_recording(session).tickets, [])

    def test_gap_end_of_file_and_source_identity(self):
        result = self.run_recording(recording(trade(T+50, 101), dict(type="gap", t=T+55), trade(T+60, 102)))
        self.assertEqual([r[2] for r in result.trades], [101])
        self.assertIn("gap", result.interruptions[0][1])
        source = result.tickets[0][1]["source"]
        other = self.file.with_name("duplicate.json")
        shutil.copyfile(self.file, other)
        copied = Observer()
        replay_file(copied, other)
        self.assertEqual(copied.tickets[0][1]["source"], source)
        result = self.run_recording({**recording(trade(T+50, 101)), "synthetic": False})
        self.assertIn("end", result.interruptions[-1][1])
        self.assertTrue(result.tickets[0][1]["source"].startswith("historical:sha256:"))
        self.assertNotEqual(result.tickets[0][1]["source"], source)

    def test_no_ticket_after_stale_quote_or_known_sequence_gap(self):
        self.assertEqual(self.run_recording(recording(quote_time=T-2000)).tickets, [])
        session = recording()
        for i, event in enumerate(e for e in session["events"] if e["type"] == "trade"):
            event["tradeId"] = i+1 if i < 7 else i+2
        self.assertEqual(self.run_recording(session).tickets, [])

    def test_rejects_mixed_instrument_before_journaling(self):
        session = recording(trade(T+55, 100, symbol="SOLUSDT"))
        with self.assertRaises((subprocess.CalledProcessError, ValueError)):
            self.run_recording(session)


    def test_cli_imports_multiple_recordings_atomically_and_renames_do_not_duplicate_ticks(self):
        from research.trade_journal import chart_data, list_trades
        db = self.file.with_name("journal.sqlite3")
        self.file.write_text(json.dumps(recording(trade(T+50, 101), trade(T+60, 102))))
        copy = self.file.with_name("copy.json")
        shutil.copyfile(self.file, copy)
        historical = self.file.with_name("historical.json")
        historical.write_text(json.dumps({**recording(trade(T+50, 101)), "synthetic": False}))
        command = [sys.executable, str(ROOT / "research/backtest_journal.py"), "--database", str(db)]
        result = subprocess.run(command + [str(self.file), str(historical), str(copy)],
                                text=True, capture_output=True, cwd=self.tmp.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already imported", result.stdout)
        rows = list_trades(db, "replay")
        self.assertEqual(len(rows), 2)
        complete = next(r for r in rows if r["source"].startswith("synthetic"))
        incomplete = next(r for r in rows if r["source"].startswith("historical"))
        self.assertEqual((complete["status"], complete["exitTime"], complete["exitPrice"]), ("target", T+60, 102))
        self.assertEqual((incomplete["status"], incomplete["reason"]), ("incomplete", "end of recording"))
        _, ticks = chart_data(db, complete["id"])
        self.assertEqual([(tick["t"], tick["price"]) for tick in ticks], [(T+50, 101), (T+60, 102)])
        self.assertEqual(list_trades(db, "live"), [])
