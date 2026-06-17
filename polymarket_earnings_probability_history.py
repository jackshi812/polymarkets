#!/usr/bin/env python3
"""Export Polymarket earnings probability/price history to CSV."""

from __future__ import annotations

import argparse
import csv
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import parse
from zoneinfo import ZoneInfo

from polymarket_earnings_collector import (
    CLOB_BASE_URL,
    PAGE_URL,
    TokenTarget,
    build_token_targets,
    discover_events,
    iso_utc,
    json_cell,
    request_json,
    utc_now,
)


GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"

PROBABILITY_FIELDS = [
    "collected_at_utc",
    "source_url",
    "interval",
    "fidelity_minutes",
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
    "timestamp",
    "timestamp_utc",
    "timestamp_local",
    "probability",
    "probability_percent",
    "raw_point_json",
]


def timestamp_to_iso(value: Any, tz: ZoneInfo | timezone = timezone.utc) -> str:
    if value in (None, ""):
        return ""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return ""
    return datetime.fromtimestamp(number, tz=timezone.utc).astimezone(tz).isoformat(timespec="seconds")


def probability_percent(value: Any) -> str:
    try:
        return f"{float(value) * 100:.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return ""


def target_metadata(target: TokenTarget) -> dict[str, Any]:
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


def fetch_probability_history(
    token_id: str,
    *,
    interval: str,
    fidelity: int,
    timeout: float,
    retries: int,
) -> list[dict[str, Any]]:
    params = {
        "market": token_id,
        "interval": interval,
        "fidelity": str(fidelity),
    }
    url = f"{CLOB_BASE_URL}/prices-history?{parse.urlencode(params)}"
    response = request_json(url, timeout=timeout, retries=retries)
    history = response.get("history", []) if isinstance(response, dict) else []
    if not isinstance(history, list):
        raise RuntimeError(f"Unexpected prices-history response for token {token_id}")
    return history


