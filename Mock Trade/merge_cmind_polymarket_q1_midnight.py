"""Merge Q1/Q2 2026 Polymarket midnight prices with daily Cmind predictions."""

from __future__ import annotations

import csv
import re
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


DATA_DIR = Path(__file__).resolve().parent / "Data"
POLYMARKET_PATHS = [DATA_DIR / "polymarket.csv", DATA_DIR / "archive" / "polymarket.csv"]
CMIND_PATHS = [DATA_DIR / "cmind.csv", DATA_DIR / "archive" / "cmind.csv"]
GROUND_TRUTH_PATH = DATA_DIR / "support" / "ground_truth.csv"
OUTPUT_PATH = DATA_DIR / "merged.csv"

RESOLUTION_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
RESOLUTION_END_EXCLUSIVE = datetime(2026, 7, 1, tzinfo=timezone.utc)

OUTPUT_COLUMNS = [
    "ticker",
    "polymarket_ticker",
    "question",
    "event_slug",
    "series",
    "resolution_date",
    "polymarket_closed",
    "ground_truth_closed",
    "beat",
    "polymarket_datetime_utc",
    "prediction_date",
    "forecast_period_year",
    "forecast_period",
    "polymarket_yes_prob",
    "polymarket_yes_pct",
    "cmind_probability",
    "edge",
    "pnl_per_share",
]


def first_existing(paths: list[Path]) -> Path:
    for path in paths:
        if path.exists():
            return path
    raise FileNotFoundError(f"None of these files exist: {paths}")


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def parse_datetime(value: str) -> datetime | None:
    if value is None or not str(value).strip():
        return None
    parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalized_ticker(row: dict[str, Any]) -> str:
    match = re.search(r"\(([^)]+)\)", str(row.get("question", "")))
    ticker = match.group(1) if match else row.get("ticker", "")
    return str(ticker).upper().strip()


def forecast_period_from_resolution(resolution_dt: datetime) -> str:
    quarter = (resolution_dt.month - 1) // 3 + 1
    return f"Q{quarter}"


def load_ground_truth() -> dict[tuple[str, str, str], dict[str, Any]]:
    ground_truth = {}
    for row in read_csv(GROUND_TRUTH_PATH):
        ticker = normalized_ticker(row)
        key = (ticker, row["question"], row["resolution_date"])
        ground_truth[key] = {
            "ground_truth_closed": row.get("closed", ""),
            "beat": row.get("beat", ""),
        }
    return ground_truth


def load_cmind(path: Path) -> dict[tuple[str, int, str, str], float]:
    cmind = {}
    for row in read_csv(path):
        ticker = row["Ticker"].upper().strip()
        forecast_year = int(float(row["Forecast Period_Year"]))
        forecast_period = row["Forecast Period"].upper().strip()
        prediction_date = row["Prediction Date"]
        probability = row.get("Prediction Probability", "")
        if not ticker or not prediction_date or probability == "":
            continue
        key = (ticker, forecast_year, forecast_period, prediction_date)
        cmind[key] = float(probability)
    return cmind


