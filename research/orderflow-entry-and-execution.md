# Can order flow improve a Market Trace entry?

Research notes, 28 November 2026. The attached review, *AI trading agents and order flow*, proposes comparing how different policies execute the same orders (§§4–7). It reports no original backtest. Market Trace can supply candidate trades from its existing scanner. The value of its signals and the value of changing their execution are two open questions.

## What is observable at the decision

| Measure | Example | What it can tell the trader |
| --- | --- | --- |
| Signed trade volume | 700 units bought at the offer and 300 sold at the bid give a delta of +400 and a normalized imbalance of +0.4. | Buyers initiated more executed volume in the completed window. A seller may still have absorbed those purchases. Track unclassified volume separately. |
| Queue imbalance | A best bid showing 300 units against 100 at the best ask gives (300 − 100) / (300 + 100) = +0.5. | The displayed bid is larger at this instant. It may disappear before an order arrives. |
| Event order-flow imbalance (OFI) | With best prices unchanged, adding 50 at the bid and removing 20 at the ask contributes +70, even if nothing traded. | Tracks changes in displayed demand and supply. When best prices move, use the price-change terms in the original definition. Periodic snapshots can miss intervening events. |

Cont, Kukanov and Stoikov found that OFI tracked price changes **within the measured interval** across 50 US stocks, with larger price responses at lower depth. A forward test has to start measuring outcomes after the feature window closes and an order could reach the market. [Original study](https://arxiv.org/abs/1011.6402)

Gould and Bonart used queue imbalance to predict the next midpoint move in ten Nasdaq stocks. Improvement over the null model was greater for large-tick names. A correct midpoint forecast can still lose money if the trader buys at the ask and sells at the bid. [Original study](https://arxiv.org/abs/1512.03492)

Cartea, Donnelly and Jaimungal used the first half of 2014 to calibrate a limit-order strategy for eleven Nasdaq equities and tested on the second half. Imbalance helped manage adverse selection. That supports measuring the price move *after a passive fill*, including whether buys tend to fill just before the market falls. The study does not establish performance for a current Market Trace instrument. [Authors’ manuscript and publication record](https://ora.ox.ac.uk/objects/uuid%3A006addde-3a03-4d75-89c1-04b59026e1c0)

## Two trading questions to test

**Would I get a better entry on a trade I already want?** Use an existing profile confirmation, such as a long reclaim of the lower value-area boundary (VAL). Freeze the side, size, release time, deadline and arrival midpoint. Compare buying immediately with waiting briefly and then buying. A flow-aware policy can cross sooner when the simulated cost of waiting exceeds the cost of crossing. Compare against both immediate entry and a control with the same timing choices using spread, total depth, volatility and time remaining. Finish the same quantity by the same deadline and reverse the price-side convention for sells. A passive limit-order variant requires credible queue and partial-fill assumptions.

**Would I take a better set of trades?** At the same confirmations, test whether to skip an entry when displayed queues lean against the signal. For a long, a reclaimed VAL and positive signed volume already qualify under the existing scanner. The incremental question is whether the book adds information after those conditions. Compare every eligible setup with the filtered set using identical exits, size and fill rules. Count skipped winners and losers. Report net P&L per original opportunity, trade count and drawdown so a higher win rate on a few trades cannot hide declining overall returns.

## What Market Trace can test

- Start with one venue and instrument. A Binance USDⓈ-M contract is a practical pilot for sampled queue imbalance because the terminal already records aggregate trades and top-20 depth at a 100 ms update setting. The venue's update cadence bounds what the recording exposes. The Nasdaq results above need independent validation on crypto. [Binance partial-depth stream](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Partial-Book-Depth-Streams)
- Use session JSON with both quotes and trades. The current CSV backtest reads executions only. Check instrument identity, gaps, two-sided quotes, source timing and side coverage. Preserve receipt order and record receipt times prospectively if an archive cannot establish availability. Treat latency sweeps on older files as sensitivity estimates.
- Use snapshots for queue imbalance and observed changes between snapshots. Event OFI needs sequenced quote changes. A passive fill also depends on priority and volume executed ahead. A touch alone cannot establish that a resting order filled.
- For the execution comparison, score the signed cost of buying above or selling below the arrival midpoint, including fees, per unit of requested notional. Charge spread through executable prices once. Limit size to observable liquidity, walk the book for larger marketable orders, and account for any remainder. Report paired cost differences in basis points, completion, and worst-decile cost.
- Choose thresholds on earlier sessions, lock them, then test on later untouched sessions. Report the number of days and orders plus a day-block uncertainty interval. Stress observed or plausible end-to-end delay, including human reaction if the product is an alert. Compare with stale flow as a negative control. Improvement that vanishes at realistic delay gives no reason to add a live signal.

Relevant project files are [the profile scanner](../core/profile-confirmation.js), [the trade-only backtest](../scripts/backtest.js) and [the recording guide](../README.md). These notes describe proposed experiments. No trading results were measured.