def discover_gamma_events(
    *,
    tag_slug: str,
    series_slug: str,
    status: str,
    order: str,
    ascending: bool,
    page_size: int,
    max_events: int,
    timeout: float,
    retries: int,
    sleep_seconds: float,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    offset = 0
    limit = max(page_size, 1)

    while True:
        params: dict[str, str] = {
            "limit": str(limit),
            "offset": str(offset),
        }
        if series_slug:
            params["series_slug"] = series_slug
        else:
            params["tag_slug"] = tag_slug
        if order:
            params["order"] = order
            params["ascending"] = "true" if ascending else "false"
        if status == "active":
            params.update({"active": "true", "closed": "false", "archived": "false"})
        elif status == "closed":
            params["closed"] = "true"
        elif status == "archived":
            params["archived"] = "true"

        url = f"{GAMMA_EVENTS_URL}?{parse.urlencode(params)}"
        page = request_json(url, timeout=timeout, retries=retries)
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected Gamma events response: {type(page).__name__}")
        if not page:
            break

        for event in page:
            event_id = str(event.get("id", ""))
            if event_id and event_id in seen_ids:
                continue
            if event_id:
                seen_ids.add(event_id)
            events.append(event)
            if max_events > 0 and len(events) >= max_events:
                return events

        if len(page) < limit:
            break

        offset += limit
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

    return events


def build_rows(
    targets: list[TokenTarget],
    *,
    collected_at_utc: str,
    source_url: str,
    interval: str,
    fidelity: int,
    timezone_name: str,
    timeout: float,
    retries: int,
    sleep_seconds: float,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    local_tz = ZoneInfo(timezone_name)

    for index, target in enumerate(targets, start=1):
        history = fetch_probability_history(
            target.token_id,
            interval=interval,
            fidelity=fidelity,
            timeout=timeout,
            retries=retries,
        )
        metadata = target_metadata(target)
        for point in history:
            timestamp = point.get("t", "")
            probability = point.get("p", "")
            rows.append(
                {
                    "collected_at_utc": collected_at_utc,
                    "source_url": source_url,
                    "interval": interval,
                    "fidelity_minutes": fidelity,
                    **metadata,
                    "timestamp": timestamp,
                    "timestamp_utc": timestamp_to_iso(timestamp),
                    "timestamp_local": timestamp_to_iso(timestamp, local_tz),
                    "probability": probability,
                    "probability_percent": probability_percent(probability),
                    "raw_point_json": json_cell(point),
                }
            )
        if sleep_seconds > 0 and index < len(targets):
            time.sleep(sleep_seconds)

    return sorted(rows, key=lambda row: (row["event_slug"], row["outcome_index"], row["timestamp"]))


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=PROBABILITY_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export Polymarket earnings probability history.")
    parser.add_argument(
        "--source",
        choices=["page", "gamma"],
        default="page",
        help="Discovery source. page = current earnings page; gamma = Gamma API historical event discovery.",
    )
    parser.add_argument("--page-url", default=PAGE_URL, help=f"Polymarket page to scrape. Default: {PAGE_URL}")
    parser.add_argument("--filter", default="earnings", help="Finance filter name in the Next.js query cache.")
    parser.add_argument("--tag-slug", default="earnings", help="Gamma API tag slug when --source gamma.")
    parser.add_argument(
        "--series-slug",
        default="",
        help="Gamma API series slug when --source gamma, e.g. adbe-earnings. Overrides --tag-slug.",
    )
    parser.add_argument(
        "--gamma-status",
        choices=["all", "active", "closed", "archived"],
        default="all",
        help="Gamma event status filter when --source gamma. Default: all.",
    )
    parser.add_argument("--gamma-order", default="endDate", help="Gamma order field. Default: endDate.")
    parser.add_argument(
        "--gamma-ascending",
        action="store_true",
        help="Sort Gamma discovery ascending. Default is descending/newest first.",
    )
    parser.add_argument("--gamma-page-size", type=int, default=100, help="Gamma API event page size.")
    parser.add_argument(
        "--max-events",
        type=int,
        default=0,
        help="Maximum discovered events to process. Use 0 for no explicit cap.",
    )
    parser.add_argument("--output-dir", default="data/polymarket_earnings", help="Directory for CSV output.")
    parser.add_argument("--interval", default="1w", help="Polymarket price-history interval, e.g. 1d, 1w, 1m, max.")
    parser.add_argument("--fidelity", type=int, default=30, help="Point spacing in minutes. Default: 30.")
    parser.add_argument("--timezone", default="America/Chicago", help="Timezone for timestamp_local.")
    parser.add_argument("--outcome", default="Yes", help="Outcome to export by default. Default: Yes.")
    parser.add_argument("--all-outcomes", action="store_true", help="Export every outcome token, not just --outcome.")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    parser.add_argument("--retries", type=int, default=2, help="HTTP retries per request.")
    parser.add_argument("--sleep-seconds", type=float, default=0.05, help="Delay between token requests.")
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Allow collection when the scraped page reports more events than are embedded.",
    )
    parser.add_argument("--output-file", help="Optional explicit output CSV path.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    collected_at_utc = iso_utc(utc_now())

    if args.source == "gamma":
        events = discover_gamma_events(
            tag_slug=args.tag_slug,
            series_slug=args.series_slug,
            status=args.gamma_status,
            order=args.gamma_order,
            ascending=args.gamma_ascending,
            page_size=args.gamma_page_size,
            max_events=args.max_events,
            timeout=args.timeout,
            retries=args.retries,
            sleep_seconds=args.sleep_seconds,
        )
        source_params = {"series_slug": args.series_slug} if args.series_slug else {"tag_slug": args.tag_slug}
        source_url = f"{GAMMA_EVENTS_URL}?{parse.urlencode(source_params)}"
    else:
        events = discover_events(
            args.page_url,
            filter_name=args.filter,
            timeout=args.timeout,
            retries=args.retries,
            allow_partial=args.allow_partial,
        )
        if args.max_events > 0:
            events = events[: args.max_events]
        source_url = args.page_url

    targets = build_token_targets(events)
    if not args.all_outcomes:
        targets = [target for target in targets if target.outcome.lower() == args.outcome.lower()]

    if not targets:
        raise RuntimeError("No matching outcome tokens found")

    rows = build_rows(
        targets,
        collected_at_utc=collected_at_utc,
        source_url=source_url,
        interval=args.interval,
        fidelity=args.fidelity,
        timezone_name=args.timezone,
        timeout=args.timeout,
        retries=args.retries,
        sleep_seconds=args.sleep_seconds,
    )

    if args.output_file:
        output_path = Path(args.output_file)
    else:
        safe_interval = args.interval.replace("/", "-")
        outcome_label = "all_outcomes" if args.all_outcomes else args.outcome.lower()
        if args.source == "gamma":
            filename = f"probability_history_gamma_{outcome_label}_{safe_interval}_{args.fidelity}m.csv"
        else:
            filename = f"probability_history_{outcome_label}_{safe_interval}_{args.fidelity}m.csv"
        output_path = Path(args.output_dir) / filename

    write_csv(output_path, rows)
    print(
        f"source={args.source} events={len(events)} tokens={len(targets)} rows={len(rows)} "
        f"interval={args.interval} fidelity={args.fidelity}m output={output_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
