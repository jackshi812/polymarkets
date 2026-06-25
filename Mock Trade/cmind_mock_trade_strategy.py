"""Run a simple Cmind-threshold mock trade on Polymarket earnings markets."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pandas as pd


DATA_DIR = Path(__file__).resolve().parent / "Data"
POLYMARKET_PATH = DATA_DIR / "polymarket.csv"
GROUND_TRUTH_PATH = DATA_DIR / "support" / "ground_truth.csv"
CMIND_PATH = DATA_DIR / "cmind.csv"
CMIND_DIR = DATA_DIR / "cmind_predictions"
PEER_GROUP_PATH = DATA_DIR / "support" / "cmind_peers.csv"
DEFAULT_OUTPUT_PATH = DATA_DIR / "archive" / "trade_results.csv"
DEFAULT_SKIPPED_PATH = DATA_DIR / "archive" / "trade_skipped.csv"

WINDOW_START = pd.Timestamp("2026-01-01", tz="UTC")
WINDOW_END_EXCLUSIVE = pd.Timestamp("2026-04-01", tz="UTC")
DEFAULT_TRADE_DAYS_PRIOR_TO_RESOLUTION = 7


def normalized_ticker(row: pd.Series) -> str:
    match = re.search(r"\(([^)]+)\)", str(row.get("question", "")))
    ticker = match.group(1) if match else row.get("ticker", "")
    return str(ticker).upper().strip()


def cmind_paths() -> list[Path]:
    if CMIND_PATH.exists():
        return [CMIND_PATH]

    candidates = sorted(CMIND_DIR.glob("*.csv"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise FileNotFoundError(f"No Cmind prediction file found at {CMIND_PATH} or in {CMIND_DIR}")
    return candidates


def load_ground_truth() -> pd.DataFrame:
    ground_truth = pd.read_csv(GROUND_TRUTH_PATH)
    ground_truth["ticker"] = ground_truth.apply(normalized_ticker, axis=1)
    ground_truth["resolution_dt"] = pd.to_datetime(ground_truth["resolution_date"], utc=True, errors="coerce")
    ground_truth["beat"] = pd.to_numeric(ground_truth["beat"], errors="coerce")
    ground_truth = ground_truth.rename(columns={"closed": "ground_truth_closed"})
    return ground_truth[
        ["ticker", "question", "resolution_date", "resolution_dt", "ground_truth_closed", "beat"]
    ].drop_duplicates()


def load_polymarket_history() -> pd.DataFrame:
    history = pd.read_csv(POLYMARKET_PATH)
    history["ticker"] = history.apply(normalized_ticker, axis=1)
    history["polymarket_datetime_utc"] = pd.to_datetime(history["datetime_utc"], utc=True, errors="coerce")
    history["polymarket_yes_prob"] = pd.to_numeric(history["yes_prob"], errors="coerce")
    history = history.rename(columns={"closed": "polymarket_closed", "yes_pct": "polymarket_yes_pct"})
    return history.dropna(subset=["ticker", "event_slug", "polymarket_datetime_utc", "polymarket_yes_prob"])


def load_cmind(paths: list[Path]) -> pd.DataFrame:
    frames = []
    for source_rank, path in enumerate(paths):
        frame = pd.read_csv(path)
        frame = frame.rename(
            columns={
                "Ticker": "ticker",
                "Forecast Period_Year": "cmind_forecast_period_year",
                "Forecast Period": "cmind_forecast_period",
                "Prediction Date": "cmind_prediction_date",
                "Prediction Probability": "cmind_prediction_prob",
            }
        )
        frame["cmind_source_file"] = path.name
        frame["cmind_source_rank"] = source_rank
        frames.append(frame)

    cmind = pd.concat(frames, ignore_index=True)
    cmind["ticker"] = cmind["ticker"].astype(str).str.upper().str.strip()
    cmind["cmind_forecast_period_year"] = pd.to_numeric(
        cmind["cmind_forecast_period_year"], errors="coerce"
    ).astype("Int64")
    cmind["cmind_forecast_period"] = cmind["cmind_forecast_period"].astype(str).str.upper().str.strip()
    cmind["cmind_prediction_date"] = pd.to_datetime(
        cmind["cmind_prediction_date"], errors="coerce"
    ).dt.normalize()
    cmind["cmind_prediction_prob"] = pd.to_numeric(cmind["cmind_prediction_prob"], errors="coerce")
    cmind = cmind.dropna(
        subset=[
            "ticker",
            "cmind_prediction_date",
            "cmind_prediction_prob",
        ]
    )
    # When multiple Cmind exports contain the same ticker/date, keep the value from
    # the newest file in the folder. Forecast-quarter labels are metadata only.
    cmind = (
        cmind.sort_values(["ticker", "cmind_prediction_date", "cmind_source_rank"])
        .drop_duplicates(["ticker", "cmind_prediction_date"], keep="last")
    )
    return cmind.sort_values(
        ["ticker", "cmind_prediction_date"]
    ).reset_index(drop=True)


def load_peer_group() -> pd.DataFrame:
    peer_group = pd.read_csv(PEER_GROUP_PATH).rename(
        columns={
            "TIC": "ticker",
            "MarketSize": "market_size",
            "Sector": "sector",
            "Industry": "industry",
        }
    )
    required_columns = ["ticker", "market_size", "sector", "industry"]
    missing_columns = [column for column in required_columns if column not in peer_group.columns]
    if missing_columns:
        raise ValueError(f"Missing peer-group columns: {missing_columns}")

    peer_group = peer_group[required_columns].copy()
    peer_group["ticker"] = peer_group["ticker"].astype(str).str.upper().str.strip()
    duplicate_tickers = peer_group.loc[peer_group["ticker"].duplicated(), "ticker"].unique()
    if len(duplicate_tickers):
        sample = ", ".join(sorted(duplicate_tickers)[:10])
        raise ValueError(f"Peer-group ticker keys must be unique; duplicates include: {sample}")
    return peer_group


def build_events(history: pd.DataFrame, ground_truth: pd.DataFrame) -> pd.DataFrame:
    event_columns = ["ticker", "question", "event_slug", "series", "resolution_date", "polymarket_closed"]
    events = history[event_columns].drop_duplicates()
    events = events.merge(
        ground_truth,
        on=["ticker", "question", "resolution_date"],
        how="left",
        validate="many_to_one",
    )
    events = events.sort_values(["resolution_dt", "ticker", "event_slug"]).reset_index(drop=True)
    return events


def filter_events_by_window(
    events: pd.DataFrame,
    history: pd.DataFrame,
    window_mode: str,
    trade_days_prior_to_resolution: int = DEFAULT_TRADE_DAYS_PRIOR_TO_RESOLUTION,
) -> pd.DataFrame:
    if window_mode == "resolution":
        return events[
            events["resolution_dt"].ge(WINDOW_START) & events["resolution_dt"].lt(WINDOW_END_EXCLUSIVE)
        ].copy()

    if window_mode == "entry":
        filtered = events.dropna(subset=["resolution_dt"]).copy()
        filtered["trade_entry_target_time_for_filter"] = filtered["resolution_dt"].apply(
            lambda resolution_dt: resolution_dt - pd.Timedelta(days=trade_days_prior_to_resolution)
        )
        return filtered[
            filtered["trade_entry_target_time_for_filter"].ge(WINDOW_START)
            & filtered["trade_entry_target_time_for_filter"].lt(WINDOW_END_EXCLUSIVE)
        ].drop(columns=["trade_entry_target_time_for_filter"])

    if window_mode == "open":
        active_event_slugs = set(
            history.loc[
                history["polymarket_datetime_utc"].ge(WINDOW_START)
                & history["polymarket_datetime_utc"].lt(WINDOW_END_EXCLUSIVE),
                "event_slug",
            ]
        )
        return events[events["event_slug"].isin(active_event_slugs)].copy()

    raise ValueError(f"Unsupported window_mode: {window_mode}")


def latest_polymarket_observation(history_by_event: dict[str, pd.DataFrame], event_slug: str, entry_target: pd.Timestamp):
    history = history_by_event.get(event_slug)
    if history is None:
        return None
    eligible = history[history["polymarket_datetime_utc"].le(entry_target)]
    if eligible.empty:
        return None
    return eligible.iloc[-1]


def latest_cmind_prediction(
    cmind_by_ticker: dict[str, pd.DataFrame],
    ticker: str,
    entry_target: pd.Timestamp,
):
    cmind = cmind_by_ticker.get(ticker)
    if cmind is None:
        return None
    entry_date = entry_target.tz_convert("UTC").tz_localize(None).normalize()
    eligible = cmind[cmind["cmind_prediction_date"].le(entry_date)]
    if eligible.empty:
        return None
    return eligible.iloc[-1]


def run_mock_trade(
    cutoff_probability: float,
    trade_days_prior_to_resolution: int,
    dollar_amount_per_trade: float,
    output_path: Path,
    skipped_path: Path,
    cmind_path: Path | None = None,
    window_mode: str = "resolution",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    cmind_sources = [cmind_path] if cmind_path is not None else cmind_paths()
    history = load_polymarket_history()
    ground_truth = load_ground_truth()
    cmind = load_cmind(cmind_sources)
    peer_group = load_peer_group()
    events = filter_events_by_window(
        build_events(history, ground_truth),
        history,
        window_mode,
        trade_days_prior_to_resolution,
    )

    history_by_event = {
        event_slug: event_history.sort_values("polymarket_datetime_utc").reset_index(drop=True)
        for event_slug, event_history in history.groupby("event_slug")
    }
    cmind_by_ticker = {
        key: frame.sort_values("cmind_prediction_date").reset_index(drop=True)
        for key, frame in cmind.groupby("ticker")
    }

    trades: list[dict] = []
    skipped: list[dict] = []

    for event in events.itertuples(index=False):
        if pd.isna(event.resolution_dt):
            skipped.append({"ticker": event.ticker, "event_slug": event.event_slug, "reason": "missing_resolution_date"})
            continue
        if pd.isna(event.beat):
            skipped.append({"ticker": event.ticker, "event_slug": event.event_slug, "reason": "missing_final_outcome"})
            continue

        entry_target = event.resolution_dt - pd.Timedelta(days=trade_days_prior_to_resolution)

        polymarket_observation = latest_polymarket_observation(history_by_event, event.event_slug, entry_target)
        if polymarket_observation is None:
            skipped.append(
                {
                    "ticker": event.ticker,
                    "event_slug": event.event_slug,
                    "resolution_date": event.resolution_date,
                    "trade_entry_target_time": entry_target,
                    "reason": "no_prior_polymarket_observation",
                }
            )
            continue

        cmind_prediction = latest_cmind_prediction(
            cmind_by_ticker,
            event.ticker,
            entry_target,
        )
        if cmind_prediction is None:
            skipped.append(
                {
                    "ticker": event.ticker,
                    "event_slug": event.event_slug,
                    "resolution_date": event.resolution_date,
                    "trade_entry_target_time": entry_target,
                    "reason": "no_prior_cmind_prediction",
                }
            )
            continue

        yes_price = float(polymarket_observation.polymarket_yes_prob)
        cmind_prob = float(cmind_prediction.cmind_prediction_prob)
        trade_side = "YES" if cmind_prob >= cutoff_probability else "NO"
        trade_price = yes_price if trade_side == "YES" else 1 - yes_price
        if trade_price <= 0:
            skipped.append(
                {
                    "ticker": event.ticker,
                    "event_slug": event.event_slug,
                    "resolution_date": event.resolution_date,
                    "trade_entry_target_time": entry_target,
                    "polymarket_yes_prob": yes_price,
                    "trade_side": trade_side,
                    "reason": "invalid_trade_price",
                }
            )
            continue

        shares = dollar_amount_per_trade / trade_price
        beat = float(event.beat)
        trade_wins = (trade_side == "YES" and beat == 1.0) or (trade_side == "NO" and beat == 0.0)
        payout = shares if trade_wins else 0.0
        profit = payout - dollar_amount_per_trade
        return_of_investment = profit / dollar_amount_per_trade * 100

        trades.append(
            {
                "ticker": event.ticker,
                "question": event.question,
                "event_slug": event.event_slug,
                "series": event.series,
                "trade_side": trade_side,
                "trade_entry_target_time": entry_target,
                "trade_entry_time": polymarket_observation.polymarket_datetime_utc,
                "resolution_date": event.resolution_date,
                "cmind_forecast_period_year": cmind_prediction.cmind_forecast_period_year,
                "cmind_forecast_period": cmind_prediction.cmind_forecast_period,
                "cmind_prediction_date": cmind_prediction.cmind_prediction_date.date(),
                "cmind_source_file": cmind_prediction.cmind_source_file,
                "polymarket_yes_prob": yes_price,
                "trade_price": trade_price,
                "cost": dollar_amount_per_trade,
                "cmind_investment_dollar_amount": dollar_amount_per_trade,
                "cmind_investment_shares": shares,
                "cmind_prediction_prob": cmind_prob,
                "cutoff_probability": cutoff_probability,
                "beat": beat,
                "payout": payout,
                "profit": profit,
                "return_of_investment": return_of_investment,
            }
        )

    trades_df = pd.DataFrame(trades).sort_values(["trade_entry_target_time", "ticker"]).reset_index(drop=True)
    trades_df = trades_df.merge(peer_group, on="ticker", how="left", validate="many_to_one")
    profile_columns = ["market_size", "sector", "industry"]
    trades_df = trades_df[["ticker", *profile_columns, *[column for column in trades_df if column not in {"ticker", *profile_columns}]]]
    skipped_df = pd.DataFrame(skipped)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    trades_df.to_csv(output_path, index=False)
    skipped_df.to_csv(skipped_path, index=False)

    total_cost = trades_df["cost"].sum() if not trades_df.empty else 0.0
    total_profit = trades_df["profit"].sum() if not trades_df.empty else 0.0
    portfolio_roi = total_profit / total_cost * 100 if total_cost else 0.0
    print("Cmind sources:")
    for path in cmind_sources:
        print(f"- {path}")
    print(f"Window mode: {window_mode}")
    print(f"Trades written: {len(trades_df):,}")
    matched_profiles = trades_df["market_size"].notna().sum() if not trades_df.empty else 0
    print(f"Peer-group profiles matched: {matched_profiles:,} / {len(trades_df):,}")
    print(f"Skipped events: {len(skipped_df):,}")
    print(f"Total cost: ${total_cost:,.2f}")
    print(f"Total profit: ${total_profit:,.2f}")
    print(f"Portfolio ROI: {portfolio_roi:,.2f}%")
    if not trades_df.empty:
        print(f"YES trades: {(trades_df['trade_side'] == 'YES').sum():,}")
        print(f"NO trades: {(trades_df['trade_side'] == 'NO').sum():,}")
    print(f"Wrote trades: {output_path}")
    print(f"Wrote skipped diagnostics: {skipped_path}")
    return trades_df, skipped_df


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a simple Cmind mock-trade strategy.")
    parser.add_argument("--cutoff-probability", type=float, default=0.5)
    parser.add_argument(
        "--trade-days-prior-to-resolution",
        type=int,
        default=DEFAULT_TRADE_DAYS_PRIOR_TO_RESOLUTION,
    )
    parser.add_argument("--dollar-amount-per-trade", type=float, default=200.0)
    parser.add_argument("--output-path", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--skipped-path", type=Path, default=DEFAULT_SKIPPED_PATH)
    parser.add_argument("--cmind-path", type=Path, default=None)
    parser.add_argument(
        "--window-mode",
        choices=["resolution", "entry", "open"],
        default="resolution",
        help=(
            "Candidate universe: resolution = resolution_date in Jan-Mar 2026; "
            "entry = configured calendar-day entry target in Jan-Mar 2026; "
            "open = any Polymarket observation in Jan-Mar 2026."
        ),
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run_mock_trade(
        cutoff_probability=args.cutoff_probability,
        trade_days_prior_to_resolution=args.trade_days_prior_to_resolution,
        dollar_amount_per_trade=args.dollar_amount_per_trade,
        output_path=args.output_path,
        skipped_path=args.skipped_path,
        cmind_path=args.cmind_path,
        window_mode=args.window_mode,
    )


if __name__ == "__main__":
    main()
