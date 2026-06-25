"""Grid-search long-YES / long-NO mock trading strategies.

The search uses raw Polymarket history, Cmind probabilities, and final outcomes.
It keeps stake size fixed at $200 per trade so total profit comparisons are not
distorted by position-sizing assumptions.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable


DATA_DIR = Path(__file__).resolve().parent / "Data"
OUTPUT_ROOT = Path(__file__).resolve().parent / "outputs"

DOLLAR_AMOUNT_PER_TRADE = 200.0
ENTRY_DAYS = [1, 2, 3, 5, 7, 10, 14, 21]
LOOKBACK_DAYS = [3, 7, 14]


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_date(value: str) -> date | None:
    if not value:
        return None
    return datetime.fromisoformat(value.strip()).date()


def normalized_ticker(row: dict[str, str]) -> str:
    match = re.search(r"\(([^)]+)\)", str(row.get("question", "")))
    ticker = match.group(1) if match else row.get("ticker", "")
    return str(ticker).upper().strip()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def latest_before(rows: list[dict[str, Any]], key: str, target: Any) -> dict[str, Any] | None:
    selected = None
    for row in rows:
        if row[key] <= target:
            selected = row
        else:
            break
    return selected


def load_ground_truth(start: datetime, end_exclusive: datetime) -> dict[tuple[str, str, str], dict[str, Any]]:
    output = {}
    for row in read_csv(DATA_DIR / "support" / "ground_truth.csv"):
        resolution_dt = parse_dt(row["resolution_date"])
        beat = row.get("beat", "")
        if resolution_dt is None or not (start <= resolution_dt < end_exclusive) or beat == "":
            continue
        output[(normalized_ticker(row), row["question"], row["resolution_date"])] = {
            "resolution_dt": resolution_dt,
            "ground_truth_closed": row.get("closed", ""),
            "beat": float(beat),
        }
    return output


def load_polymarket() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    rows: list[dict[str, Any]] = []
    for row in read_csv(DATA_DIR / "polymarket.csv"):
        dt_utc = parse_dt(row["datetime_utc"])
        yes_prob = float(row["yes_prob"]) if row.get("yes_prob", "") != "" else None
        if dt_utc is None or yes_prob is None:
            continue
        rows.append(
            {
                "ticker": normalized_ticker(row),
                "question": row["question"],
                "event_slug": row["event_slug"],
                "series": row.get("series", ""),
                "resolution_date": row["resolution_date"],
                "polymarket_closed": row.get("closed", ""),
                "polymarket_datetime_utc": dt_utc,
                "polymarket_yes_prob": yes_prob,
            }
        )

    by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_event[row["event_slug"]].append(row)
    for event_rows in by_event.values():
        event_rows.sort(key=lambda item: item["polymarket_datetime_utc"])
    return rows, by_event


def load_cmind() -> dict[str, list[dict[str, Any]]]:
    by_key: dict[tuple[str, date], dict[str, Any]] = {}
    for row in read_csv(DATA_DIR / "cmind.csv"):
        ticker = row["Ticker"].upper().strip()
        prediction_date = parse_date(row["Prediction Date"])
        probability = row.get("Prediction Probability", "")
        if not ticker or prediction_date is None or probability == "":
            continue
        by_key[(ticker, prediction_date)] = {
            "ticker": ticker,
            "cmind_forecast_period_year": int(float(row["Forecast Period_Year"])),
            "cmind_forecast_period": row["Forecast Period"].upper().strip(),
            "cmind_prediction_date": prediction_date,
            "cmind_prediction_prob": float(probability),
        }

    by_ticker: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in by_key.values():
        by_ticker[row["ticker"]].append(row)
    for ticker_rows in by_ticker.values():
        ticker_rows.sort(key=lambda item: item["cmind_prediction_date"])
    return by_ticker


def load_peer_group() -> dict[str, dict[str, str]]:
    output = {}
    for row in read_csv(DATA_DIR / "support" / "cmind_peers.csv"):
        ticker = row["TIC"].upper().strip()
        output[ticker] = {
            "market_size": row.get("MarketSize", ""),
            "sector": row.get("Sector", ""),
            "industry": row.get("Industry", ""),
        }
    return output


def build_events(
    history_rows: list[dict[str, Any]],
    ground_truth: dict[tuple[str, str, str], dict[str, Any]],
) -> list[dict[str, Any]]:
    seen = set()
    events = []
    for row in history_rows:
        event_key = (
            row["ticker"],
            row["question"],
            row["event_slug"],
            row["series"],
            row["resolution_date"],
            row["polymarket_closed"],
        )
        if event_key in seen:
            continue
        seen.add(event_key)
        truth = ground_truth.get((row["ticker"], row["question"], row["resolution_date"]))
        if truth is None:
            continue
        event = dict(row)
        event.update(truth)
        events.append(event)
    events.sort(key=lambda item: (item["resolution_dt"], item["ticker"], item["event_slug"]))
    return events


def simulate_side(candidate: dict[str, Any], side: str) -> dict[str, Any] | None:
    yes_price = candidate["polymarket_yes_prob"]
    price = yes_price if side == "YES" else 1 - yes_price
    if price <= 0:
        return None
    beat = candidate["beat"]
    shares = DOLLAR_AMOUNT_PER_TRADE / price
    wins = (side == "YES" and beat == 1.0) or (side == "NO" and beat == 0.0)
    payout = shares if wins else 0.0
    profit = payout - DOLLAR_AMOUNT_PER_TRADE
    return {
        "trade_side": side,
        "trade_price": price,
        "shares": shares,
        "payout": payout,
        "profit": profit,
        "return_of_investment": profit / DOLLAR_AMOUNT_PER_TRADE * 100,
        "trade_wins": wins,
    }


def expected_roi(candidate: dict[str, Any], side: str) -> float:
    yes_price = candidate["polymarket_yes_prob"]
    cmind = candidate["cmind_prediction_prob"]
    if side == "YES":
        if yes_price <= 0:
            return -math.inf
        return cmind / yes_price - 1
    no_price = 1 - yes_price
    if no_price <= 0:
        return -math.inf
    return (1 - cmind) / no_price - 1


def build_candidates(
    start: datetime,
    end_exclusive: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ground_truth = load_ground_truth(start, end_exclusive)
    history_rows, history_by_event = load_polymarket()
    cmind_by_ticker = load_cmind()
    peer_group = load_peer_group()
    events = build_events(history_rows, ground_truth)
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for event in events:
        for entry_days in ENTRY_DAYS:
            entry_target = event["resolution_dt"] - timedelta(days=entry_days)
            polymarket_observation = latest_before(
                history_by_event.get(event["event_slug"], []),
                "polymarket_datetime_utc",
                entry_target,
            )
            if polymarket_observation is None:
                skipped.append(
                    {
                        "entry_days": entry_days,
                        "ticker": event["ticker"],
                        "event_slug": event["event_slug"],
                        "reason": "no_prior_polymarket_observation",
                    }
                )
                continue

            cmind_prediction = latest_before(
                cmind_by_ticker.get(event["ticker"], []),
                "cmind_prediction_date",
                entry_target.date(),
            )
            if cmind_prediction is None:
                skipped.append(
                    {
                        "entry_days": entry_days,
                        "ticker": event["ticker"],
                        "event_slug": event["event_slug"],
                        "reason": "no_prior_cmind_prediction",
                    }
                )
                continue

            profile = peer_group.get(event["ticker"], {})
            yes_price = float(polymarket_observation["polymarket_yes_prob"])
            cmind_prob = float(cmind_prediction["cmind_prediction_prob"])
            edge = cmind_prob - yes_price
            candidate: dict[str, Any] = {
                "entry_days": entry_days,
                "ticker": event["ticker"],
                "market_size": profile.get("market_size", ""),
                "sector": profile.get("sector", ""),
                "industry": profile.get("industry", ""),
                "question": event["question"],
                "event_slug": event["event_slug"],
                "series": event["series"],
                "resolution_date": event["resolution_date"],
                "resolution_dt": event["resolution_dt"],
                "trade_entry_target_time": entry_target,
                "trade_entry_time": polymarket_observation["polymarket_datetime_utc"],
                "cmind_forecast_period_year": cmind_prediction["cmind_forecast_period_year"],
                "cmind_forecast_period": cmind_prediction["cmind_forecast_period"],
                "cmind_prediction_date": cmind_prediction["cmind_prediction_date"],
                "polymarket_yes_prob": yes_price,
                "cmind_prediction_prob": cmind_prob,
                "edge": edge,
                "abs_edge": abs(edge),
                "beat": float(event["beat"]),
            }
            for lookback_days in LOOKBACK_DAYS:
                prior = latest_before(
                    history_by_event.get(event["event_slug"], []),
                    "polymarket_datetime_utc",
                    entry_target - timedelta(days=lookback_days),
                )
                candidate[f"momentum_{lookback_days}d"] = (
                    yes_price - float(prior["polymarket_yes_prob"]) if prior is not None else None
                )
            candidates.append(candidate)

    return candidates, skipped


@dataclass(frozen=True)
class Strategy:
    family: str
    params: dict[str, Any]

    @property
    def name(self) -> str:
        return f"{self.family}:{json.dumps(self.params, sort_keys=True, separators=(',', ':'))}"


def frange(values: Iterable[float]) -> list[float]:
    return [round(value, 6) for value in values]


def generate_strategies() -> list[Strategy]:
    strategies: list[Strategy] = []
    edge_thresholds = frange([0, 0.02, 0.05, 0.075, 0.1, 0.125, 0.15, 0.175, 0.2, 0.25, 0.3, 0.35, 0.4])
    ev_thresholds = frange([0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.75, 1.0, 1.5])
    cmind_thresholds = frange([0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7])
    high_thresholds = frange([0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9])
    low_thresholds = frange([0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45])
    market_sizes = ["ALL", "Large", "Med", "Small"]

    for entry_days in ENTRY_DAYS:
        for cutoff in cmind_thresholds:
            strategies.append(Strategy("cmind_cutoff_always_trade", {"entry_days": entry_days, "cutoff": cutoff}))

        for yes_min in frange([0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9]):
            for no_max in frange([0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5]):
                if no_max < yes_min:
                    strategies.append(
                        Strategy("cmind_two_sided_band", {"entry_days": entry_days, "yes_min": yes_min, "no_max": no_max})
                    )

        for edge in edge_thresholds:
            strategies.append(Strategy("edge_symmetric", {"entry_days": entry_days, "min_abs_edge": edge}))
            strategies.append(Strategy("long_yes_edge_only", {"entry_days": entry_days, "min_edge": edge}))
            strategies.append(Strategy("long_no_edge_only", {"entry_days": entry_days, "min_edge": edge}))

        for yes_edge in frange([0.02, 0.05, 0.075, 0.1, 0.125, 0.15, 0.2, 0.25, 0.3]):
            for no_edge in frange([0.02, 0.05, 0.075, 0.1, 0.125, 0.15, 0.2, 0.25, 0.3]):
                strategies.append(
                    Strategy(
                        "edge_asymmetric",
                        {"entry_days": entry_days, "yes_edge": yes_edge, "no_edge": no_edge},
                    )
                )

        for min_ev in ev_thresholds:
            strategies.append(Strategy("best_expected_roi", {"entry_days": entry_days, "min_ev": min_ev}))
            strategies.append(Strategy("yes_expected_roi_only", {"entry_days": entry_days, "min_ev": min_ev}))
            strategies.append(Strategy("no_expected_roi_only", {"entry_days": entry_days, "min_ev": min_ev}))

        for min_ev in frange([0.05, 0.1, 0.2, 0.3, 0.5, 1.0]):
            for max_price in frange([0.25, 0.4, 0.5, 0.65, 0.8, 0.95]):
                for min_abs_edge in frange([0, 0.05, 0.1, 0.15]):
                    strategies.append(
                        Strategy(
                            "best_expected_roi_price_capped",
                            {
                                "entry_days": entry_days,
                                "min_ev": min_ev,
                                "max_price": max_price,
                                "min_abs_edge": min_abs_edge,
                            },
                        )
                    )

        for agreement in frange([0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2]):
            strategies.append(Strategy("cmind_market_agreement", {"entry_days": entry_days, "max_abs_edge": agreement}))

        for high in high_thresholds:
            for low in low_thresholds:
                if low < high:
                    strategies.append(
                        Strategy("market_extreme_reversion", {"entry_days": entry_days, "low": low, "high": high})
                    )

        for high in frange([0.6, 0.7, 0.8, 0.9]):
            for low in frange([0.1, 0.2, 0.3, 0.4]):
                if low >= high:
                    continue
                for yes_min in frange([0.5, 0.6, 0.7]):
                    for no_max in frange([0.3, 0.4, 0.5]):
                        strategies.append(
                            Strategy(
                                "market_extreme_cmind_confirm",
                                {
                                    "entry_days": entry_days,
                                    "low": low,
                                    "high": high,
                                    "yes_min": yes_min,
                                    "no_max": no_max,
                                },
                            )
                        )

        for lookback_days in LOOKBACK_DAYS:
            for min_momentum in frange([0.03, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3]):
                strategies.append(
                    Strategy(
                        "market_momentum_follow",
                        {"entry_days": entry_days, "lookback_days": lookback_days, "min_momentum": min_momentum},
                    )
                )
                strategies.append(
                    Strategy(
                        "market_momentum_revert",
                        {"entry_days": entry_days, "lookback_days": lookback_days, "min_momentum": min_momentum},
                    )
                )
                strategies.append(
                    Strategy(
                        "market_momentum_follow_cmind_confirm",
                        {"entry_days": entry_days, "lookback_days": lookback_days, "min_momentum": min_momentum},
                    )
                )

        for min_abs_edge in frange([0.05, 0.1, 0.15, 0.2]):
            for lookback_days in LOOKBACK_DAYS:
                for min_momentum in frange([0.03, 0.05, 0.075, 0.1, 0.15]):
                    strategies.append(
                        Strategy(
                            "edge_momentum_confirm",
                            {
                                "entry_days": entry_days,
                                "min_abs_edge": min_abs_edge,
                                "lookback_days": lookback_days,
                                "min_momentum": min_momentum,
                            },
                        )
                    )

        # Optional market-size filters for the cleanest families. These are
        # intentionally limited to avoid an unreadable explosion of variants.
        for market_size in market_sizes:
            if market_size == "ALL":
                continue
            for min_ev in frange([0.1, 0.2, 0.3, 0.5]):
                strategies.append(
                    Strategy(
                        "best_expected_roi_market_size",
                        {"entry_days": entry_days, "market_size": market_size, "min_ev": min_ev},
                    )
                )
            for edge in frange([0.05, 0.1, 0.15, 0.2]):
                strategies.append(
                    Strategy(
                        "edge_symmetric_market_size",
                        {"entry_days": entry_days, "market_size": market_size, "min_abs_edge": edge},
                    )
                )

    return strategies


def choose_side(strategy: Strategy, candidate: dict[str, Any]) -> str | None:
    params = strategy.params
    if candidate["entry_days"] != params["entry_days"]:
        return None
    if params.get("market_size") not in (None, "ALL") and candidate["market_size"] != params["market_size"]:
        return None

    family = strategy.family
    cmind = candidate["cmind_prediction_prob"]
    yes_price = candidate["polymarket_yes_prob"]
    no_price = 1 - yes_price
    edge = candidate["edge"]
    abs_edge = candidate["abs_edge"]
    yes_ev = expected_roi(candidate, "YES")
    no_ev = expected_roi(candidate, "NO")

    if family == "cmind_cutoff_always_trade":
        return "YES" if cmind >= params["cutoff"] else "NO"

    if family == "cmind_two_sided_band":
        if cmind >= params["yes_min"]:
            return "YES"
        if cmind <= params["no_max"]:
            return "NO"
        return None

    if family in {"edge_symmetric", "edge_symmetric_market_size"}:
        if edge >= params["min_abs_edge"]:
            return "YES"
        if edge <= -params["min_abs_edge"]:
            return "NO"
        return None

    if family == "long_yes_edge_only":
        return "YES" if edge >= params["min_edge"] else None

    if family == "long_no_edge_only":
        return "NO" if edge <= -params["min_edge"] else None

    if family == "edge_asymmetric":
        if edge >= params["yes_edge"]:
            return "YES"
        if edge <= -params["no_edge"]:
            return "NO"
        return None

    if family in {"best_expected_roi", "best_expected_roi_market_size"}:
        if yes_ev >= no_ev and yes_ev >= params["min_ev"]:
            return "YES"
        if no_ev > yes_ev and no_ev >= params["min_ev"]:
            return "NO"
        return None

    if family == "yes_expected_roi_only":
        return "YES" if yes_ev >= params["min_ev"] else None

    if family == "no_expected_roi_only":
        return "NO" if no_ev >= params["min_ev"] else None

    if family == "best_expected_roi_price_capped":
        if abs_edge < params["min_abs_edge"]:
            return None
        side = "YES" if yes_ev >= no_ev else "NO"
        side_price = yes_price if side == "YES" else no_price
        side_ev = yes_ev if side == "YES" else no_ev
        return side if side_ev >= params["min_ev"] and side_price <= params["max_price"] else None

    if family == "cmind_market_agreement":
        if abs_edge > params["max_abs_edge"]:
            return None
        if cmind >= 0.5 and yes_price >= 0.5:
            return "YES"
        if cmind < 0.5 and yes_price < 0.5:
            return "NO"
        return None

    if family == "market_extreme_reversion":
        if yes_price <= params["low"]:
            return "YES"
        if yes_price >= params["high"]:
            return "NO"
        return None

    if family == "market_extreme_cmind_confirm":
        if yes_price <= params["low"] and cmind >= params["yes_min"]:
            return "YES"
        if yes_price >= params["high"] and cmind <= params["no_max"]:
            return "NO"
        return None

    if family.startswith("market_momentum") or family == "edge_momentum_confirm":
        momentum = candidate.get(f"momentum_{params['lookback_days']}d")
        if momentum is None:
            return None

        if family == "market_momentum_follow":
            if momentum >= params["min_momentum"]:
                return "YES"
            if momentum <= -params["min_momentum"]:
                return "NO"
            return None

        if family == "market_momentum_revert":
            if momentum >= params["min_momentum"]:
                return "NO"
            if momentum <= -params["min_momentum"]:
                return "YES"
            return None

        if family == "market_momentum_follow_cmind_confirm":
            if momentum >= params["min_momentum"] and cmind >= 0.5:
                return "YES"
            if momentum <= -params["min_momentum"] and cmind < 0.5:
                return "NO"
            return None

        if family == "edge_momentum_confirm":
            if edge >= params["min_abs_edge"] and momentum >= params["min_momentum"]:
                return "YES"
            if edge <= -params["min_abs_edge"] and momentum <= -params["min_momentum"]:
                return "NO"
            return None

    raise ValueError(f"Unsupported strategy family: {family}")


def summarize_strategy(strategy: Strategy, candidates: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    trades: list[dict[str, Any]] = []
    for candidate in candidates:
        side = choose_side(strategy, candidate)
        if side is None:
            continue
        result = simulate_side(candidate, side)
        if result is None:
            continue
        trades.append({**candidate, **result})

    total_cost = sum(trade["trade_price"] * trade["shares"] for trade in trades)
    payout = sum(trade["payout"] for trade in trades)
    profit = sum(trade["profit"] for trade in trades)
    wins = sum(1 for trade in trades if trade["trade_wins"])
    yes_trades = sum(1 for trade in trades if trade["trade_side"] == "YES")
    no_trades = len(trades) - yes_trades
    roi = profit / total_cost * 100 if total_cost else 0.0
    win_rate = wins / len(trades) * 100 if trades else 0.0
    avg_profit = profit / len(trades) if trades else 0.0
    summary = {
        "strategy_name": strategy.name,
        "family": strategy.family,
        "params_json": json.dumps(strategy.params, sort_keys=True),
        "trades": len(trades),
        "yes_trades": yes_trades,
        "no_trades": no_trades,
        "wins": wins,
        "win_rate": win_rate,
        "total_cost": total_cost,
        "payout": payout,
        "total_profit": profit,
        "portfolio_roi": roi,
        "avg_profit_per_trade": avg_profit,
    }
    return summary, trades


def fmt_dt(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00:00")


def write_dicts(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def main() -> None:
    parser = argparse.ArgumentParser(description="Grid-search long-YES / long-NO strategies.")
    parser.add_argument("--start", default="2026-04-01", help="Inclusive resolution start date, YYYY-MM-DD.")
    parser.add_argument("--end", default="2026-06-04", help="Exclusive resolution end date, YYYY-MM-DD.")
    parser.add_argument("--min-trades", type=int, default=20, help="Main leaderboard minimum trade count.")
    args = parser.parse_args()

    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    end_exclusive = datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc)
    output_dir = OUTPUT_ROOT / f"grid_search_{args.start}_to_{args.end}_exclusive"
    output_dir.mkdir(parents=True, exist_ok=True)

    candidates, skipped = build_candidates(start, end_exclusive)
    strategies = generate_strategies()
    summaries: list[dict[str, Any]] = []
    trades_by_name: dict[str, list[dict[str, Any]]] = {}

    for strategy in strategies:
        summary, trades = summarize_strategy(strategy, candidates)
        if summary["trades"]:
            summaries.append(summary)
            trades_by_name[summary["strategy_name"]] = trades

    summaries.sort(key=lambda row: (row["total_profit"], row["portfolio_roi"], row["trades"]), reverse=True)
    robust = [row for row in summaries if row["trades"] >= args.min_trades]
    robust.sort(key=lambda row: (row["total_profit"], row["portfolio_roi"], row["trades"]), reverse=True)

    summary_fields = [
        "strategy_name",
        "family",
        "params_json",
        "trades",
        "yes_trades",
        "no_trades",
        "wins",
        "win_rate",
        "total_cost",
        "payout",
        "total_profit",
        "portfolio_roi",
        "avg_profit_per_trade",
    ]
    write_dicts(output_dir / "strategy_grid_summary_all.csv", summaries, summary_fields)
    write_dicts(output_dir / "strategy_grid_summary_min20.csv", robust, summary_fields)

    top = robust[0] if robust else summaries[0]
    top_trades = trades_by_name[top["strategy_name"]]
    trade_fields = [
        "entry_days",
        "ticker",
        "market_size",
        "sector",
        "industry",
        "trade_side",
        "edge",
        "abs_edge",
        "polymarket_yes_prob",
        "cmind_prediction_prob",
        "trade_price",
        "shares",
        "beat",
        "payout",
        "profit",
        "return_of_investment",
        "trade_wins",
        "trade_entry_target_time",
        "trade_entry_time",
        "resolution_date",
        "cmind_prediction_date",
        "event_slug",
        "question",
    ]
    serializable_trades = []
    for trade in top_trades:
        serializable = dict(trade)
        serializable["trade_entry_target_time"] = fmt_dt(trade["trade_entry_target_time"])
        serializable["trade_entry_time"] = fmt_dt(trade["trade_entry_time"])
        serializable["resolution_dt"] = fmt_dt(trade["resolution_dt"])
        serializable["cmind_prediction_date"] = trade["cmind_prediction_date"].isoformat()
        serializable_trades.append(serializable)
    write_dicts(output_dir / "top_strategy_trades.csv", serializable_trades, trade_fields)

    skipped_counts: dict[str, int] = defaultdict(int)
    for row in skipped:
        skipped_counts[row["reason"]] += 1
    notes = {
        "resolution_start_inclusive": args.start,
        "resolution_end_exclusive": args.end,
        "candidate_entry_days": ENTRY_DAYS,
        "fixed_dollars_per_trade": DOLLAR_AMOUNT_PER_TRADE,
        "candidate_observations": len(candidates),
        "skipped_candidate_observations": len(skipped),
        "skipped_reasons": dict(sorted(skipped_counts.items())),
        "strategies_tested_with_at_least_one_trade": len(summaries),
        "main_leaderboard_min_trades": args.min_trades,
        "best_min_trade_strategy": top,
    }
    (output_dir / "grid_search_notes.json").write_text(json.dumps(notes, indent=2), encoding="utf-8")

    print(f"Output directory: {output_dir}")
    print(f"Candidate observations: {len(candidates):,}")
    print(f"Skipped candidate observations: {len(skipped):,}")
    print(f"Strategies with trades: {len(summaries):,}")
    print(f"Main leaderboard min trades: {args.min_trades}")
    print("Best strategy:")
    for key in summary_fields:
        print(f"{key}: {top[key]}")


if __name__ == "__main__":
    main()
