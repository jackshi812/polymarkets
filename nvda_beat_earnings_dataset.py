#!/usr/bin/env python3
"""Build a comparison-ready NVDA beat-earnings implied probability dataset."""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import parse
from zoneinfo import ZoneInfo

from polymarket_earnings_collector import (
    CLOB_BASE_URL,
    json_cell,
    parse_jsonish,
    request_json,
)


GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
DATA_TRADES_URL = "https://data-api.polymarket.com/trades"


FINAL_FIELDS = [
    "ticker",
    "event_slug",
    "event_end_date",
    "timestamp_utc",
    "time_to_earnings_hours",
    "polymarket_probability",
    "model_probability",
    "probability_edge",
    "market_volume",
    "market_liquidity",
    "spread",
    "data_source",
    "event_id",
    "event_title",
    "market_id",
    "market_slug",
    "condition_id",
    "yes_token_id",
    "no_token_id",
    "timestamp_local",
    "price_history_timestamp",
    "trade_outcome",
    "trade_side",
    "trade_price",
    "trade_size",
    "trade_notional",
    "transaction_hash",
    "raw_json",
]


MARKET_FIELDS = [
    "ticker",
    "event_id",
    "event_slug",
    "event_title",
    "event_start_date",
    "event_end_date",
    "event_active",
    "event_closed",
    "event_archived",
    "market_id",
    "market_slug",
    "market_question",
    "condition_id",
    "outcomes",
    "outcome_prices",
    "yes_token_id",
    "no_token_id",
    "last_trade_price",
    "volume",
    "volume_num",
    "liquidity",
    "liquidity_num",
    "spread",
    "raw_event_json",
    "raw_market_json",
]


def parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).astimezone(timezone.utc)
    except ValueError:
        return None


