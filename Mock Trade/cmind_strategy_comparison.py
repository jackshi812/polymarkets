"""Compare baseline, divergence, and agreement rules on identical mock trades."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


DATA_DIR = Path(__file__).resolve().parent / "Data"
INPUT_PATH = DATA_DIR / "archive" / "trade_results.csv"
OUTPUT_PATH = DATA_DIR / "trade_strategies.csv"

DIVERGENCE_THRESHOLD = 0.20
AGREEMENT_THRESHOLD = 0.05


def strategy_side(frame: pd.DataFrame, strategy: str) -> pd.Series:
    cmind_above_half = frame["cmind_prediction_prob"].gt(0.50)
    cmind_below_half = frame["cmind_prediction_prob"].lt(0.50)
    probability_gap = frame["cmind_prediction_prob"].sub(frame["polymarket_yes_prob"]).abs()

    if strategy == "Current":
        conditions = [cmind_above_half, cmind_below_half]
    elif strategy == "Divergence 20pp":
        gap_qualifies = probability_gap.gt(DIVERGENCE_THRESHOLD)
        conditions = [
            cmind_above_half & gap_qualifies,
            cmind_below_half & gap_qualifies,
        ]
    elif strategy == "Agreement 5pp":
        gap_qualifies = probability_gap.lt(AGREEMENT_THRESHOLD)
        conditions = [
            cmind_above_half & gap_qualifies,
            cmind_below_half & gap_qualifies,
        ]
    else:
        raise ValueError(f"Unsupported strategy: {strategy}")

    return pd.Series(
        np.select(conditions, ["YES", "NO"], default="REFRAIN"),
        index=frame.index,
    )


def simulate_strategy(source: pd.DataFrame, strategy: str) -> pd.DataFrame:
    result = source.copy()
    result["strategy"] = strategy
    result["probability_gap"] = (
        result["cmind_prediction_prob"] - result["polymarket_yes_prob"]
    ).abs()
    result["trade_side"] = strategy_side(result, strategy)
    result = result[result["trade_side"].ne("REFRAIN")].copy()
    result["trade_price"] = np.where(
        result["trade_side"].eq("YES"),
        result["polymarket_yes_prob"],
        1 - result["polymarket_yes_prob"],
    )
    result["cmind_investment_shares"] = (
        result["cmind_investment_dollar_amount"] / result["trade_price"]
    )
    result["trade_wins"] = (
        (result["trade_side"].eq("YES") & result["beat"].eq(1))
        | (result["trade_side"].eq("NO") & result["beat"].eq(0))
    )
    result["payout"] = np.where(
        result["trade_wins"],
        result["cmind_investment_shares"],
        0.0,
    )
    result["profit"] = result["payout"] - result["cost"]
    result["return_of_investment"] = result["profit"] / result["cost"] * 100
    return result


def main() -> None:
    source = pd.read_csv(INPUT_PATH)
    strategies = ["Current", "Divergence 20pp", "Agreement 5pp"]
    comparison = pd.concat(
        [simulate_strategy(source, strategy) for strategy in strategies],
        ignore_index=True,
    )

    priority_columns = [
        "strategy",
        "ticker",
        "market_size",
        "sector",
        "industry",
        "trade_side",
        "probability_gap",
    ]
    comparison = comparison[
        [*priority_columns, *[column for column in comparison if column not in priority_columns]]
    ]
    comparison.to_csv(OUTPUT_PATH, index=False)

    summary = (
        comparison.groupby("strategy", as_index=False)
        .agg(
            trades=("ticker", "size"),
            yes_trades=("trade_side", lambda values: values.eq("YES").sum()),
            no_trades=("trade_side", lambda values: values.eq("NO").sum()),
            wins=("trade_wins", "sum"),
            cost=("cost", "sum"),
            payout=("payout", "sum"),
            profit=("profit", "sum"),
        )
    )
    summary["candidate_events"] = len(source)
    summary["refrained"] = summary["candidate_events"] - summary["trades"]
    summary["portfolio_roi"] = summary["profit"] / summary["cost"] * 100
    summary["win_rate"] = summary["wins"] / summary["trades"] * 100
    print(summary.to_string(index=False))
    print(f"Wrote comparison: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
