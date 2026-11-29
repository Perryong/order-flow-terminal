# Timing a confirmed crypto futures entry

## Experiment

We replayed Binance USDⓈ-M BTCUSDT, ETHUSDT and SOLUSDT trades and best quotes from 00:00 to 04:00 UTC on 1 November 2025. After reviewing that pilot, we ran the same four hours on 1 December 2025 with every parameter fixed. Each file starts a fresh 30-minute warm-up. Both dates use the terminal's one-minute bars, automatic price rows, 100,000 USDT large-trade threshold and existing profile-confirmation scanner. A trade enters the comparison at the event that actually confirms the setup.

For each confirmation, freeze the arrival midpoint and a base quantity worth 1,000 USDT at that midpoint. The three counterfactual orders share the same side and quantity.

| Policy | When it sends the order |
| --- | --- |
| Immediate | At confirmation. |
| Flow-aware | At the first observed top-of-book imbalance of at least 0.30 favoring the trade, including at confirmation. Otherwise send at two seconds. |
| Fixed wait | At two seconds for every confirmation. This measures the benefit of varying the wait with the book. |

The imbalance is (bid size − ask size) / (bid size + ask size). Reverse its sign for a sell. For a buy, a bid roughly 1.86 times as large as the ask reaches the threshold. The rationale is to cross sooner when waiting risks a rising ask, and to allow a lower entry otherwise. The threshold is a research assumption.

The base run applies 250 ms from each send to its modeled arrival. At arrival, buys consume asks and sells consume bids from the latest valid recorded book. The timer precedes subsequent records stamped at the same millisecond. The fill model walks displayed levels and charges five basis points on the executed entry value. Both policies have a latest arrival of 2.25 seconds. Entry cost equals the side-adjusted difference from the confirmation midpoint plus the entry fee, divided by confirmation notional. Positive savings mean lower cost with flow. The fixed-wait comparison uses opportunities where all three policies can fill.

## Results

| UTC date | Contract | Confirmed | Fully priced pairs | Immediate cost (bp) | Flow cost (bp) | Flow savings (bp) | Flow savings vs fixed wait (bp) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 Nov | BTCUSDT | 7 | 7 | 7.552 | 7.438 | +0.114 | -0.102 |
| 1 Nov | ETHUSDT | 19 | 18 | 7.010 | 7.010 | +0.000 | -0.189 |
| 1 Nov | SOLUSDT | 6 | 4 | 7.546 | 7.546 | +0.000 | +0.536 |
| 1 Dec | BTCUSDT | 27 | 19 | 6.462 | 6.459 | +0.002 | -0.036 |
| 1 Dec | ETHUSDT | 45 | 41 | 6.438 | 6.390 | +0.048 | +0.028 |
| 1 Dec | SOLUSDT | 10 | 10 | 8.172 | 8.096 | +0.076 | +0.386 |

Across both dates, flow saved an average of **0.036 bp** on 99 fully priced pairs, approximately **0.0036 USDT per 1,000 USDT entry**. Ten entries improved, 84 tied, and five worsened. Thirty-six of the 114 confirmations actually waited before sending. Immediate entry fully filled 101, flow-aware entry 100, and fixed wait 111 in the displayed liquidity. Fifteen confirmations lacked sufficient visible size on at least one of the immediate and flow entries. Dropping those residuals from the paired cost average makes completion a necessary second outcome.

Against an unconditional two-second wait, flow saved 0.024 bp over the 96 common fills. Fixed wait had lower average entry cost for BTC and ETH across the two dates. The favorable pooled result depended on SOL. These data do not establish that reacting to this queue threshold improves on a simple timer.

For example, on a November BTC short the immediate order sold at 109,798.6 and the flow-aware order waited the full two seconds and sold at 109,807.4. After the fee, entry cost fell from 4.149 to 3.348 bp. Fixed wait obtained the same fill. The better sale illustrates the benefit of waiting on that order, while the fixed-wait outcome shows why it cannot establish the incremental value of the queue rule.

The [250 ms order ledger](entry-timing-orders.csv) contains all 114 confirmations, including unpriced orders. Each policy has a dispatch time, arrival time, fill status, price and cost where observable. Times are UTC Unix milliseconds.

### Sensitivity to order delay

| Delay after send | Fully priced pairs | Mean flow savings (bp) | Mean flow savings on the same 87 pairs (bp) |
| --- | ---: | ---: | ---: |
| 100 ms | 103 | +0.050 | +0.083 |
| 250 ms | 99 | +0.036 | +0.061 |
| 1,000 ms | 107 | −0.072 | −0.088 |

The one-second delay reversed the result even among the 87 orders that fully filled at every delay. The observed savings are too small and too sensitive to timing to justify changing the live entry rule from this sample.

## What the recording can establish

- The source archive reconstructs the best bid/ask from depth updates. The comparison uses collector receipt order, with quotes first on exact microsecond ties, then ms-resolution timers. Market Trace session exports can supply multiple levels. Their replay cursor is an arrival-ordered exchange-time proxy, so a configured delay on those exports is a scenario. [Tardis field definitions](https://docs.tardis.dev/downloadable-csv-files/data-types.md)
- Archive trades and changes at the best quote can reach the scanner in a different sequence from the terminal’s aggregate trades and 100 ms top-20 stream. The historical counts refer to this feed. Running the same command on a saved terminal session tests its observed sequence.
- The archive supplies one price level per side. We flag insufficient displayed quantity, retain the visible and residual amounts, and count the order outside the complete-pair average. Residual cost is unknown. The JSON ledger records the coverage for each policy. Recorded gaps, stale or invalid quotes, and a recording ending before arrival can also prevent scoring. The CSV source does not identify every possible feed outage.
- Historical displayed liquidity approximates what a small marketable order could obtain. An update in transit, lot rounding, competition or impact can change the realized fill. The fee and latency are assumptions. This experiment measures entry cost only. Profitability also depends on exit prices and costs.
- Both windows are from the same venue. These two dates cannot establish a stable advantage across market regimes or a reliable day-level confidence interval.

## Reproduce

From the repository root, choose an empty local data folder. The following downloads the public source archives, converts the first four UTC hours per session, then runs the paired comparison. The six session exports can also be inspected individually. Use a 64-bit Node runtime with memory for the largest recording.

```sh
data_dir=$(mktemp -d)
for month in 11 12; do
  mkdir -p "$data_dir/$month"
  for symbol in BTCUSDT ETHUSDT SOLUSDT; do
    for kind in quotes trades; do
      curl --fail --location --retry 2 \
        "https://datasets.tardis.dev/v1/binance-futures/$kind/2025/$month/01/$symbol.csv.gz" \
        --output "$data_dir/$month/$symbol-$kind.csv.gz" || exit 1
    done
    python3 research/tardis_entry_session.py "$data_dir/$month" "$symbol" "2025-$month-01" \
      > "$data_dir/$month/$symbol.json" || exit 1
  done
done
node scripts/replay_entries.js --json "$data_dir"/11/*.json "$data_dir"/12/*.json > "$data_dir/results.json"
```

The same replay accepts exported Market Trace session JSON. Use `--delay-ms 100` or `--delay-ms 1000` to change the assumed delay. Trade-only CSV files lack the bid and ask sizes needed to run this test. [Public archive API](https://docs.tardis.dev/downloadable-csv-files/api.md)