def load_midnight_polymarket(path: Path) -> tuple[list[dict[str, Any]], Counter[str]]:
    midnight_rows = []
    event_slugs = set()
    row_counts_by_quarter: Counter[str] = Counter()

    for row in read_csv(path):
        resolution_dt = parse_datetime(row["resolution_date"])
        polymarket_dt = parse_datetime(row["datetime_utc"])
        if resolution_dt is None or polymarket_dt is None:
            continue
        if not (RESOLUTION_START <= resolution_dt < RESOLUTION_END_EXCLUSIVE):
            continue
        if polymarket_dt.hour != 0 or polymarket_dt.minute != 0:
            continue

        ticker = normalized_ticker(row)
        forecast_period_year = resolution_dt.year
        forecast_period = forecast_period_from_resolution(resolution_dt)
        prediction_date = polymarket_dt.date().isoformat()
        yes_prob = float(row["yes_prob"]) if row.get("yes_prob", "") != "" else None
        yes_pct = float(row["yes_pct"]) if row.get("yes_pct", "") != "" else None
        if yes_prob is None:
            continue

        quarter_key = f"{forecast_period_year}{forecast_period}"
        row_counts_by_quarter[quarter_key] += 1
        event_slugs.add(row["event_slug"])
        midnight_rows.append(
            {
                "ticker": ticker,
                "polymarket_ticker": row["ticker"],
                "question": row["question"],
                "event_slug": row["event_slug"],
                "series": row.get("series", ""),
                "resolution_date": row["resolution_date"],
                "polymarket_closed": row.get("closed", ""),
                "polymarket_datetime_utc": polymarket_dt.isoformat().replace("+00:00", "+00:00"),
                "prediction_date": prediction_date,
                "forecast_period_year": forecast_period_year,
                "forecast_period": forecast_period,
                "polymarket_yes_prob": yes_prob,
                "polymarket_yes_pct": yes_pct,
            }
        )

    return midnight_rows, row_counts_by_quarter


def merge_rows(
    polymarket_rows: list[dict[str, Any]],
    ground_truth: dict[tuple[str, str, str], dict[str, Any]],
    cmind: dict[tuple[str, int, str, str], float],
) -> tuple[list[dict[str, Any]], int]:
    merged = []
    missing_cmind = 0

    for row in polymarket_rows:
        truth = ground_truth.get((row["ticker"], row["question"], row["resolution_date"]), {})
        cmind_key = (
            row["ticker"],
            row["forecast_period_year"],
            row["forecast_period"],
            row["prediction_date"],
        )
        cmind_probability = cmind.get(cmind_key)
        if cmind_probability is None:
            missing_cmind += 1

        beat = truth.get("beat", "")
        pnl_per_share = ""
        if beat != "":
            pnl_per_share = float(beat) - row["polymarket_yes_prob"]

        edge = ""
        if cmind_probability is not None:
            edge = cmind_probability - row["polymarket_yes_prob"]

        output = {
            **row,
            "ground_truth_closed": truth.get("ground_truth_closed", ""),
            "beat": beat,
            "cmind_probability": "" if cmind_probability is None else cmind_probability,
            "edge": edge,
            "pnl_per_share": pnl_per_share,
        }
        merged.append(output)

    merged.sort(key=lambda item: (item["resolution_date"], item["ticker"], item["polymarket_datetime_utc"]))
    return merged, missing_cmind


def write_merged(rows: list[dict[str, Any]]) -> None:
    with OUTPUT_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    polymarket_path = first_existing(POLYMARKET_PATHS)
    cmind_path = first_existing(CMIND_PATHS)

    polymarket_rows, midnight_counts_by_quarter = load_midnight_polymarket(polymarket_path)
    ground_truth = load_ground_truth()
    cmind = load_cmind(cmind_path)
    merged, missing_cmind = merge_rows(polymarket_rows, ground_truth, cmind)
    write_merged(merged)

    merged_quarters = Counter(f"{row['forecast_period_year']}{row['forecast_period']}" for row in merged)
    rows_with_cmind = sum(1 for row in merged if row["cmind_probability"] != "")
    print(f"Polymarket source: {polymarket_path}")
    print(f"Cmind source: {cmind_path}")
    print(f"Polymarket Q1/Q2 midnight rows: {len(polymarket_rows):,}")
    print(f"Polymarket midnight rows by quarter: {dict(sorted(midnight_counts_by_quarter.items()))}")
    print(f"Rows written: {len(merged):,}")
    print(f"Merged rows by quarter: {dict(sorted(merged_quarters.items()))}")
    print(f"Rows with Cmind prediction: {rows_with_cmind:,}")
    print(f"Rows missing Cmind prediction: {missing_cmind:,}")
    print(f"Events retained: {len({row['event_slug'] for row in merged}):,}")
    print(f"Tickers retained: {len({row['ticker'] for row in merged}):,}")
    print(f"Wrote: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
