#!/usr/bin/env python3
"""Backfill public Polymarket earnings trades for a calendar date."""

from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import parse
from zoneinfo import ZoneInfo

from polymarket_earnings_collector import (
    PAGE_URL,
    build_token_targets,
    discover_events,
    iso_utc,
    json_cell,
    request_json,
    utc_now,
)


TRADES_URL = "https://data-api.polymarket.com/trades"

TRADE_FIELDS = [
    "collected_at_utc",
    "window_start_utc",
    "window_end_utc",
    "window_timezone",
    "window_date",
    "event_id",
    "event_slug",
    "market_id",
    "market_slug",
    "condition_id",
    "token_id",
    "outcome",
    "outcome_index",
    "side",
    "size",
    "price",
    "notional",
    "timestamp",
    "timestamp_utc",
    "timestamp_local",
    "proxy_wallet",
    "name",
    "pseudonym",
    "transaction_hash",
    "title",
    "icon",
    "profile_image",
    "profile_image_optimized",
    "bio",
    "raw_trade_json",
]


def parse_bool_text(value: bool) -> str:
    return "true" if value else "false"


def parse_date_window(date_text: str | None, tz_name: str) -> tuple[str, datetime, datetime]:
    tz = ZoneInfo(tz_name)
    if date_text:
        local_date = datetime.strptime(date_text, "%Y-%m-%d").date()
    else:
        local_date = (datetime.now(tz).date() - timedelta(days=1))

    local_start = datetime.combine(local_date, datetime.min.time(), tzinfo=tz)
    local_end = local_start + timedelta(days=1)
    return (
        local_date.isoformat(),
        local_start.astimezone(timezone.utc),
        local_end.astimezone(timezone.utc),
    )


def trade_timestamp(trade: dict[str, Any]) -> int | None:
    value = trade.get("timestamp")
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def timestamp_to_iso(value: int | None, tz: ZoneInfo | timezone = timezone.utc) -> str:
    if value is None:
        return ""
    return datetime.fromtimestamp(value, tz=timezone.utc).astimezone(tz).isoformat(timespec="seconds")


def fetch_trade_pages(
    event_ids: list[str],
    *,
    start_ts: int,
    end_ts: int,
    limit: int,
    max_offset: int,
    taker_only: bool,
    timeout: float,
    retries: int,
    sleep_seconds: float,
) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    offset = 0

    while offset <= max_offset:
        params = {
            "eventId": ",".join(event_ids),
            "limit": str(limit),
            "offset": str(offset),
            "takerOnly": parse_bool_text(taker_only),
        }
        url = f"{TRADES_URL}?{parse.urlencode(params)}"
        page = request_json(url, timeout=timeout, retries=retries)
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected trades response: {type(page).__name__}")
        if not page:
            break

        timestamps = [trade_timestamp(trade) for trade in page]
        timestamps = [value for value in timestamps if value is not None]

        for trade in page:
            ts = trade_timestamp(trade)
            if ts is not None and start_ts <= ts < end_ts:
                trades.append(trade)

        # The endpoint returns newest trades first. Once the whole page is older
        # than the window, later offsets will be older too.
        if timestamps and max(timestamps) < start_ts:
            break
        if len(page) < limit:
            break

        offset += limit
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

    return trades


