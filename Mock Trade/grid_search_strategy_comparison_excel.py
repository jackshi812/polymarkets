"""Generate a Q1/Q2 strategy grid-search comparison workbook.

Each output row is one strategy variant. Strategies are evaluated against
Data/merged.csv using one midnight Polymarket observation per event and entry
day. Profit assumes a fixed $200 long-YES or long-NO position per trade.
"""

from __future__ import annotations

import csv
import math
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parent
MERGED_PATH = ROOT / "Data" / "merged.csv"
OUTPUT_DIR = ROOT / "outputs" / "strategy_grid_q1_q2"
CSV_OUTPUT = OUTPUT_DIR / "strategy_grid_q1_q2_comparison.csv"
XLSX_OUTPUT = OUTPUT_DIR / "strategy_grid_q1_q2_comparison.xlsx"

ENTRY_DAYS = [0, 3, 5, 7]
STAKE = 200.0
MIN_TOTAL_TRADES = 50

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
CORE_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DC_NS = "http://purl.org/dc/elements/1.1/"
DCTERMS_NS = "http://purl.org/dc/terms/"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"

for prefix, uri in [
    ("", MAIN_NS),
    ("r", REL_NS),
    ("cp", CORE_NS),
    ("dc", DC_NS),
    ("dcterms", DCTERMS_NS),
    ("xsi", XSI_NS),
]:
    ET.register_namespace(prefix, uri)


SUMMARY_COLUMNS = [
    "Rank",
    "Strategy name",
    "Strategy family",
    "Entry days before resolution",
    "Trade yes",
    "Trade no",
    "Cutoff_method_yes",
    "Cutoff_value_yes",
    "Cutoff_method_no",
    "Cutoff_value_no",
    "Weight_cmind",
    "Weight_polymarket",
    "Price_cap",
    "Total_trades",
    "Trades_Q1",
    "Trades_Q2",
    "Yes_trades",
    "No_trades",
    "Win_rate_total",
    "Win_rate_Q1",
    "Win_rate_Q2",
    "Total_cost",
    "Total_cost_Q1",
    "Total_cost_Q2",
    "Profit_total",
    "Profit_Q1",
    "Profit_Q2",
    "ROI_total",
    "ROI_Q1",
    "ROI_Q2",
    "Avg_profit_per_trade",
    "Requires_Cmind",
    "Notes",
]


