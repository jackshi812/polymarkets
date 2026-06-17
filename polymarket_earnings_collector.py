#!/usr/bin/env python3
"""Collect Polymarket finance/earnings order book snapshots into CSV files.

The scraper discovers markets from the rendered Next.js payload on
https://polymarket.com/finance/earnings, then fetches public CLOB books for
each outcome token.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib import error, parse, request


PAGE_URL = "https://polymarket.com/finance/earnings"
CLOB_BASE_URL = "https://clob.polymarket.com"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0 Safari/537.36"
)


MARKET_FIELDS = [
    "snapshot_id",
    "snapshot_utc",
    "source_url",
    "event_id",
    "event_slug",
    "event_ticker",
    "event_title",
    "event_start_date",
    "event_end_date",
    "event_active",
    "event_closed",
    "event_archived",
    "event_restricted",
    "event_volume",
    "event_volume_24hr",
    "event_liquidity",
    "event_open_interest",
    "market_id",
    "market_slug",
    "market_question",
    "condition_id",
    "question_id",
    "market_start_date",
    "market_end_date",
    "market_active",
    "market_closed",
    "market_archived",
    "market_restricted",
    "enable_order_book",
    "accepting_orders",
    "outcome_index",
    "outcome",
    "token_id",
    "outcome_price",
    "market_best_bid",
    "market_best_ask",
    "market_spread",
    "market_last_trade_price",
    "market_volume",
    "market_volume_24hr",
    "market_liquidity",
    "order_price_min_tick_size",
    "order_min_size",
    "event_json",
    "market_json",
]

BOOK_FIELDS = [
    "snapshot_id",
    "snapshot_utc",
    "source_url",
    "event_id",
    "event_slug",
    "event_title",
    "market_id",
    "market_slug",
    "market_question",
    "condition_id",
    "question_id",
    "outcome_index",
    "outcome",
    "token_id",
    "book_market",
    "asset_id",
    "book_timestamp",
    "book_timestamp_utc",
    "book_hash",
    "min_order_size",
    "tick_size",
    "neg_risk",
    "last_trade_price",
    "bid_count",
    "ask_count",
    "best_bid_price",
    "best_bid_size",
    "best_ask_price",
    "best_ask_size",
    "spread",
    "midpoint",
    "total_bid_size",
    "total_ask_size",
    "raw_book_json",
]

LEVEL_FIELDS = [
    "snapshot_id",
    "snapshot_utc",
    "source_url",
    "event_id",
    "event_slug",
    "event_title",
    "market_id",
    "market_slug",
    "market_question",
    "condition_id",
    "question_id",
    "outcome_index",
    "outcome",
    "token_id",
    "book_hash",
    "book_timestamp",
    "side",
    "response_index",
    "level_from_best",
    "price",
    "size",
    "notional",
    "raw_level_json",
]

ERROR_FIELDS = [
    "snapshot_id",
    "snapshot_utc",
    "source_url",
    "scope",
    "endpoint",
    "event_id",
    "market_id",
    "token_id",
    "error",
]


@dataclass(frozen=True)
class TokenTarget:
    event: dict[str, Any]
    market: dict[str, Any]
    outcome_index: int
    outcome: str
    outcome_price: str
    token_id: str


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def json_cell(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def parse_jsonish(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped[0] in "[{":
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return parsed
            return [parsed]
        return [value]
    return [value]


def decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def decimal_text(value: Decimal | None) -> str:
    if value is None:
        return ""
    formatted = format(value, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted or "0"


def request_bytes(
    url: str,
    *,
    method: str = "GET",
    payload: Any | None = None,
    timeout: float = 20,
    retries: int = 2,
) -> bytes:
    body = None
    headers = {
        "accept": "application/json,text/html;q=0.9,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
        "user-agent": USER_AGENT,
    }
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["content-type"] = "application/json"

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        req = request.Request(url, data=body, headers=headers, method=method)
        try:
            with request.urlopen(req, timeout=timeout) as response:
                return response.read()
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            last_error = RuntimeError(f"HTTP {exc.code} for {url}: {detail[:500]}")
        except error.URLError as exc:
            last_error = RuntimeError(f"URL error for {url}: {exc.reason}")
        except TimeoutError as exc:
            last_error = RuntimeError(f"Timeout for {url}: {exc}")

        if attempt < retries:
            time.sleep(0.5 * (2**attempt))

    assert last_error is not None
    raise last_error


def request_text(url: str, *, timeout: float, retries: int) -> str:
    return request_bytes(url, timeout=timeout, retries=retries).decode("utf-8", errors="replace")


def request_json(
    url: str,
    *,
    method: str = "GET",
    payload: Any | None = None,
    timeout: float,
    retries: int,
) -> Any:
    raw = request_bytes(url, method=method, payload=payload, timeout=timeout, retries=retries)
    return json.loads(raw.decode("utf-8"))


def extract_next_data(page_html: str) -> dict[str, Any]:
    match = re.search(
        r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        page_html,
        flags=re.DOTALL,
    )
    if not match:
        raise ValueError("Could not find __NEXT_DATA__ script in page HTML")
    return json.loads(html.unescape(match.group(1)))


def finance_market_pages(next_data: dict[str, Any], filter_name: str) -> list[dict[str, Any]]:
    queries = (
        next_data.get("props", {})
        .get("pageProps", {})
        .get("dehydratedState", {})
        .get("queries", [])
    )

    for query in queries:
        key = query.get("queryKey", [])
        if len(key) >= 2 and key[0] == "finance-markets" and key[1] == filter_name:
            data = query.get("state", {}).get("data", {})
            return data.get("pages", [])

    raise ValueError(f"Could not find finance-markets query for filter {filter_name!r}")


def discover_events(
    page_url: str,
    *,
    filter_name: str,
    timeout: float,
    retries: int,
    allow_partial: bool,
) -> list[dict[str, Any]]:
    page_html = request_text(page_url, timeout=timeout, retries=retries)
    next_data = extract_next_data(page_html)
    pages = finance_market_pages(next_data, filter_name)

    events: list[dict[str, Any]] = []
    total_results = None
    has_more = False
    for page in pages:
        if total_results is None:
            total_results = page.get("totalResults")
        has_more = bool(page.get("hasMore")) or has_more
        events.extend(page.get("events", []))

    if has_more and not allow_partial:
        raise RuntimeError(
            "Scraped page reports additional market pages, but only the embedded "
            "first page is available. Re-run with --allow-partial to collect the "
            "visible embedded page only."
        )

    if total_results is not None and len(events) < int(total_results) and not allow_partial:
        raise RuntimeError(
            f"Scraped {len(events)} events but page reports {total_results}. "
            "Re-run with --allow-partial to collect the embedded subset."
        )

    return events


def build_token_targets(events: list[dict[str, Any]]) -> list[TokenTarget]:
    targets: list[TokenTarget] = []

    for event in events:
        for market in event.get("markets", []):
            if not market.get("enableOrderBook", event.get("enableOrderBook", False)):
                continue

            outcomes = parse_jsonish(market.get("outcomes"))
            outcome_prices = parse_jsonish(market.get("outcomePrices"))
            token_ids = parse_jsonish(market.get("clobTokenIds"))

            for index, token_id in enumerate(token_ids):
                outcome = str(outcomes[index]) if index < len(outcomes) else ""
                outcome_price = str(outcome_prices[index]) if index < len(outcome_prices) else ""
                targets.append(
                    TokenTarget(
                        event=event,
                        market=market,
                        outcome_index=index,
                        outcome=outcome,
                        outcome_price=outcome_price,
                        token_id=str(token_id),
                    )
                )

    return targets


def target_key_fields(target: TokenTarget) -> dict[str, Any]:
    event = target.event
    market = target.market
    return {
        "event_id": event.get("id", ""),
        "event_slug": event.get("slug", ""),
        "event_title": event.get("title", ""),
        "market_id": market.get("id", ""),
        "market_slug": market.get("slug", ""),
        "market_question": market.get("question", ""),
        "condition_id": market.get("conditionId", ""),
        "question_id": market.get("questionID", ""),
        "outcome_index": target.outcome_index,
        "outcome": target.outcome,
        "token_id": target.token_id,
    }


def market_rows(
    targets: list[TokenTarget],
    *,
    snapshot_id: str,
    snapshot_utc: str,
    source_url: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    for target in targets:
        event = target.event
        market = target.market
        rows.append(
            {
                "snapshot_id": snapshot_id,
                "snapshot_utc": snapshot_utc,
                "source_url": source_url,
                "event_id": event.get("id", ""),
                "event_slug": event.get("slug", ""),
                "event_ticker": event.get("ticker", ""),
                "event_title": event.get("title", ""),
                "event_start_date": event.get("startDate", ""),
                "event_end_date": event.get("endDate", ""),
                "event_active": event.get("active", ""),
                "event_closed": event.get("closed", ""),
                "event_archived": event.get("archived", ""),
                "event_restricted": event.get("restricted", ""),
                "event_volume": event.get("volume", ""),
                "event_volume_24hr": event.get("volume24hr", ""),
                "event_liquidity": event.get("liquidity", ""),
                "event_open_interest": event.get("openInterest", ""),
                "market_id": market.get("id", ""),
                "market_slug": market.get("slug", ""),
                "market_question": market.get("question", ""),
                "condition_id": market.get("conditionId", ""),
                "question_id": market.get("questionID", ""),
                "market_start_date": market.get("startDate", ""),
                "market_end_date": market.get("endDate", ""),
                "market_active": market.get("active", ""),
                "market_closed": market.get("closed", ""),
                "market_archived": market.get("archived", ""),
                "market_restricted": market.get("restricted", ""),
                "enable_order_book": market.get("enableOrderBook", ""),
                "accepting_orders": market.get("acceptingOrders", ""),
                "outcome_index": target.outcome_index,
                "outcome": target.outcome,
                "token_id": target.token_id,
                "outcome_price": target.outcome_price,
                "market_best_bid": market.get("bestBid", ""),
                "market_best_ask": market.get("bestAsk", ""),
                "market_spread": market.get("spread", ""),
                "market_last_trade_price": market.get("lastTradePrice", ""),
                "market_volume": market.get("volume", ""),
                "market_volume_24hr": market.get("volume24hr", ""),
                "market_liquidity": market.get("liquidity", ""),
                "order_price_min_tick_size": market.get("orderPriceMinTickSize", ""),
                "order_min_size": market.get("orderMinSize", ""),
                "event_json": json_cell(event),
                "market_json": json_cell(market),
            }
        )

    return rows


def chunks(values: list[str], size: int) -> list[list[str]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def fetch_one_book(token_id: str, *, timeout: float, retries: int) -> dict[str, Any]:
    url = f"{CLOB_BASE_URL}/book?{parse.urlencode({'token_id': token_id})}"
    return request_json(url, timeout=timeout, retries=retries)


def fetch_books(
    token_ids: list[str],
    *,
    batch_size: int,
    timeout: float,
    retries: int,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    books: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []

    for token_chunk in chunks(token_ids, max(batch_size, 1)):
        try:
            url = f"{CLOB_BASE_URL}/books"
            payload = [{"token_id": token_id} for token_id in token_chunk]
            response = request_json(
                url,
                method="POST",
                payload=payload,
                timeout=timeout,
                retries=retries,
            )
            if not isinstance(response, list):
                raise RuntimeError(f"Unexpected /books response: {type(response).__name__}")
            for book in response:
                asset_id = str(book.get("asset_id", ""))
                if asset_id:
                    books[asset_id] = book
        except Exception as exc:
            for token_id in token_chunk:
                try:
                    book = fetch_one_book(token_id, timeout=timeout, retries=retries)
                    asset_id = str(book.get("asset_id", token_id))
                    books[asset_id] = book
                except Exception as single_exc:
                    errors.append(
                        {
                            "scope": "order_book",
                            "endpoint": f"{CLOB_BASE_URL}/book",
                            "token_id": token_id,
                            "error": f"batch failed: {exc}; single failed: {single_exc}",
                        }
                    )

    return books, errors


def best_level(levels: list[dict[str, Any]], *, side: str) -> dict[str, Any] | None:
    valid = []
    for level in levels:
        price = decimal_or_none(level.get("price"))
        if price is None:
            continue
        valid.append((price, level))
    if not valid:
        return None
    if side == "bid":
        return max(valid, key=lambda item: item[0])[1]
    return min(valid, key=lambda item: item[0])[1]


def sum_sizes(levels: list[dict[str, Any]]) -> Decimal:
    total = Decimal("0")
    for level in levels:
        size = decimal_or_none(level.get("size"))
        if size is not None:
            total += size
    return total


def timestamp_ms_to_iso(value: Any) -> str:
    if value in (None, ""):
        return ""
    try:
        number = int(str(value))
    except ValueError:
        return ""
    seconds = number / 1000 if number > 10_000_000_000 else number
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="seconds").replace(
            "+00:00", "Z"
        )
    except (OverflowError, OSError, ValueError):
        return ""


def book_summary(book: dict[str, Any]) -> dict[str, str]:
    bids = book.get("bids") or []
    asks = book.get("asks") or []
    best_bid = best_level(bids, side="bid")
    best_ask = best_level(asks, side="ask")

    best_bid_price = decimal_or_none(best_bid.get("price")) if best_bid else None
    best_bid_size = decimal_or_none(best_bid.get("size")) if best_bid else None
    best_ask_price = decimal_or_none(best_ask.get("price")) if best_ask else None
    best_ask_size = decimal_or_none(best_ask.get("size")) if best_ask else None

    spread = None
    midpoint = None
    if best_bid_price is not None and best_ask_price is not None:
        spread = best_ask_price - best_bid_price
        midpoint = (best_ask_price + best_bid_price) / Decimal("2")

    return {
        "bid_count": str(len(bids)),
        "ask_count": str(len(asks)),
        "best_bid_price": decimal_text(best_bid_price),
        "best_bid_size": decimal_text(best_bid_size),
        "best_ask_price": decimal_text(best_ask_price),
        "best_ask_size": decimal_text(best_ask_size),
        "spread": decimal_text(spread),
        "midpoint": decimal_text(midpoint),
        "total_bid_size": decimal_text(sum_sizes(bids)),
        "total_ask_size": decimal_text(sum_sizes(asks)),
    }


def book_rows(
    targets_by_token: dict[str, TokenTarget],
    books_by_token: dict[str, dict[str, Any]],
    *,
    snapshot_id: str,
    snapshot_utc: str,
    source_url: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    for token_id, target in targets_by_token.items():
        book = books_by_token.get(token_id)
        if not book:
            continue
        row = {
            "snapshot_id": snapshot_id,
            "snapshot_utc": snapshot_utc,
            "source_url": source_url,
            **target_key_fields(target),
            "book_market": book.get("market", ""),
            "asset_id": book.get("asset_id", ""),
            "book_timestamp": book.get("timestamp", ""),
            "book_timestamp_utc": timestamp_ms_to_iso(book.get("timestamp")),
            "book_hash": book.get("hash", ""),
            "min_order_size": book.get("min_order_size", ""),
            "tick_size": book.get("tick_size", ""),
            "neg_risk": book.get("neg_risk", ""),
            "last_trade_price": book.get("last_trade_price", ""),
            "raw_book_json": json_cell(book),
        }
        row.update(book_summary(book))
        rows.append(row)

    return rows


def sorted_levels(levels: list[dict[str, Any]], *, side: str) -> list[tuple[int, dict[str, Any]]]:
    indexed = list(enumerate(levels))

    def price_key(item: tuple[int, dict[str, Any]]) -> Decimal:
        price = decimal_or_none(item[1].get("price"))
        return price if price is not None else Decimal("-1")

    return sorted(indexed, key=price_key, reverse=(side == "bid"))


def level_rows(
    targets_by_token: dict[str, TokenTarget],
    books_by_token: dict[str, dict[str, Any]],
    *,
    snapshot_id: str,
    snapshot_utc: str,
    source_url: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    for token_id, target in targets_by_token.items():
        book = books_by_token.get(token_id)
        if not book:
            continue

        base = {
            "snapshot_id": snapshot_id,
            "snapshot_utc": snapshot_utc,
            "source_url": source_url,
            **target_key_fields(target),
            "book_hash": book.get("hash", ""),
            "book_timestamp": book.get("timestamp", ""),
        }

        for side, raw_levels in (("bid", book.get("bids") or []), ("ask", book.get("asks") or [])):
            for level_from_best, (response_index, level) in enumerate(
                sorted_levels(raw_levels, side=side), start=1
            ):
                price = decimal_or_none(level.get("price"))
                size = decimal_or_none(level.get("size"))
                notional = price * size if price is not None and size is not None else None
                rows.append(
                    {
                        **base,
                        "side": side,
                        "response_index": response_index,
                        "level_from_best": level_from_best,
                        "price": level.get("price", ""),
                        "size": level.get("size", ""),
                        "notional": decimal_text(notional),
                        "raw_level_json": json_cell(level),
                    }
                )

    return rows


def append_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    should_write_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        if should_write_header:
            writer.writeheader()
        writer.writerows(rows)


def write_snapshot(
    output_dir: Path,
    *,
    snapshot_id: str,
    snapshot_utc: str,
    source_url: str,
    targets: list[TokenTarget],
    books_by_token: dict[str, dict[str, Any]],
    errors: list[dict[str, Any]],
) -> None:
    targets_by_token = {target.token_id: target for target in targets}

    append_csv(
        output_dir / "markets.csv",
        MARKET_FIELDS,
        market_rows(targets, snapshot_id=snapshot_id, snapshot_utc=snapshot_utc, source_url=source_url),
    )
    append_csv(
        output_dir / "order_books.csv",
        BOOK_FIELDS,
        book_rows(
            targets_by_token,
            books_by_token,
            snapshot_id=snapshot_id,
            snapshot_utc=snapshot_utc,
            source_url=source_url,
        ),
    )
    append_csv(
        output_dir / "order_book_levels.csv",
        LEVEL_FIELDS,
        level_rows(
            targets_by_token,
            books_by_token,
            snapshot_id=snapshot_id,
            snapshot_utc=snapshot_utc,
            source_url=source_url,
        ),
    )

    if errors:
        append_csv(output_dir / "errors.csv", ERROR_FIELDS, errors)


def collect_once(args: argparse.Namespace) -> tuple[int, int, int]:
    snapshot_dt = utc_now()
    snapshot_utc = iso_utc(snapshot_dt)
    snapshot_id = f"{snapshot_dt.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"

    events = discover_events(
        args.page_url,
        filter_name=args.filter,
        timeout=args.timeout,
        retries=args.retries,
        allow_partial=args.allow_partial,
    )
    targets = build_token_targets(events)
    token_ids = [target.token_id for target in targets]

    if args.dry_run:
        print(
            f"Discovered {len(events)} events, {len(targets)} outcome tokens. "
            f"Dry run did not fetch order books."
        )
        return len(events), len(targets), 0

    books_by_token, fetch_errors = fetch_books(
        token_ids,
        batch_size=args.batch_size,
        timeout=args.timeout,
        retries=args.retries,
    )

    errors: list[dict[str, Any]] = []
    for fetch_error in fetch_errors:
        token_id = fetch_error.get("token_id", "")
        target = next((item for item in targets if item.token_id == token_id), None)
        ids = target_key_fields(target) if target else {}
        errors.append(
            {
                "snapshot_id": snapshot_id,
                "snapshot_utc": snapshot_utc,
                "source_url": args.page_url,
                "scope": fetch_error.get("scope", "order_book"),
                "endpoint": fetch_error.get("endpoint", ""),
                "event_id": ids.get("event_id", ""),
                "market_id": ids.get("market_id", ""),
                "token_id": token_id,
                "error": fetch_error.get("error", ""),
            }
        )

    missing = sorted(set(token_ids) - set(books_by_token))
    for token_id in missing:
        target = next((item for item in targets if item.token_id == token_id), None)
        ids = target_key_fields(target) if target else {}
        errors.append(
            {
                "snapshot_id": snapshot_id,
                "snapshot_utc": snapshot_utc,
                "source_url": args.page_url,
                "scope": "order_book",
                "endpoint": f"{CLOB_BASE_URL}/books",
                "event_id": ids.get("event_id", ""),
                "market_id": ids.get("market_id", ""),
                "token_id": token_id,
                "error": "No book returned for token",
            }
        )

    write_snapshot(
        Path(args.output_dir),
        snapshot_id=snapshot_id,
        snapshot_utc=snapshot_utc,
        source_url=args.page_url,
        targets=targets,
        books_by_token=books_by_token,
        errors=errors,
    )

    print(
        f"{snapshot_utc} snapshot={snapshot_id} "
        f"events={len(events)} tokens={len(targets)} books={len(books_by_token)} errors={len(errors)}"
    )
    return len(events), len(targets), len(books_by_token)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape Polymarket finance/earnings markets and collect CLOB order books."
    )
    parser.add_argument("--page-url", default=PAGE_URL, help=f"Polymarket page to scrape. Default: {PAGE_URL}")
    parser.add_argument("--filter", default="earnings", help="Finance filter name in the Next.js query cache.")
    parser.add_argument("--output-dir", default="data/polymarket_earnings", help="Directory for CSV output.")
    parser.add_argument("--interval-seconds", type=float, default=60.0, help="Delay between snapshots.")
    parser.add_argument(
        "--iterations",
        type=int,
        default=1,
        help="Number of snapshots to collect. Use 0 for infinite polling.",
    )
    parser.add_argument("--batch-size", type=int, default=100, help="CLOB /books token batch size.")
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout in seconds.")
    parser.add_argument("--retries", type=int, default=2, help="HTTP retries per request.")
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Allow collection when the scraped page reports more events than are embedded.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Only discover markets; do not fetch books or write CSV.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    iteration = 0

    while args.iterations == 0 or iteration < args.iterations:
        iteration += 1
        try:
            collect_once(args)
        except KeyboardInterrupt:
            print("Interrupted", file=sys.stderr)
            return 130
        except Exception as exc:
            print(f"Collection failed: {exc}", file=sys.stderr)
            if args.iterations == 1:
                return 1

        if args.iterations == 0 or iteration < args.iterations:
            time.sleep(args.interval_seconds)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