def timestamp_to_utc(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def dt_text(value: datetime | None, tz: ZoneInfo | timezone = timezone.utc) -> str:
    if value is None:
        return ""
    return value.astimezone(tz).isoformat(timespec="seconds")


def time_to_event_hours(timestamp: datetime | None, event_end: datetime | None) -> str:
    if timestamp is None or event_end is None:
        return ""
    hours = (event_end - timestamp).total_seconds() / 3600
    return f"{hours:.6f}".rstrip("0").rstrip(".")


def float_text(value: Any) -> str:
    if value in (None, ""):
        return ""
    try:
        text = f"{float(value):.10f}".rstrip("0").rstrip(".")
        return text if text else "0"
    except (TypeError, ValueError):
        return str(value)


def is_nvda_beat_earnings(event: dict[str, Any]) -> bool:
    title = str(event.get("title", ""))
    slug = str(event.get("slug", ""))
    title_ok = re.search(r"\bNVIDIA\b|\bNVDA\b", title, flags=re.IGNORECASE)
    question_ok = "beat quarterly earnings" in title.lower()
    slug_ok = "nvda" in slug.lower() and "quarterly-earnings" in slug.lower()
    return bool((title_ok and question_ok) or slug_ok)


def discover_nvda_events(*, timeout: float, retries: int, sleep_seconds: float) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    offset = 0
    limit = 100

    while True:
        params = {
            "tag_slug": "nvda",
            "limit": str(limit),
            "offset": str(offset),
            "order": "endDate",
            "ascending": "false",
        }
        url = f"{GAMMA_EVENTS_URL}?{parse.urlencode(params)}"
        page = request_json(url, timeout=timeout, retries=retries)
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected Gamma response: {type(page).__name__}")

        for event in page:
            event_id = str(event.get("id", ""))
            if event_id in seen or not is_nvda_beat_earnings(event):
                continue
            seen.add(event_id)
            events.append(event)

        if len(page) < limit:
            break
        offset += limit
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

    return sorted(events, key=lambda event: str(event.get("endDate", "")), reverse=True)


def primary_market(event: dict[str, Any]) -> dict[str, Any]:
    markets = event.get("markets") or []
    if not markets:
        return {}
    return markets[0]


def outcome_tokens(market: dict[str, Any]) -> tuple[str, str]:
    outcomes = [str(item) for item in parse_jsonish(market.get("outcomes"))]
    token_ids = [str(item) for item in parse_jsonish(market.get("clobTokenIds"))]
    yes_token = ""
    no_token = ""
    for index, outcome in enumerate(outcomes):
        if index >= len(token_ids):
            continue
        if outcome.lower() == "yes":
            yes_token = token_ids[index]
        elif outcome.lower() == "no":
            no_token = token_ids[index]
    return yes_token, no_token


def market_volume(market: dict[str, Any]) -> Any:
    return market.get("volumeNum", market.get("volume", ""))


def market_liquidity(market: dict[str, Any]) -> Any:
    return market.get("liquidityNum", market.get("liquidity", ""))


def market_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in events:
        market = primary_market(event)
        yes_token, no_token = outcome_tokens(market)
        rows.append(
            {
                "ticker": "NVDA",
                "event_id": event.get("id", ""),
                "event_slug": event.get("slug", ""),
                "event_title": event.get("title", ""),
                "event_start_date": event.get("startDate", ""),
                "event_end_date": event.get("endDate", ""),
                "event_active": event.get("active", ""),
                "event_closed": event.get("closed", ""),
                "event_archived": event.get("archived", ""),
                "market_id": market.get("id", ""),
                "market_slug": market.get("slug", ""),
                "market_question": market.get("question", ""),
                "condition_id": market.get("conditionId", ""),
                "outcomes": market.get("outcomes", ""),
                "outcome_prices": market.get("outcomePrices", ""),
                "yes_token_id": yes_token,
                "no_token_id": no_token,
                "last_trade_price": market.get("lastTradePrice", ""),
                "volume": market.get("volume", ""),
                "volume_num": market.get("volumeNum", ""),
                "liquidity": market.get("liquidity", ""),
                "liquidity_num": market.get("liquidityNum", ""),
                "spread": market.get("spread", ""),
                "raw_event_json": json_cell(event),
                "raw_market_json": json_cell(market),
            }
        )
    return rows


def fetch_price_history(
    token_id: str,
    *,
    interval: str,
    fidelity: int,
    timeout: float,
    retries: int,
) -> list[dict[str, Any]]:
    params = {"market": token_id, "interval": interval, "fidelity": str(fidelity)}
    url = f"{CLOB_BASE_URL}/prices-history?{parse.urlencode(params)}"
    response = request_json(url, timeout=timeout, retries=retries)
    history = response.get("history", []) if isinstance(response, dict) else []
    if not isinstance(history, list):
        raise RuntimeError(f"Unexpected prices-history response for token {token_id}")
    return history


def fetch_trades(
    event_id: str,
    *,
    timeout: float,
    retries: int,
    sleep_seconds: float,
    max_offset: int,
) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    offset = 0
    limit = 1000

    while offset <= max_offset:
        params = {
            "eventId": event_id,
            "limit": str(limit),
            "offset": str(offset),
            "takerOnly": "true",
        }
        url = f"{DATA_TRADES_URL}?{parse.urlencode(params)}"
        page = request_json(url, timeout=timeout, retries=retries)
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected trades response: {type(page).__name__}")
        if not page:
            break
        trades.extend(page)
        if len(page) < limit:
            break
        offset += limit
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

    return sorted(trades, key=lambda trade: int(trade.get("timestamp") or 0))


def base_row(
    event: dict[str, Any],
    market: dict[str, Any],
    *,
    timestamp: datetime | None,
    local_tz: ZoneInfo,
    data_source: str,
) -> dict[str, Any]:
    yes_token, no_token = outcome_tokens(market)
    event_end = parse_iso(event.get("endDate"))
    return {
        "ticker": "NVDA",
        "event_slug": event.get("slug", ""),
        "event_end_date": event.get("endDate", ""),
        "timestamp_utc": dt_text(timestamp),
        "time_to_earnings_hours": time_to_event_hours(timestamp, event_end),
        "polymarket_probability": "",
        "model_probability": "",
        "probability_edge": "",
        "market_volume": market_volume(market),
        "market_liquidity": market_liquidity(market),
        "spread": market.get("spread", ""),
        "data_source": data_source,
        "event_id": event.get("id", ""),
        "event_title": event.get("title", ""),
        "market_id": market.get("id", ""),
        "market_slug": market.get("slug", ""),
        "condition_id": market.get("conditionId", ""),
        "yes_token_id": yes_token,
        "no_token_id": no_token,
        "timestamp_local": dt_text(timestamp, local_tz),
        "price_history_timestamp": "",
        "trade_outcome": "",
        "trade_side": "",
        "trade_price": "",
        "trade_size": "",
        "trade_notional": "",
        "transaction_hash": "",
        "raw_json": "",
    }


def price_history_rows(
    event: dict[str, Any],
    market: dict[str, Any],
    points: list[dict[str, Any]],
    *,
    local_tz: ZoneInfo,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for point in points:
        timestamp = timestamp_to_utc(point.get("t"))
        row = base_row(event, market, timestamp=timestamp, local_tz=local_tz, data_source="price_history")
        row.update(
            {
                "polymarket_probability": float_text(point.get("p")),
                "price_history_timestamp": point.get("t", ""),
                "raw_json": json_cell(point),
            }
        )
        rows.append(row)
    return rows


def trade_probability(trade: dict[str, Any]) -> str:
    try:
        price = float(trade.get("price"))
    except (TypeError, ValueError):
        return ""
    outcome = str(trade.get("outcome", "")).lower()
    if outcome == "yes":
        return float_text(price)
    if outcome == "no":
        return float_text(1 - price)
    return ""


def trade_rows(
    event: dict[str, Any],
    market: dict[str, Any],
    trades: list[dict[str, Any]],
    *,
    local_tz: ZoneInfo,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for trade in trades:
        timestamp = timestamp_to_utc(trade.get("timestamp"))
        row = base_row(event, market, timestamp=timestamp, local_tz=local_tz, data_source="trade_fallback")
        price = trade.get("price", "")
        size = trade.get("size", "")
        try:
            notional = float(price) * float(size)
        except (TypeError, ValueError):
            notional = ""
        row.update(
            {
                "polymarket_probability": trade_probability(trade),
                "trade_outcome": trade.get("outcome", ""),
                "trade_side": trade.get("side", ""),
                "trade_price": price,
                "trade_size": size,
                "trade_notional": float_text(notional),
                "transaction_hash": trade.get("transactionHash", ""),
                "raw_json": json_cell(trade),
            }
        )
        rows.append(row)
    return rows


def write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract NVDA beat-earnings Polymarket probability data.")
    parser.add_argument("--output-dir", default="data/polymarket_earnings", help="Output directory.")
    parser.add_argument("--interval", default="max", help="CLOB prices-history interval. Default: max.")
    parser.add_argument("--fidelity", type=int, default=30, help="Price-history fidelity in minutes. Default: 30.")
    parser.add_argument("--timezone", default="America/Chicago", help="Timezone for timestamp_local.")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    parser.add_argument("--retries", type=int, default=2, help="HTTP retries.")
    parser.add_argument("--sleep-seconds", type=float, default=0.05, help="Delay between paginated/API requests.")
    parser.add_argument("--max-trade-offset", type=int, default=20000, help="Maximum trade API offset per event.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    local_tz = ZoneInfo(args.timezone)
    output_dir = Path(args.output_dir)

    events = discover_nvda_events(timeout=args.timeout, retries=args.retries, sleep_seconds=args.sleep_seconds)
    if not events:
        raise RuntimeError("No NVDA beat-earnings events found")

    final_rows: list[dict[str, Any]] = []
    source_summary: list[str] = []

    for event in events:
        market = primary_market(event)
        yes_token, _ = outcome_tokens(market)
        if not yes_token:
            source_summary.append(f"{event.get('slug')}: no Yes token")
            continue

        history = fetch_price_history(
            yes_token,
            interval=args.interval,
            fidelity=args.fidelity,
            timeout=args.timeout,
            retries=args.retries,
        )
        if history:
            rows = price_history_rows(event, market, history, local_tz=local_tz)
            final_rows.extend(rows)
            source_summary.append(f"{event.get('slug')}: price_history rows={len(rows)}")
        else:
            trades = fetch_trades(
                str(event.get("id")),
                timeout=args.timeout,
                retries=args.retries,
                sleep_seconds=args.sleep_seconds,
                max_offset=args.max_trade_offset,
            )
            rows = trade_rows(event, market, trades, local_tz=local_tz)
            final_rows.extend(rows)
            source_summary.append(f"{event.get('slug')}: trade_fallback rows={len(rows)}")

        if args.sleep_seconds > 0:
            time.sleep(args.sleep_seconds)

    final_rows.sort(key=lambda row: (row["event_end_date"], row["timestamp_utc"], row["data_source"]))

    dataset_path = output_dir / "nvda_beat_earnings_probability_dataset.csv"
    markets_path = output_dir / "nvda_beat_earnings_markets.csv"
    write_csv(dataset_path, FINAL_FIELDS, final_rows)
    write_csv(markets_path, MARKET_FIELDS, market_rows(events))

    print(f"events={len(events)} rows={len(final_rows)} dataset={dataset_path} markets={markets_path}")
    for item in source_summary:
        print(item)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