def qname(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


def xml_bytes(root: ET.Element) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + ET.tostring(root, encoding="utf-8")


def parse_dt(value: str) -> datetime | None:
    if value is None or not str(value).strip():
        return None
    parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def quarter_from_resolution(value: datetime) -> str:
    quarter = (value.month - 1) // 3 + 1
    return f"Q{quarter}"


def fnum(value: str) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    return float(value)


def read_merged() -> list[dict[str, Any]]:
    rows = []
    with MERGED_PATH.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            resolution_dt = parse_dt(row["resolution_date"])
            observation_dt = parse_dt(row["polymarket_datetime_utc"])
            beat = fnum(row["beat"])
            market = fnum(row["polymarket_yes_prob"])
            cmind = fnum(row["cmind_probability"])
            if resolution_dt is None or observation_dt is None or market is None:
                continue
            rows.append(
                {
                    "ticker": row["ticker"],
                    "event_slug": row["event_slug"],
                    "question": row["question"],
                    "resolution_date": row["resolution_date"],
                    "resolution_dt": resolution_dt,
                    "observation_dt": observation_dt,
                    "prediction_date": row["prediction_date"],
                    "quarter": quarter_from_resolution(resolution_dt),
                    "beat": beat,
                    "market": market,
                    "cmind": cmind,
                }
            )
    return rows


def build_entry_candidates(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["quarter"] not in {"Q1", "Q2"}:
            continue
        if row["beat"] is None:
            continue
        by_event[row["event_slug"]].append(row)

    candidates = []
    skipped = []
    for event_slug, event_rows in by_event.items():
        event_rows.sort(key=lambda item: item["observation_dt"])
        base = event_rows[0]
        for entry_days in ENTRY_DAYS:
            target = base["resolution_dt"] - timedelta(days=entry_days)
            selected = None
            for row in event_rows:
                if row["observation_dt"] <= target:
                    selected = row
                else:
                    break
            if selected is None:
                skipped.append(
                    {
                        "event_slug": event_slug,
                        "ticker": base["ticker"],
                        "entry_days": entry_days,
                        "quarter": base["quarter"],
                        "reason": "no_midnight_observation_before_entry",
                    }
                )
                continue
            candidate = dict(selected)
            candidate["entry_days"] = entry_days
            candidate["edge"] = (
                candidate["cmind"] - candidate["market"] if candidate["cmind"] is not None else None
            )
            candidates.append(candidate)
    return candidates, skipped


@dataclass(frozen=True)
class Strategy:
    name: str
    family: str
    entry_days: int
    trade_yes_enabled: bool
    trade_no_enabled: bool
    cutoff_method_yes: str
    cutoff_value_yes: float | str
    cutoff_method_no: str
    cutoff_value_no: float | str
    weight_cmind: float | str = ""
    weight_polymarket: float | str = ""
    price_cap: float | str = ""
    requires_cmind: bool = True
    notes: str = ""


def generate_strategies() -> list[Strategy]:
    strategies: list[Strategy] = []
    cmind_yes = [0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9]
    cmind_no = [0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5]
    edge_values = [0.0, 0.02, 0.05, 0.075, 0.1, 0.125, 0.15, 0.2, 0.25, 0.3]
    ev_values = [0.0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0]
    price_caps = [1.0, 0.95, 0.8, 0.65, 0.5]
    weights = [0.0, 0.25, 0.5, 0.75, 1.0]
    market_lows = [0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5]
    market_highs = [0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9]

    for entry_days in ENTRY_DAYS:
        for yes_cutoff in cmind_yes:
            for no_cutoff in cmind_no:
                if no_cutoff < yes_cutoff:
                    strategies.append(
                        Strategy(
                            name=f"Cmind band E{entry_days} Y>={yes_cutoff:g} N<={no_cutoff:g}",
                            family="cmind_probability_band",
                            entry_days=entry_days,
                            trade_yes_enabled=True,
                            trade_no_enabled=True,
                            cutoff_method_yes="cmind_probability >= cutoff",
                            cutoff_value_yes=yes_cutoff,
                            cutoff_method_no="cmind_probability <= cutoff",
                            cutoff_value_no=no_cutoff,
                            weight_cmind=1.0,
                            weight_polymarket=0.0,
                            requires_cmind=True,
                        )
                    )

        for cutoff in cmind_yes:
            strategies.append(
                Strategy(
                    name=f"Cmind YES only E{entry_days} >= {cutoff:g}",
                    family="cmind_yes_only",
                    entry_days=entry_days,
                    trade_yes_enabled=True,
                    trade_no_enabled=False,
                    cutoff_method_yes="cmind_probability >= cutoff",
                    cutoff_value_yes=cutoff,
                    cutoff_method_no="no NO trades",
                    cutoff_value_no="",
                    weight_cmind=1.0,
                    weight_polymarket=0.0,
                    requires_cmind=True,
                )
            )
        for cutoff in cmind_no:
            strategies.append(
                Strategy(
                    name=f"Cmind NO only E{entry_days} <= {cutoff:g}",
                    family="cmind_no_only",
                    entry_days=entry_days,
                    trade_yes_enabled=False,
                    trade_no_enabled=True,
                    cutoff_method_yes="no YES trades",
                    cutoff_value_yes="",
                    cutoff_method_no="cmind_probability <= cutoff",
                    cutoff_value_no=cutoff,
                    weight_cmind=1.0,
                    weight_polymarket=0.0,
                    requires_cmind=True,
                )
            )

        for yes_edge in edge_values:
            for no_edge in edge_values:
                strategies.append(
                    Strategy(
                        name=f"Edge band E{entry_days} Y>={yes_edge:g} N<={-no_edge:g}",
                        family="cmind_minus_market_edge",
                        entry_days=entry_days,
                        trade_yes_enabled=True,
                        trade_no_enabled=True,
                        cutoff_method_yes="cmind_probability - polymarket_yes_prob >= cutoff",
                        cutoff_value_yes=yes_edge,
                        cutoff_method_no="cmind_probability - polymarket_yes_prob <= cutoff",
                        cutoff_value_no=-no_edge,
                        weight_cmind=1.0,
                        weight_polymarket=-1.0,
                        requires_cmind=True,
                    )
                )

        for w_cmind in weights:
            w_market = round(1.0 - w_cmind, 6)
            requires_cmind = w_cmind > 0
            for yes_cutoff in cmind_yes:
                for no_cutoff in cmind_no:
                    if no_cutoff < yes_cutoff:
                        strategies.append(
                            Strategy(
                                name=(
                                    f"Weighted score E{entry_days} "
                                    f"{w_cmind:g}C+{w_market:g}P Y>={yes_cutoff:g} N<={no_cutoff:g}"
                                ),
                                family="weighted_cmind_polymarket_score",
                                entry_days=entry_days,
                                trade_yes_enabled=True,
                                trade_no_enabled=True,
                                cutoff_method_yes=(
                                    f"{w_cmind:g}*cmind_probability + "
                                    f"{w_market:g}*polymarket_yes_prob >= cutoff"
                                ),
                                cutoff_value_yes=yes_cutoff,
                                cutoff_method_no=(
                                    f"{w_cmind:g}*cmind_probability + "
                                    f"{w_market:g}*polymarket_yes_prob <= cutoff"
                                ),
                                cutoff_value_no=no_cutoff,
                                weight_cmind=w_cmind,
                                weight_polymarket=w_market,
                                requires_cmind=requires_cmind,
                            )
                        )

        for min_ev in ev_values:
            for price_cap in price_caps:
                strategies.append(
                    Strategy(
                        name=f"Best expected ROI E{entry_days} EV>={min_ev:g} cap<={price_cap:g}",
                        family="best_expected_roi",
                        entry_days=entry_days,
                        trade_yes_enabled=True,
                        trade_no_enabled=True,
                        cutoff_method_yes="expected ROI for YES >= cutoff and >= NO expected ROI",
                        cutoff_value_yes=min_ev,
                        cutoff_method_no="expected ROI for NO >= cutoff and > YES expected ROI",
                        cutoff_value_no=min_ev,
                        price_cap=price_cap,
                        requires_cmind=True,
                        notes="Expected ROI uses Cmind as fair probability and Polymarket as price.",
                    )
                )

        for low in market_lows:
            for high in market_highs:
                if low < high:
                    strategies.append(
                        Strategy(
                            name=f"Market contrarian E{entry_days} YES<={low:g} NO>={high:g}",
                            family="polymarket_contrarian",
                            entry_days=entry_days,
                            trade_yes_enabled=True,
                            trade_no_enabled=True,
                            cutoff_method_yes="polymarket_yes_prob <= cutoff",
                            cutoff_value_yes=low,
                            cutoff_method_no="polymarket_yes_prob >= cutoff",
                            cutoff_value_no=high,
                            weight_cmind=0.0,
                            weight_polymarket=1.0,
                            requires_cmind=False,
                        )
                    )
                    strategies.append(
                        Strategy(
                            name=f"Market follow E{entry_days} YES>={high:g} NO<={low:g}",
                            family="polymarket_follow",
                            entry_days=entry_days,
                            trade_yes_enabled=True,
                            trade_no_enabled=True,
                            cutoff_method_yes="polymarket_yes_prob >= cutoff",
                            cutoff_value_yes=high,
                            cutoff_method_no="polymarket_yes_prob <= cutoff",
                            cutoff_value_no=low,
                            weight_cmind=0.0,
                            weight_polymarket=1.0,
                            requires_cmind=False,
                        )
                    )

    return strategies


def yes_expected_roi(candidate: dict[str, Any]) -> float:
    market = candidate["market"]
    cmind = candidate["cmind"]
    if cmind is None or market <= 0:
        return -math.inf
    return cmind / market - 1


def no_expected_roi(candidate: dict[str, Any]) -> float:
    market = candidate["market"]
    cmind = candidate["cmind"]
    no_price = 1 - market
    if cmind is None or no_price <= 0:
        return -math.inf
    return (1 - cmind) / no_price - 1


def choose_side(strategy: Strategy, candidate: dict[str, Any]) -> str | None:
    if strategy.entry_days != candidate["entry_days"]:
        return None
    if strategy.requires_cmind and candidate["cmind"] is None:
        return None

    market = candidate["market"]
    cmind = candidate["cmind"]

    if strategy.family in {"cmind_probability_band", "cmind_yes_only", "cmind_no_only"}:
        if cmind is None:
            return None
        if strategy.trade_yes_enabled and cmind >= float(strategy.cutoff_value_yes):
            return "YES"
        if strategy.trade_no_enabled and cmind <= float(strategy.cutoff_value_no):
            return "NO"
        return None

    if strategy.family == "cmind_minus_market_edge":
        edge = candidate["edge"]
        if edge is None:
            return None
        if edge >= float(strategy.cutoff_value_yes):
            return "YES"
        if edge <= float(strategy.cutoff_value_no):
            return "NO"
        return None

    if strategy.family == "weighted_cmind_polymarket_score":
        if strategy.requires_cmind and cmind is None:
            return None
        score = float(strategy.weight_polymarket) * market
        if cmind is not None:
            score += float(strategy.weight_cmind) * cmind
        if score >= float(strategy.cutoff_value_yes):
            return "YES"
        if score <= float(strategy.cutoff_value_no):
            return "NO"
        return None

    if strategy.family == "best_expected_roi":
        yes_ev = yes_expected_roi(candidate)
        no_ev = no_expected_roi(candidate)
        yes_price = market
        no_price = 1 - market
        price_cap = float(strategy.price_cap)
        threshold = float(strategy.cutoff_value_yes)
        if yes_ev >= no_ev and yes_ev >= threshold and yes_price <= price_cap:
            return "YES"
        if no_ev > yes_ev and no_ev >= threshold and no_price <= price_cap:
            return "NO"
        return None

    if strategy.family == "polymarket_contrarian":
        if market <= float(strategy.cutoff_value_yes):
            return "YES"
        if market >= float(strategy.cutoff_value_no):
            return "NO"
        return None

    if strategy.family == "polymarket_follow":
        if market >= float(strategy.cutoff_value_yes):
            return "YES"
        if market <= float(strategy.cutoff_value_no):
            return "NO"
        return None

    raise ValueError(f"Unsupported strategy family: {strategy.family}")


def simulate_trade(candidate: dict[str, Any], side: str) -> dict[str, Any] | None:
    market = candidate["market"]
    price = market if side == "YES" else 1 - market
    if price <= 0:
        return None
    beat = candidate["beat"]
    wins = (side == "YES" and beat == 1.0) or (side == "NO" and beat == 0.0)
    shares = STAKE / price
    payout = shares if wins else 0.0
    profit = payout - STAKE
    return {
        "side": side,
        "cost": STAKE,
        "payout": payout,
        "profit": profit,
        "wins": wins,
    }


def blank_metrics() -> dict[str, float]:
    return {
        "trades": 0,
        "yes": 0,
        "no": 0,
        "wins": 0,
        "cost": 0.0,
        "payout": 0.0,
        "profit": 0.0,
    }


def add_trade(metrics: dict[str, float], trade: dict[str, Any]) -> None:
    metrics["trades"] += 1
    metrics["yes"] += 1 if trade["side"] == "YES" else 0
    metrics["no"] += 1 if trade["side"] == "NO" else 0
    metrics["wins"] += 1 if trade["wins"] else 0
    metrics["cost"] += trade["cost"]
    metrics["payout"] += trade["payout"]
    metrics["profit"] += trade["profit"]


def pct(numerator: float, denominator: float) -> float:
    return numerator / denominator * 100 if denominator else 0.0


def evaluate_strategy(strategy: Strategy, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    q_metrics = {"Q1": blank_metrics(), "Q2": blank_metrics(), "Total": blank_metrics()}

    for candidate in candidates:
        side = choose_side(strategy, candidate)
        if side is None:
            continue
        trade = simulate_trade(candidate, side)
        if trade is None:
            continue
        add_trade(q_metrics[candidate["quarter"]], trade)
        add_trade(q_metrics["Total"], trade)

    total = q_metrics["Total"]
    if total["trades"] < MIN_TOTAL_TRADES:
        return None

    q1 = q_metrics["Q1"]
    q2 = q_metrics["Q2"]
    row = {
        "Strategy name": strategy.name,
        "Strategy family": strategy.family,
        "Entry days before resolution": strategy.entry_days,
        "Trade yes": "yes" if total["yes"] > 0 else "no",
        "Trade no": "yes" if total["no"] > 0 else "no",
        "Cutoff_method_yes": strategy.cutoff_method_yes,
        "Cutoff_value_yes": strategy.cutoff_value_yes,
        "Cutoff_method_no": strategy.cutoff_method_no,
        "Cutoff_value_no": strategy.cutoff_value_no,
        "Weight_cmind": strategy.weight_cmind,
        "Weight_polymarket": strategy.weight_polymarket,
        "Price_cap": strategy.price_cap,
        "Total_trades": int(total["trades"]),
        "Trades_Q1": int(q1["trades"]),
        "Trades_Q2": int(q2["trades"]),
        "Yes_trades": int(total["yes"]),
        "No_trades": int(total["no"]),
        "Win_rate_total": pct(total["wins"], total["trades"]),
        "Win_rate_Q1": pct(q1["wins"], q1["trades"]),
        "Win_rate_Q2": pct(q2["wins"], q2["trades"]),
        "Total_cost": total["cost"],
        "Total_cost_Q1": q1["cost"],
        "Total_cost_Q2": q2["cost"],
        "Profit_total": total["profit"],
        "Profit_Q1": q1["profit"],
        "Profit_Q2": q2["profit"],
        "ROI_total": pct(total["profit"], total["cost"]),
        "ROI_Q1": pct(q1["profit"], q1["cost"]),
        "ROI_Q2": pct(q2["profit"], q2["cost"]),
        "Avg_profit_per_trade": total["profit"] / total["trades"],
        "Requires_Cmind": "yes" if strategy.requires_cmind else "no",
        "Notes": strategy.notes,
    }
    return row


def write_csv(rows: list[dict[str, Any]]) -> None:
    with CSV_OUTPUT.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def col_name(index: int) -> str:
    name = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


class SharedStrings:
    def __init__(self) -> None:
        self.values: list[str] = []
        self.index: dict[str, int] = {}
        self.count = 0

    def add(self, value: str) -> int:
        self.count += 1
        if value not in self.index:
            self.index[value] = len(self.values)
            self.values.append(value)
        return self.index[value]

    def to_xml(self) -> bytes:
        root = ET.Element(
            qname(MAIN_NS, "sst"),
            {"count": str(self.count), "uniqueCount": str(len(self.values))},
        )
        for value in self.values:
            si = ET.SubElement(root, qname(MAIN_NS, "si"))
            t = ET.SubElement(si, qname(MAIN_NS, "t"))
            if value.startswith(" ") or value.endswith(" "):
                t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            t.text = value
        return xml_bytes(root)


def style_for_header(header: str, is_header: bool) -> str:
    if is_header:
        return "1"
    if header in {
        "Total_cost",
        "Total_cost_Q1",
        "Total_cost_Q2",
        "Profit_total",
        "Profit_Q1",
        "Profit_Q2",
        "Avg_profit_per_trade",
    }:
        return "4"
    if header in {"Win_rate_total", "Win_rate_Q1", "Win_rate_Q2", "ROI_total", "ROI_Q1", "ROI_Q2"}:
        return "5"
    if header in {
        "Rank",
        "Entry days before resolution",
        "Total_trades",
        "Trades_Q1",
        "Trades_Q2",
        "Yes_trades",
        "No_trades",
    }:
        return "3"
    if header in {
        "Cutoff_value_yes",
        "Cutoff_value_no",
        "Weight_cmind",
        "Weight_polymarket",
        "Price_cap",
    }:
        return "6"
    return "2"


def format_number(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    return f"{float(value):.15g}"


def make_cell(ref: str, value: Any, style: str, shared: SharedStrings) -> ET.Element:
    attrs = {"r": ref, "s": style}
    if value is None or value == "":
        return ET.Element(qname(MAIN_NS, "c"), attrs)
    if isinstance(value, str):
        attrs["t"] = "s"
        cell = ET.Element(qname(MAIN_NS, "c"), attrs)
        ET.SubElement(cell, qname(MAIN_NS, "v")).text = str(shared.add(value))
        return cell
    cell = ET.Element(qname(MAIN_NS, "c"), attrs)
    ET.SubElement(cell, qname(MAIN_NS, "v")).text = format_number(value)
    return cell


def build_sheet(
    rows: list[list[Any]],
    widths: list[float],
    shared: SharedStrings,
    sheet_name: str,
    autofilter: bool = True,
) -> bytes:
    last_row = len(rows)
    last_col = len(rows[0]) if rows else 1
    root = ET.Element(qname(MAIN_NS, "worksheet"))
    ET.SubElement(root, qname(MAIN_NS, "dimension"), {"ref": f"A1:{col_name(last_col)}{last_row}"})
    sheet_views = ET.SubElement(root, qname(MAIN_NS, "sheetViews"))
    sheet_view = ET.SubElement(sheet_views, qname(MAIN_NS, "sheetView"), {"workbookViewId": "0"})
    if last_row > 1:
        ET.SubElement(
            sheet_view,
            qname(MAIN_NS, "pane"),
            {"ySplit": "1", "topLeftCell": "A2", "activePane": "bottomLeft", "state": "frozen"},
        )
    ET.SubElement(root, qname(MAIN_NS, "sheetFormatPr"), {"defaultRowHeight": "15"})
    cols = ET.SubElement(root, qname(MAIN_NS, "cols"))
    for idx, width in enumerate(widths, start=1):
        ET.SubElement(
            cols,
            qname(MAIN_NS, "col"),
            {"min": str(idx), "max": str(idx), "width": str(width), "customWidth": "1"},
        )
    sheet_data = ET.SubElement(root, qname(MAIN_NS, "sheetData"))
    headers = [str(value) for value in rows[0]]
    for row_idx, values in enumerate(rows, start=1):
        attrs = {"r": str(row_idx)}
        if row_idx == 1:
            attrs.update({"ht": "42", "customHeight": "1"})
        row_node = ET.SubElement(sheet_data, qname(MAIN_NS, "row"), attrs)
        for col_idx, value in enumerate(values, start=1):
            header = headers[col_idx - 1]
            style = style_for_header(header, row_idx == 1)
            row_node.append(make_cell(f"{col_name(col_idx)}{row_idx}", value, style, shared))
    if autofilter and last_row > 1:
        ET.SubElement(root, qname(MAIN_NS, "autoFilter"), {"ref": f"A1:{col_name(last_col)}{last_row}"})
    ET.SubElement(
        root,
        qname(MAIN_NS, "pageMargins"),
        {"left": "0.7", "right": "0.7", "top": "0.75", "bottom": "0.75", "header": "0.3", "footer": "0.3"},
    )
    return xml_bytes(root)


def build_styles() -> bytes:
    root = ET.Element(qname(MAIN_NS, "styleSheet"))
    num_fmts = ET.SubElement(root, qname(MAIN_NS, "numFmts"), {"count": "3"})
    ET.SubElement(num_fmts, qname(MAIN_NS, "numFmt"), {"numFmtId": "164", "formatCode": "$#,##0.00"})
    ET.SubElement(num_fmts, qname(MAIN_NS, "numFmt"), {"numFmtId": "165", "formatCode": "0.00"})
    ET.SubElement(num_fmts, qname(MAIN_NS, "numFmt"), {"numFmtId": "166", "formatCode": "#,##0"})

    fonts = ET.SubElement(root, qname(MAIN_NS, "fonts"), {"count": "2"})
    for bold in [False, True]:
        font = ET.SubElement(fonts, qname(MAIN_NS, "font"))
        ET.SubElement(font, qname(MAIN_NS, "sz"), {"val": "11"})
        ET.SubElement(font, qname(MAIN_NS, "color"), {"rgb": "FF000000"})
        ET.SubElement(font, qname(MAIN_NS, "name"), {"val": "Aptos"})
        if bold:
            ET.SubElement(font, qname(MAIN_NS, "b"))

    fills = ET.SubElement(root, qname(MAIN_NS, "fills"), {"count": "3"})
    ET.SubElement(ET.SubElement(fills, qname(MAIN_NS, "fill")), qname(MAIN_NS, "patternFill"), {"patternType": "none"})
    ET.SubElement(ET.SubElement(fills, qname(MAIN_NS, "fill")), qname(MAIN_NS, "patternFill"), {"patternType": "gray125"})
    fill = ET.SubElement(ET.SubElement(fills, qname(MAIN_NS, "fill")), qname(MAIN_NS, "patternFill"), {"patternType": "solid"})
    ET.SubElement(fill, qname(MAIN_NS, "fgColor"), {"rgb": "FFD9EAF7"})
    ET.SubElement(fill, qname(MAIN_NS, "bgColor"), {"indexed": "64"})

    borders = ET.SubElement(root, qname(MAIN_NS, "borders"), {"count": "2"})
    ET.SubElement(borders, qname(MAIN_NS, "border"))
    border = ET.SubElement(borders, qname(MAIN_NS, "border"))
    for side in ["left", "right", "top", "bottom"]:
        element = ET.SubElement(border, qname(MAIN_NS, side), {"style": "thin"})
        ET.SubElement(element, qname(MAIN_NS, "color"), {"rgb": "FFD9D9D9"})

    cell_style_xfs = ET.SubElement(root, qname(MAIN_NS, "cellStyleXfs"), {"count": "1"})
    ET.SubElement(cell_style_xfs, qname(MAIN_NS, "xf"), {"numFmtId": "0", "fontId": "0", "fillId": "0", "borderId": "0"})
    cell_xfs = ET.SubElement(root, qname(MAIN_NS, "cellXfs"), {"count": "7"})
    ET.SubElement(cell_xfs, qname(MAIN_NS, "xf"), {"numFmtId": "0", "fontId": "0", "fillId": "0", "borderId": "0", "xfId": "0"})
    for num_fmt_id, font_id, fill_id, horizontal in [
        ("0", "1", "2", "center"),
        ("0", "0", "0", "left"),
        ("166", "0", "0", "right"),
        ("164", "0", "0", "right"),
        ("165", "0", "0", "right"),
        ("165", "0", "0", "right"),
    ]:
        xf = ET.SubElement(
            cell_xfs,
            qname(MAIN_NS, "xf"),
            {
                "numFmtId": num_fmt_id,
                "fontId": font_id,
                "fillId": fill_id,
                "borderId": "1",
                "xfId": "0",
                "applyBorder": "1",
                "applyAlignment": "1",
                "applyNumberFormat": "1",
                "applyFont": "1",
                "applyFill": "1" if fill_id != "0" else "0",
            },
        )
        ET.SubElement(xf, qname(MAIN_NS, "alignment"), {"horizontal": horizontal, "vertical": "center", "wrapText": "1"})
    cell_styles = ET.SubElement(root, qname(MAIN_NS, "cellStyles"), {"count": "1"})
    ET.SubElement(cell_styles, qname(MAIN_NS, "cellStyle"), {"name": "Normal", "xfId": "0", "builtinId": "0"})
    ET.SubElement(root, qname(MAIN_NS, "dxfs"), {"count": "0"})
    ET.SubElement(root, qname(MAIN_NS, "tableStyles"), {"count": "0", "defaultTableStyle": "TableStyleMedium2", "defaultPivotStyle": "PivotStyleLight16"})
    return xml_bytes(root)


def rels_xml(items: list[tuple[str, str, str]]) -> bytes:
    ET.register_namespace("", PKG_REL_NS)
    root = ET.Element(qname(PKG_REL_NS, "Relationships"))
    for rel_id, rel_type, target in items:
        ET.SubElement(root, qname(PKG_REL_NS, "Relationship"), {"Id": rel_id, "Type": rel_type, "Target": target})
    return xml_bytes(root)


def content_types(sheet_count: int) -> bytes:
    ET.register_namespace("", CONTENT_TYPES_NS)
    root = ET.Element(qname(CONTENT_TYPES_NS, "Types"))
    ET.SubElement(root, qname(CONTENT_TYPES_NS, "Default"), {"Extension": "rels", "ContentType": "application/vnd.openxmlformats-package.relationships+xml"})
    ET.SubElement(root, qname(CONTENT_TYPES_NS, "Default"), {"Extension": "xml", "ContentType": "application/xml"})
    overrides = {
        "/xl/workbook.xml": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        "/xl/styles.xml": "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml",
        "/xl/sharedStrings.xml": "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
        "/docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml",
        "/docProps/app.xml": "application/vnd.openxmlformats-officedocument.extended-properties+xml",
    }
    for idx in range(1, sheet_count + 1):
        overrides[f"/xl/worksheets/sheet{idx}.xml"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
    for part, content_type in overrides.items():
        ET.SubElement(root, qname(CONTENT_TYPES_NS, "Override"), {"PartName": part, "ContentType": content_type})
    return xml_bytes(root)


def workbook_xml(sheet_names: list[str]) -> bytes:
    root = ET.Element(qname(MAIN_NS, "workbook"))
    views = ET.SubElement(root, qname(MAIN_NS, "bookViews"))
    ET.SubElement(views, qname(MAIN_NS, "workbookView"), {"windowWidth": "24000", "windowHeight": "14000"})
    sheets = ET.SubElement(root, qname(MAIN_NS, "sheets"))
    for idx, name in enumerate(sheet_names, start=1):
        ET.SubElement(sheets, qname(MAIN_NS, "sheet"), {"name": name, "sheetId": str(idx), qname(REL_NS, "id"): f"rId{idx}"})
    return xml_bytes(root)


def core_props() -> bytes:
    root = ET.Element(qname(CORE_NS, "coreProperties"))
    ET.SubElement(root, qname(DC_NS, "creator")).text = "Codex"
    ET.SubElement(root, qname(CORE_NS, "lastModifiedBy")).text = "Codex"
    timestamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    for tag in ["created", "modified"]:
        node = ET.SubElement(root, qname(DCTERMS_NS, tag), {qname(XSI_NS, "type"): "dcterms:W3CDTF"})
        node.text = timestamp
    return xml_bytes(root)


def app_props(sheet_names: list[str]) -> bytes:
    ns = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
    vt = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
    ET.register_namespace("", ns)
    ET.register_namespace("vt", vt)
    root = ET.Element(qname(ns, "Properties"))
    ET.SubElement(root, qname(ns, "Application")).text = "Microsoft Excel"
    heading_pairs = ET.SubElement(root, qname(ns, "HeadingPairs"))
    vector = ET.SubElement(heading_pairs, qname(vt, "vector"), {"size": "2", "baseType": "variant"})
    variant = ET.SubElement(vector, qname(vt, "variant"))
    ET.SubElement(variant, qname(vt, "lpstr")).text = "Worksheets"
    variant = ET.SubElement(vector, qname(vt, "variant"))
    ET.SubElement(variant, qname(vt, "i4")).text = str(len(sheet_names))
    titles = ET.SubElement(root, qname(ns, "TitlesOfParts"))
    vector = ET.SubElement(titles, qname(vt, "vector"), {"size": str(len(sheet_names)), "baseType": "lpstr"})
    for name in sheet_names:
        ET.SubElement(vector, qname(vt, "lpstr")).text = name
    return xml_bytes(root)


def write_xlsx(summary_rows: list[dict[str, Any]], notes: list[list[Any]]) -> None:
    shared = SharedStrings()
    summary_matrix = [SUMMARY_COLUMNS] + [[row.get(col, "") for col in SUMMARY_COLUMNS] for row in summary_rows]
    notes_matrix = [["Metric", "Value"]] + notes
    summary_widths = [
        8, 34, 24, 12, 10, 10, 44, 16, 44, 16, 12, 14, 10, 12, 10, 10,
        10, 10, 14, 12, 12, 14, 14, 14, 14, 14, 14, 12, 12, 12, 16, 14, 44,
    ]
    notes_widths = [34, 90]
    sheets = [
        ("Strategy Comparison", build_sheet(summary_matrix, summary_widths, shared, "Strategy Comparison", True)),
        ("Notes", build_sheet(notes_matrix, notes_widths, shared, "Notes", False)),
    ]
    sheet_names = [name for name, _ in sheets]
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(XLSX_OUTPUT, "w", zipfile.ZIP_DEFLATED) as output:
        output.writestr("[Content_Types].xml", content_types(len(sheets)))
        output.writestr(
            "_rels/.rels",
            rels_xml(
                [
                    ("rId1", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument", "xl/workbook.xml"),
                    ("rId2", "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties", "docProps/core.xml"),
                    ("rId3", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties", "docProps/app.xml"),
                ]
            ),
        )
        output.writestr("docProps/core.xml", core_props())
        output.writestr("docProps/app.xml", app_props(sheet_names))
        output.writestr("xl/workbook.xml", workbook_xml(sheet_names))
        workbook_rels = [
            (f"rId{idx}", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet", f"worksheets/sheet{idx}.xml")
            for idx in range(1, len(sheets) + 1)
        ]
        workbook_rels.extend(
            [
                (f"rId{len(sheets) + 1}", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles", "styles.xml"),
                (f"rId{len(sheets) + 2}", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings", "sharedStrings.xml"),
            ]
        )
        output.writestr("xl/_rels/workbook.xml.rels", rels_xml(workbook_rels))
        output.writestr("xl/styles.xml", build_styles())
        for idx, (_, sheet_xml) in enumerate(sheets, start=1):
            output.writestr(f"xl/worksheets/sheet{idx}.xml", sheet_xml)
        output.writestr("xl/sharedStrings.xml", shared.to_xml())


def main() -> None:
    rows = read_merged()
    candidates, skipped = build_entry_candidates(rows)
    strategies = generate_strategies()
    summary_rows = []
    for strategy in strategies:
        row = evaluate_strategy(strategy, candidates)
        if row is not None:
            summary_rows.append(row)

    summary_rows.sort(
        key=lambda row: (
            row["Profit_total"],
            row["ROI_total"],
            row["Total_trades"],
            row["Profit_Q2"],
        ),
        reverse=True,
    )
    for idx, row in enumerate(summary_rows, start=1):
        row["Rank"] = idx

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    write_csv(summary_rows)

    candidate_counts = Counter(candidate["entry_days"] for candidate in candidates)
    candidate_counts_with_cmind = Counter(candidate["entry_days"] for candidate in candidates if candidate["cmind"] is not None)
    candidate_resolution_dates: dict[str, list[str]] = defaultdict(list)
    for candidate in candidates:
        candidate_resolution_dates[candidate["quarter"]].append(candidate["resolution_dt"].date().isoformat())

    def resolution_range(quarter: str) -> str:
        dates = candidate_resolution_dates.get(quarter, [])
        if not dates:
            return ""
        return f"{min(dates)} to {max(dates)}"

    notes = [
        ["Source merged file", str(MERGED_PATH)],
        ["Minimum total trades included", MIN_TOTAL_TRADES],
        ["Stake per trade", STAKE],
        ["Entry days searched", ", ".join(str(day) for day in ENTRY_DAYS)],
        ["Q1 candidate resolution range", resolution_range("Q1")],
        ["Q2 candidate resolution range", resolution_range("Q2")],
        ["Resolved entry candidates", len(candidates)],
        ["Skipped event/entry candidates", len(skipped)],
        ["Entry candidates by entry day", dict(sorted(candidate_counts.items())).__repr__()],
        ["Entry candidates with Cmind by entry day", dict(sorted(candidate_counts_with_cmind.items())).__repr__()],
        ["Strategies generated before >=50-trade filter", len(strategies)],
        ["Strategies in workbook", len(summary_rows)],
        ["Sort order", "Rows are sorted by total profit, then total ROI, total trades, and Q2 profit."],
        ["Profit assumption", "Long YES pays $1/share if beat=1; long NO pays $1/share if beat=0."],
        ["ROI units", "ROI columns are percentage points, e.g. 25.0 means 25%."],
        ["Cmind missing behavior", "Strategies requiring Cmind skip candidate rows where cmind_probability is blank."],
    ]
    write_xlsx(summary_rows, notes)
    print(f"Merged rows read: {len(rows):,}")
    print(f"Entry candidates: {len(candidates):,}")
    print(f"Entry candidates with Cmind: {sum(1 for c in candidates if c['cmind'] is not None):,}")
    print(f"Strategies generated: {len(strategies):,}")
    print(f"Strategies >= {MIN_TOTAL_TRADES} trades: {len(summary_rows):,}")
    if summary_rows:
        top = summary_rows[0]
        print(
            "Top strategy: "
            f"{top['Strategy name']} | trades={top['Total_trades']} | "
            f"profit={top['Profit_total']:.2f} | ROI={top['ROI_total']:.2f}"
        )
    print(f"Wrote CSV: {CSV_OUTPUT}")
    print(f"Wrote XLSX: {XLSX_OUTPUT}")


if __name__ == "__main__":
    main()
