"""Merge Q1 2026 Polymarket midnight prices with daily Cmind predictions."""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd


DATA_DIR = Path(__file__).resolve().parent / "Data"
POLYMARKET_PATH = DATA_DIR / "earnings_histories_long.csv"
GROUND_TRUTH_PATH = DATA_DIR / "earnings_ground_truth.csv"
CMIND_DIR = DATA_DIR / "cmind_predictions"
OUTPUT_PATH = DATA_DIR / "merged_cmind_polymarket_q1_2026_midnight.csv"

RESOLUTION_START = pd.Timestamp("2026-01-01", tz="UTC")
RESOLUTION_END_EXCLUSIVE = pd.Timestamp("2026-04-01", tz="UTC")


def latest_cmind_path() -> Path:
    candidates = sorted(
        CMIND_DIR.glob("Cmind_all_tickers_forecast_*_eps_prediction_history*.csv"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No all-ticker Cmind prediction file found in {CMIND_DIR}")
    return candidates[0]


def normalized_ticker(row: pd.Series) -> str:
    match = re.search(r"\(([^)]+)\)", str(row.get("question", "")))
    ticker = match.group(1) if match else row.get("ticker", "")
    return str(ticker).upper().strip()


def forecast_period_from_resolution(resolution_dt: pd.Series) -> pd.Series:
    quarter = ((resolution_dt.dt.month - 1) // 3 + 1).astype("Int64")
    return "Q" + quarter.astype(str)


def load_polymarket() -> pd.DataFrame:
    polymarket = pd.read_csv(POLYMARKET_PATH)
    polymarket = polymarket.rename(
        columns={
            "ticker": "polymarket_ticker",
            "closed": "polymarket_closed",
            "datetime_utc": "polymarket_datetime_utc",
            "yes_prob": "polymarket_yes_prob",
            "yes_pct": "polymarket_yes_pct",
        }
    )
    polymarket["resolution_dt"] = pd.to_datetime(polymarket["resolution_date"], utc=True, errors="coerce")
    polymarket["polymarket_datetime_utc"] = pd.to_datetime(
        polymarket["polymarket_datetime_utc"], utc=True, errors="coerce"
    )
    polymarket["ticker"] = polymarket.apply(normalized_ticker, axis=1)

    filtered = polymarket[
        polymarket["resolution_dt"].ge(RESOLUTION_START)
        & polymarket["resolution_dt"].lt(RESOLUTION_END_EXCLUSIVE)
    ].copy()
    midnight = filtered[
        filtered["polymarket_datetime_utc"].dt.hour.eq(0)
        & filtered["polymarket_datetime_utc"].dt.minute.eq(0)
    ].copy()

    midnight["prediction_date"] = midnight["polymarket_datetime_utc"].dt.strftime("%Y-%m-%d")
    midnight["forecast_period_year"] = midnight["resolution_dt"].dt.year.astype("Int64")
    midnight["forecast_period"] = forecast_period_from_resolution(midnight["resolution_dt"])
    return midnight


def load_ground_truth() -> pd.DataFrame:
    ground_truth = pd.read_csv(GROUND_TRUTH_PATH)
    ground_truth = ground_truth.rename(columns={"closed": "ground_truth_closed"})
    ground_truth["ticker"] = ground_truth.apply(normalized_ticker, axis=1)
    return ground_truth[["ticker", "question", "resolution_date", "ground_truth_closed", "beat"]].drop_duplicates()


def load_cmind(cmind_path: Path) -> pd.DataFrame:
    cmind = pd.read_csv(cmind_path)
    cmind = cmind.rename(
        columns={
            "Ticker": "ticker",
            "Forecast Period_Year": "forecast_period_year",
            "Forecast Period": "forecast_period",
            "Prediction Date": "prediction_date",
            "Prediction Probability": "cmind_probability",
        }
    )
    cmind["ticker"] = cmind["ticker"].astype(str).str.upper().str.strip()
    cmind["forecast_period"] = cmind["forecast_period"].astype(str).str.upper().str.strip()
    cmind["forecast_period_year"] = pd.to_numeric(cmind["forecast_period_year"], errors="coerce").astype("Int64")
    cmind["prediction_date"] = pd.to_datetime(cmind["prediction_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    cmind["cmind_probability"] = pd.to_numeric(cmind["cmind_probability"], errors="coerce")
    cmind = cmind.dropna(subset=["ticker", "forecast_period_year", "forecast_period", "prediction_date", "cmind_probability"])
    return cmind[
        ["ticker", "forecast_period_year", "forecast_period", "prediction_date", "cmind_probability"]
    ].drop_duplicates()


def main() -> None:
    cmind_path = latest_cmind_path()

    polymarket = load_polymarket()
    ground_truth = load_ground_truth()
    cmind = load_cmind(cmind_path)

    polymarket_with_truth = polymarket.merge(
        ground_truth,
        on=["ticker", "question", "resolution_date"],
        how="left",
        validate="many_to_one",
    )

    merged = polymarket_with_truth.merge(
        cmind,
        on=["ticker", "forecast_period_year", "forecast_period", "prediction_date"],
        how="left",
        validate="many_to_one",
    )

    rows_before_cmind_filter = len(merged)
    merged = merged.dropna(subset=["cmind_probability"]).copy()
    merged["edge"] = merged["cmind_probability"] - merged["polymarket_yes_prob"]
    merged["pnl_per_share"] = merged["beat"] - merged["polymarket_yes_prob"]

    output_columns = [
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
    merged = merged[[column for column in output_columns if column in merged.columns]]
    merged = merged.sort_values(["ticker", "resolution_date", "polymarket_datetime_utc"]).reset_index(drop=True)
    merged.to_csv(OUTPUT_PATH, index=False)

    print(f"Cmind source: {cmind_path}")
    print(f"Polymarket Q1-resolution midnight rows: {len(polymarket):,}")
    print(f"Rows after Cmind-available filter: {len(merged):,}")
    print(f"Dropped for missing Cmind prediction: {rows_before_cmind_filter - len(merged):,}")
    print(f"Events retained: {merged['event_slug'].nunique():,}")
    print(f"Tickers retained: {merged['ticker'].nunique():,}")
    print(f"Wrote: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