def build_lookup(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for event in events:
        for market in event.get("markets", []):
            lookup[str(market.get("conditionId", ""))] = {
                "event_id": event.get("id", ""),
                "event_slug": event.get("slug", ""),
                "market_id": market.get("id", ""),
                "market_slug": market.get("slug", ""),
            }
    return lookup


def trade_rows(
    trades: list[dict[str, Any]],
    lookup: dict[str, dict[str, Any]],
    *,
    collected_at_utc: str,
    window_start: datetime,
    window_end: datetime,
    window_timezone: str,
    window_date: str,
) -> list[dict[str, Any]]:
    local_tz = ZoneInfo(window_timezone)
    rows: list[dict[str, Any]] = []

    for trade in sorted(trades, key=lambda item: trade_timestamp(item) or 0):
        ts = trade_timestamp(trade)
        condition_id = str(trade.get("conditionId", ""))
        ids = lookup.get(condition_id, {})
        price = trade.get("price")
        size = trade.get("size")
        notional = ""
        try:
            notional = str(float(price) * float(size))
        except (TypeError, ValueError):
            pass

        rows.append(
            {
                "collected_at_utc": collected_at_utc,
                "window_start_utc": iso_utc(window_start),
                "window_end_utc": iso_utc(window_end),
                "window_timezone": window_timezone,
                "window_date": window_date,
                "event_id": ids.get("event_id", ""),
                "event_slug": ids.get("event_slug", trade.get("eventSlug", "")),
                "market_id": ids.get("market_id", ""),
                "market_slug": ids.get("market_slug", trade.get("slug", "")),
                "condition_id": condition_id,
                "token_id": trade.get("asset", ""),
                "outcome": trade.get("outcome", ""),
                "outcome_index": trade.get("outcomeIndex", ""),
                "side": trade.get("side", ""),
                "size": trade.get("size", ""),
                "price": trade.get("price", ""),
                "notional": notional,
                "timestamp": trade.get("timestamp", ""),
                "timestamp_utc": timestamp_to_iso(ts),
                "timestamp_local": timestamp_to_iso(ts, local_tz),
                "proxy_wallet": trade.get("proxyWallet", ""),
                "name": trade.get("name", ""),
                "pseudonym": trade.get("pseudonym", ""),
                "transaction_hash": trade.get("transactionHash", ""),
                "title": trade.get("title", ""),
                "icon": trade.get("icon", ""),
                "profile_image": trade.get("profileImage", ""),
                "profile_image_optimized": trade.get("profileImageOptimized", ""),
                "bio": trade.get("bio", ""),
                "raw_trade_json": json_cell(trade),
            }
        )

    return rows


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=TRADE_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backfill public trades for Polymarket earnings markets.")
    parser.add_argument("--date", help="Local calendar date to backfill, YYYY-MM-DD. Defaults to yesterday.")
    parser.add_argument("--timezone", default="America/Chicago", help="Timezone for --date. Default: America/Chicago.")
    parser.add_argument("--page-url", default=PAGE_URL, help=f"Polymarket page to scrape. Default: {PAGE_URL}")
    parser.add_argument("--filter", default="earnings", help="Finance filter name in the Next.js query cache.")
    parser.add_argument("--output-dir", default="data/polymarket_earnings", help="Directory for CSV output.")
    parser.add_argument("--limit", type=int, default=1000, help="Trades per API page.")
    parser.add_argument("--max-offset", type=int, default=10000, help="Maximum Data API offset to scan.")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    parser.add_argument("--retries", type=int, default=2, help="HTTP retries per request.")
    parser.add_argument("--sleep-seconds", type=float, default=0.1, help="Delay between paginated requests.")
    parser.add_argument(
        "--include-maker-copies",
        action="store_true",
        help="Set takerOnly=false. This may include additional maker-side rows.",
    )
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Allow collection when the scraped page reports more events than are embedded.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    window_date, window_start, window_end = parse_date_window(args.date, args.timezone)
    collected_at_utc = iso_utc(utc_now())

    events = discover_events(
        args.page_url,
        filter_name=args.filter,
        timeout=args.timeout,
        retries=args.retries,
        allow_partial=args.allow_partial,
    )
    # Validate token extraction still works for these events; the trade endpoint
    # itself filters by event ID.
    build_token_targets(events)

    event_ids = [str(event.get("id")) for event in events if event.get("id")]
    if not event_ids:
        raise RuntimeError("No event IDs discovered from earnings page")

    trades = fetch_trade_pages(
        event_ids,
        start_ts=int(window_start.timestamp()),
        end_ts=int(window_end.timestamp()),
        limit=args.limit,
        max_offset=args.max_offset,
        taker_only=not args.include_maker_copies,
        timeout=args.timeout,
        retries=args.retries,
        sleep_seconds=args.sleep_seconds,
    )

    rows = trade_rows(
        trades,
        build_lookup(events),
        collected_at_utc=collected_at_utc,
        window_start=window_start,
        window_end=window_end,
        window_timezone=args.timezone,
        window_date=window_date,
    )

    output_path = Path(args.output_dir) / f"trades_{window_date}.csv"
    write_csv(output_path, rows)
    print(
        f"date={window_date} timezone={args.timezone} "
        f"events={len(events)} trades={len(rows)} output={output_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
