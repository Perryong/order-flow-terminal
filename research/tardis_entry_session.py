"""Convert normalized Binance futures trade/quote archives into a Market Trace session on stdout."""
import argparse
import csv
from datetime import datetime, timezone
import gzip
from heapq import merge
import json
from pathlib import Path
import sys


def events(path, symbol, kind, start, end):
    previous = 0
    with gzip.open(path, "rt", newline="") as stream:
        for row in csv.DictReader(stream):
            receipt = int(row["local_timestamp"])
            if receipt < previous:
                raise ValueError(f"Out-of-order receipt in {path}")
            previous = receipt
            if receipt >= end:
                break
            if receipt < start:
                continue
            if row["symbol"] != symbol or row["exchange"] != "binance-futures":
                raise ValueError(f"Instrument or exchange mismatch in {path}")
            event = dict(t=receipt // 1000, exchangeTime=int(row["timestamp"]) // 1000)
            if kind == "trades":
                event.update(type="trade", price=float(row["price"]), qty=float(row["amount"]),
                             sell={"buy": False, "sell": True}[row["side"]])
            else:
                for side in ("bid", "ask"):
                    price = float(row[side + "_price"] or 0)
                    size = float(row[side + "_amount"] or 0)
                    event[side + "s"] = [[price, size]] if price > 0 and size > 0 else []
                event["type"] = "depth"
            yield receipt, event


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Contains SYMBOL-quotes.csv.gz and SYMBOL-trades.csv.gz")
    parser.add_argument("symbol", choices=["BTCUSDT", "ETHUSDT", "SOLUSDT"])
    parser.add_argument("date", help="UTC date YYYY-MM-DD")
    parser.add_argument("--hours", type=int, choices=range(1, 25), default=4)
    args = parser.parse_args()
    start = int(datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) * 1_000_000
    end = start + args.hours * 3600_000_000
    streams = [events(args.directory / f"{args.symbol}-{kind}.csv.gz", args.symbol, kind, start, end)
               for kind in ("quotes", "trades")]
    # Stable merge on collector receipt, with quotes first on exact microsecond ties.
    print('{"version":1,"symbol":"' + args.symbol + '","events":[', end="")
    count = 0
    for _, event in merge(*streams, key=lambda pair: pair[0]):
        if count:
            sys.stdout.write(",\n")
        sys.stdout.write(json.dumps(event, separators=(",", ":"), allow_nan=False))
        count += 1
    if not count:
        raise ValueError("No events in the requested UTC interval")
    print("]}")


if __name__ == "__main__":
    main()
