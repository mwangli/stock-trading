# AI_GENERATE_START--2 ---

from __future__ import annotations

from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import isclose, isfinite
from statistics import mean, median
from typing import Mapping, Sequence


PERFORMANCE_CONTRACT_VERSION = "realized-monthly-v1"
RESEARCH_STANDARD_VERSION = "L1-MONTHLY-V1"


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


def evaluate_research_performance(
    summary: Mapping[str, object],
    trades: Sequence[Mapping[str, object]],
    *,
    evidence: Mapping[str, object] | None = None,
) -> dict[str, object]:
    evidence = evidence or {}
    initial_capital = _finite_number(summary.get("initialCash"))
    total_profit = _finite_number(summary.get("grossProfitBeforeFees"))
    reported_drawdown = _finite_number(summary.get("maxDrawdown"))
    monthly_rows = summary.get("monthlyPerformance")
    valid_monthly = isinstance(monthly_rows, (list, tuple)) and bool(monthly_rows)
    months: list[dict[str, object]] = []
    for row in monthly_rows if isinstance(monthly_rows, (list, tuple)) else ():
        if not isinstance(row, Mapping):
            valid_monthly = False
            continue
        month = _month_date(row.get("month"))
        values = {
            key: _finite_number(row.get(key))
            for key in ("grossProfit", "realizedGrossMonthlyReturn", "startGrossEquity", "endGrossEquity")
        }
        if (
            month is None or type(row.get("complete")) is not bool
            or row.get("capitalReturnAvailable") is not True
            or any(value is None for value in values.values())
            or values["startGrossEquity"] <= 0
        ):
            valid_monthly = False
            continue
        months.append({"date": month, "complete": row["complete"], **values})
    months.sort(key=lambda row: row["date"])
    month_numbers = [row["date"].year * 12 + row["date"].month for row in months]
    continuous_months = bool(months) and all(
        right == left + 1 for left, right in zip(month_numbers, month_numbers[1:])
    ) and all(row["complete"] for row in months[1:-1])
    complete_months = [row for row in months if row["complete"]]
    returns = [row["realizedGrossMonthlyReturn"] for row in complete_months]
    profits = [row["grossProfit"] for row in complete_months]

    valid_trades = isinstance(trades, (list, tuple))
    daily_profits: dict[date, Decimal] = defaultdict(Decimal)
    monthly_profits: dict[date, Decimal] = defaultdict(Decimal)
    batches: dict[tuple[str, date, str | None], Decimal] = defaultdict(Decimal)
    for trade in trades if isinstance(trades, (list, tuple)) else ():
        if not isinstance(trade, Mapping):
            valid_trades = False
            continue
        batch = _trade_batch(trade)
        sell_date = _iso_date(trade.get("sellDate"))
        gross_profit = _finite_number(trade.get("grossPnl"))
        cost = _finite_number(trade.get("buyNotional"))
        quantity = _finite_number(trade.get("quantity"))
        if (
            batch is None or sell_date is None or sell_date <= batch[1]
            or gross_profit is None or cost is None or cost <= 0
            or quantity is None or quantity <= 0 or not quantity.is_integer()
        ):
            valid_trades = False
            continue
        gross_amount = Decimal(str(gross_profit))
        batches[batch] += gross_amount
        daily_profits[sell_date] += gross_amount
        monthly_profits[sell_date.replace(day=1)] += gross_amount
    tail_known = "openPositions" in summary or "openPosition" in summary
    open_positions = summary.get("openPositions", [])
    valid_tail = isinstance(open_positions, (list, tuple))
    open_positions = list(open_positions) if valid_tail else []
    if summary.get("openPosition") is not None:
        open_positions.append(summary["openPosition"])
    open_batches = [_trade_batch(position) for position in open_positions if isinstance(position, Mapping)]
    closed_batches = [
        profit for batch, profit in batches.items()
        if not any(
            open_batch is not None and batch[:2] == open_batch[:2]
            and (batch[2] is None or open_batch[2] is None or batch[2] == open_batch[2])
            for open_batch in open_batches
        )
    ]
    profit_without_top3 = sum(closed_batches) - sum(
        sorted((profit for profit in closed_batches if profit > 0), reverse=True)[:3]
    )
    daily_drawdown: float | None = None
    if initial_capital is not None and initial_capital > 0 and valid_trades:
        equity = peak = Decimal(str(initial_capital))
        maximum_drawdown = Decimal(0)
        for _, profit in sorted(daily_profits.items()):
            equity += profit
            peak = max(peak, equity)
            maximum_drawdown = max(maximum_drawdown, Decimal(1) - equity / peak)
        daily_drawdown = float(maximum_drawdown)
    reconciled = valid_monthly and valid_trades and initial_capital is not None and initial_capital > 0
    running_equity = initial_capital
    for row in months:
        if running_equity is None:
            reconciled = False
            break
        reconciled = reconciled and (
            isclose(row["grossProfit"], monthly_profits.get(row["date"], 0.0), abs_tol=0.011)
            and isclose(row["startGrossEquity"], running_equity, abs_tol=0.011)
            and isclose(row["endGrossEquity"], running_equity + row["grossProfit"], abs_tol=0.011)
            and isclose(row["realizedGrossMonthlyReturn"], row["grossProfit"] / row["startGrossEquity"], abs_tol=1e-9)
        )
        running_equity += row["grossProfit"]
    reconciled = reconciled and (
        total_profit is not None
        and isclose(total_profit, sum(daily_profits.values()), abs_tol=0.011)
        and isclose(total_profit, sum(row["grossProfit"] for row in months), abs_tol=0.011)
        and all(month in {row["date"] for row in months} for month in monthly_profits)
    )
    holdout = evidence.get("holdout")
    holdout = holdout if isinstance(holdout, Mapping) else {}
    holdout_months = complete_months[-6:]
    holdout_matches = len(holdout_months) == 6 and (
        holdout.get("startMonth") == holdout_months[0]["date"].strftime("%Y-%m")
        and holdout.get("endMonth") == holdout_months[-1]["date"].strftime("%Y-%m")
    )
    holdout_profits = [row["grossProfit"] for row in holdout_months]
    metrics = {
        "completeMonths": len(complete_months),
        "independentClosedTrades": len(closed_batches),
        "meanMonthlyGrossReturn": mean(returns) if returns else None,
        "medianMonthlyGrossReturn": median(returns) if returns else None,
        "positiveMonthRatio": sum(value > 0 for value in returns) / len(returns) if returns else None,
        "worstMonthlyGrossReturn": min(returns) if returns else None,
        "maxConsecutiveLossMonths": _loss_month_streak(profits),
        "realizedGrossMaxDrawdown": daily_drawdown,
        "grossProfitExcludingTop3Trades": float(profit_without_top3),
        "holdoutGrossProfit": sum(holdout_profits) if holdout_months else None,
        "holdoutPositiveMonths": sum(profit > 0 for profit in holdout_profits),
        "holdoutWorstMonthlyGrossReturn": min(row["realizedGrossMonthlyReturn"] for row in holdout_months) if holdout_months else None,
        "holdoutMaxConsecutiveLossMonths": _loss_month_streak(holdout_profits),
    }
    evidence_checks = {
        "performanceContractCurrent": summary.get("performanceContractVersion") == PERFORMANCE_CONTRACT_VERSION,
        "capitalAvailable": initial_capital is not None and initial_capital > 0,
        "monthlyFactsComplete": valid_monthly,
        "monthsUniqueAndContinuous": continuous_months,
        "completeMonthsAtLeast24": len(complete_months) >= 24,
        "oosDatesUnique": evidence.get("oosDatesUnique") is True,
        "independentClosedTradesAtLeast200": len(closed_batches) >= 200,
        "tailStateKnown": tail_known and valid_tail,
        "noOpenPositions": not open_positions,
        "tradeFactsComplete": valid_trades,
        "profitReconciled": bool(reconciled),
        "dailyDrawdownReconciled": daily_drawdown is not None and reported_drawdown is not None and isclose(daily_drawdown, abs(reported_drawdown), abs_tol=1e-8),
        "holdoutIsLastSixCompleteMonths": holdout_matches,
        "holdoutUntouched": holdout.get("untouched") is True,
        "candidateFrozenBeforeHoldout": holdout.get("candidateFrozenBeforeStart") is True,
        "holdoutEvaluatedOnce": type(holdout.get("evaluationCount")) is int and holdout.get("evaluationCount") == 1,
    }
    checks = {
        "monthlyMeanAtLeast1Pct": bool(returns) and mean(returns) >= 0.01,
        "monthlyMedianPositive": bool(returns) and median(returns) > 0,
        "positiveMonthsAtLeastTwoThirds": bool(returns) and sum(value > 0 for value in returns) * 3 >= len(returns) * 2,
        "worstMonthAtLeastMinus8Pct": bool(returns) and min(returns) >= -0.08,
        "consecutiveLossMonthsAtMost2": _loss_month_streak(profits) <= 2,
        "dailyRealizedDrawdownWithin15Pct": daily_drawdown is not None and daily_drawdown <= 0.15,
        "profitPositiveWithoutTop3": profit_without_top3 > 0,
        "holdoutProfitPositive": bool(holdout_profits) and sum(holdout_profits) > 0,
        "holdoutPositiveMonthsAtLeast4": sum(profit > 0 for profit in holdout_profits) >= 4,
        "holdoutWorstMonthAtLeastMinus8Pct": bool(holdout_months) and min(row["realizedGrossMonthlyReturn"] for row in holdout_months) >= -0.08,
        "holdoutConsecutiveLossMonthsAtMost2": _loss_month_streak(holdout_profits) <= 2,
    }
    decision = (
        "INSUFFICIENT_EVIDENCE" if not all(evidence_checks.values())
        else "PASS" if all(checks.values()) else "FAIL"
    )
    return {"version": RESEARCH_STANDARD_VERSION, "decision": decision,
            "passed": decision == "PASS", "checks": checks,
            "evidenceChecks": evidence_checks, "metrics": metrics}


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) else None


def _iso_date(value: object) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _month_date(value: object) -> date | None:
    return _iso_date(f"{value}-01") if isinstance(value, str) and len(value) == 7 else None


def _trade_batch(trade: Mapping[str, object]) -> tuple[str, date, str | None] | None:
    instrument = trade.get("instrument")
    buy_date = _iso_date(trade.get("buyDate"))
    if not isinstance(instrument, str) or not instrument.strip() or buy_date is None:
        return None
    identity = trade.get("buyOrderId") or trade.get("buyBatchId")
    return instrument.strip().upper().replace(".", ""), buy_date, str(identity) if identity is not None else None


def _loss_month_streak(profits: Sequence[float]) -> int:
    longest = current = 0
    for profit in profits:
        current = current + 1 if profit < 0 else 0
        longest = max(longest, current)
    return longest


# AI_GENERATE_END--2 ---
