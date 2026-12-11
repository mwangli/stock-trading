# AI_GENERATE_START--1 ---

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Sequence


PERFORMANCE_CONTRACT_VERSION = "realized-monthly-v1"


@dataclass(frozen=True)
class RealizedProfit:
    sell_date: date
    gross_profit: Decimal
    net_profit: Decimal
    cost_basis: Decimal
    buy_fees: Decimal


def monthly_realized_performance(
    profits: Sequence[RealizedProfit],
    start_date: date,
    end_date: date,
    initial_capital: Decimal | None = None,
) -> list[dict[str, object]]:
    if end_date < start_date:
        return []
    if initial_capital is not None and (
        not initial_capital.is_finite() or initial_capital <= 0
    ):
        raise ValueError("策略本金必须是有限正数")
    monthly: dict[tuple[int, int], list[RealizedProfit]] = defaultdict(list)
    for profit in sorted(profits, key=lambda item: item.sell_date):
        if start_date <= profit.sell_date <= end_date:
            monthly[(profit.sell_date.year, profit.sell_date.month)].append(profit)
    gross_equity = initial_capital
    net_equity = initial_capital
    peak = initial_capital
    drawdown: Decimal | None = Decimal(0) if initial_capital is not None else None
    rows: list[dict[str, object]] = []
    cursor = start_date.replace(day=1)
    while cursor <= end_date:
        month_end = cursor.replace(day=monthrange(cursor.year, cursor.month)[1])
        trades = monthly.get((cursor.year, cursor.month), [])
        gross_profit = sum((trade.gross_profit for trade in trades), Decimal(0))
        net_profit = sum((trade.net_profit for trade in trades), Decimal(0))
        cost_basis = sum((trade.cost_basis for trade in trades), Decimal(0))
        buy_fees = sum((trade.buy_fees for trade in trades), Decimal(0))
        start_gross = gross_equity
        start_net = net_equity
        if gross_equity is not None:
            daily: dict[date, Decimal] = defaultdict(Decimal)
            for trade in trades:
                daily[trade.sell_date] += trade.gross_profit
            for daily_profit in daily.values():
                gross_equity += daily_profit
                peak = max(peak, gross_equity)
                drawdown = max(drawdown, Decimal(1) - gross_equity / peak)
            net_equity += net_profit
        gross_return = _ratio(gross_profit, start_gross)
        rows.append(
            {
                "month": cursor.strftime("%Y-%m"),
                "complete": start_date <= cursor and end_date >= month_end,
                "startGrossEquity": _amount(start_gross),
                "grossProfit": float(gross_profit),
                "grossReturn": gross_return,
                "realizedGrossMonthlyReturn": gross_return,
                "endGrossEquity": _amount(gross_equity),
                "startNetEquity": _amount(start_net),
                "netProfit": float(net_profit),
                "netReturn": _ratio(net_profit, start_net),
                "endNetEquity": _amount(net_equity),
                "matchedCostReturn": _ratio(gross_profit, cost_basis),
                "netMatchedCostReturn": _ratio(net_profit, cost_basis + buy_fees),
                "closedTrades": len(trades),
                "winRate": (
                    sum(trade.gross_profit > 0 for trade in trades) / len(trades)
                    if trades
                    else 0.0
                ),
                "realizedGrossMaxDrawdown": _amount(drawdown),
                "capitalReturnAvailable": initial_capital is not None,
            }
        )
        cursor = (
            date(cursor.year + 1, 1, 1)
            if cursor.month == 12
            else date(cursor.year, cursor.month + 1, 1)
        )
    return rows


def _amount(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _ratio(numerator: Decimal, denominator: Decimal | None) -> float | None:
    if denominator is None or denominator <= 0:
        return None
    return float(numerator / denominator)


# AI_GENERATE_END--1 ---
