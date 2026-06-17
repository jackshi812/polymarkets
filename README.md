# Polymarket Earnings Order Book Collector

Python scraper for the Polymarket finance earnings page:

https://polymarket.com/finance/earnings

It discovers the active earnings markets from the page's embedded Next.js data, fetches public CLOB order books for every outcome token, and appends timestamped CSV snapshots.

## Run

One snapshot:

```bash
python3 polymarket_earnings_collector.py
```

Poll every 60 seconds forever:

```bash
python3 polymarket_earnings_collector.py --iterations 0 --interval-seconds 60
```

Poll every 5 minutes for 12 snapshots:

```bash
python3 polymarket_earnings_collector.py --iterations 12 --interval-seconds 300
```

Dry-run discovery without writing CSV:

```bash
python3 polymarket_earnings_collector.py --dry-run
```

Backfill public trades for yesterday in Central time:

```bash
python3 polymarket_earnings_trades_backfill.py
```

Backfill trades for a specific local date:

```bash
python3 polymarket_earnings_trades_backfill.py --date 2026-06-08 --timezone America/Chicago
```

Export 30-minute probability history for the Yes outcome over the last week:

```bash
python3 polymarket_earnings_probability_history.py
```

Export all available probability history for every outcome:

```bash
python3 polymarket_earnings_probability_history.py --interval max --all-outcomes
```

Discover older earnings events through Gamma and export max available Yes-probability history:

```bash
python3 polymarket_earnings_probability_history.py --source gamma --interval max --outcome Yes
```

Limit a Gamma run while testing:

```bash
python3 polymarket_earnings_probability_history.py --source gamma --interval max --outcome Yes --max-events 25
```

Export closed ADBE earnings markets such as Mar. 12, 2026 and Dec. 10, 2025:

```bash
python3 polymarket_earnings_probability_history.py --source gamma --series-slug adbe-earnings --gamma-status closed --interval max --outcome Yes
```

Build the final comparison-ready NVDA beat-earnings probability dataset:

```bash
python3 nvda_beat_earnings_dataset.py
```

Output defaults to:

```text
data/polymarket_earnings/
```

## CSV Outputs

`markets.csv`

One row per event/market/outcome token at each snapshot. Includes common scalar metadata plus `event_json` and `market_json` for the full scraped objects.

`order_books.csv`

One row per outcome token order book at each snapshot. Includes CLOB fields like `market`, `asset_id`, `timestamp`, `hash`, `min_order_size`, `tick_size`, `neg_risk`, `last_trade_price`, derived best bid/ask, spread, midpoint, total bid/ask size, and `raw_book_json`.

`order_book_levels.csv`

One row per bid/ask level at each snapshot. Includes side, response index, level from best, price, size, notional, and the raw level JSON.

`errors.csv`

Only created when a token book fetch fails or a book is missing from the batch response.

`trades_YYYY-MM-DD.csv`

Public trades for the requested local calendar date. Includes side, size, price, notional, token ID, outcome, event/market IDs, trader profile fields returned by Polymarket, transaction hash, UTC/local timestamps, and raw trade JSON.

`probability_history_yes_1w_30m.csv`

Chart-style probability history from Polymarket's CLOB price-history endpoint. Includes one row per timestamp/outcome token with probability as a decimal (`0.70`) and percent (`70`).

`probability_history_gamma_yes_max_30m.csv`

Same chart-style probability history, but event/token discovery comes from Polymarket's Gamma API instead of only the current live earnings page. This can include closed or older earnings markets that no longer appear on `/finance/earnings`.

`nvda_beat_earnings_probability_dataset.csv`

Comparison-ready table for NVDA beat-earnings markets. Uses CLOB `prices-history` when available and public trade-implied Yes probability as a fallback when chart history is empty. `model_probability` and `probability_edge` are intentionally blank for joining your model output later.

## Notes

- No API key or wallet is needed for this read-only extraction.
- Historical order book data is built by repeatedly running snapshots; Polymarket does not provide a full historical order book replay through this script.
- Historical trades can be backfilled with `polymarket_earnings_trades_backfill.py`; this is trade execution history, not resting order book depth.
- Historical probability data can be exported with `polymarket_earnings_probability_history.py`; this is the chart price/probability series, not full bid/ask depth. Use `--source gamma` for broader historical event discovery.
- The scraper fails if the page reports more results than are embedded in the scraped payload. Use `--allow-partial` only if you intentionally want the embedded subset.
