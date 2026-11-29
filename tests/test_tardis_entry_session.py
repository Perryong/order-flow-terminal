"""The historical adapter must preserve collector order, aggressor side, and missing liquidity."""
import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class TardisSessionTest(unittest.TestCase):
    def test_same_millisecond_quote_and_sell_follow_receipt_order(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            for kind, data in {
                "quotes": ("ask_amount,ask_price,bid_price,bid_amount", ",,99,2"),
                "trades": ("id,side,price,amount", "1,sell,99,0.5"),
            }.items():
                header, body = data
                # The quote reaches the recorder later despite its earlier exchange timestamp.
                source, receipt = (100, 1900) if kind == "quotes" else (200, 1100)
                with gzip.open(base / f"BTCUSDT-{kind}.csv.gz", "wt") as handle:
                    handle.write(f"exchange,symbol,timestamp,local_timestamp,{header}\n")
                    handle.write(f"binance-futures,BTCUSDT,{source},{receipt},{body}\n")
            script = Path(__file__).resolve().parents[1] / "research" / "tardis_entry_session.py"
            result = subprocess.check_output([sys.executable, script, base, "BTCUSDT", "1970-01-01"])
            trade, quote = json.loads(result)["events"]
            self.assertEqual((trade["t"], trade["sell"], trade["qty"]), (1, True, 0.5))
            self.assertEqual((quote["t"], quote["bids"], quote["asks"]), (1, [[99, 2]], []))
