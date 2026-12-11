# AI_GENERATE_START---5------------------------------------------------------------
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

from stock_trading.config import AppConfig
from stock_trading.market.domain import normalize_instrument, to_market_code
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.research.backtest import (
    BacktestConfig,
    PortfolioBacktester,
    Position,
    _position_record,
    _reject_record,
    _trade_record,
)
from stock_trading.research.config import ModelSpec
from stock_trading.research.ranking import (
    DEFAULT_RANK_SMOOTHING_WEIGHTS,
    rank_prediction_history,
)


class MultiSlotPortfolioBacktester(PortfolioBacktester):
    """研究用完整排名多持仓槽位回测器。"""

    def __init__(
        self,
        market_store: ParquetMarketStore,
        calendar_path: Path,
        prediction_path: Path,
        config: BacktestConfig,
        model_spec: ModelSpec,
        *,
        ranking_column: str,
        position_slots: int,
        max_position_fraction: float,
        rank_weights: tuple[
            float, float, float
        ] = DEFAULT_RANK_SMOOTHING_WEIGHTS,
    ) -> None:
        if ranking_column not in {"model_rank", "stable_rank"}:
            raise ValueError("ranking_column must be model_rank or stable_rank")
        if position_slots <= 0:
            raise ValueError("position_slots must be positive")
        if not 0 < max_position_fraction <= 1:
            raise ValueError("max_position_fraction must be in (0, 1]")
        super().__init__(
            market_store,
            calendar_path,
            prediction_path,
            config,
            model_spec,
        )
        self._ranking_column = ranking_column
        self._position_slots = position_slots
        self._max_position_fraction = max_position_fraction
        self._rank_weights = rank_weights
        self._predictions = rank_prediction_history(
            self._predictions, rank_weights
        )

    def _tradable_rankings(self) -> dict[pd.Timestamp, pd.DataFrame]:
        frame = self._predictions.assign(
            instrument=self._predictions["instrument"].map(normalize_instrument)
        )
        return {
            pd.Timestamp(day): group.sort_values(
                [self._ranking_column, "instrument"],
                ascending=[True, True],
            ).reset_index(drop=True)
            for day, group in frame.groupby("datetime", sort=True)
        }

    def run(self, artifact_dir: Path) -> dict[str, object]:
        codes = sorted(
            self._predictions["instrument"].map(to_market_code).unique()
        )
        self._load_market(codes)
        ranked = self._tradable_rankings()
        first_prediction = min(ranked)
        last_prediction = max(ranked)
        last_prediction_index = self._calendar.get_loc(last_prediction)
        last_buy_date = self._calendar[
            min(last_prediction_index + 1, len(self._calendar) - 1)
        ]
        simulation_end = self._calendar[
            min(last_prediction_index + 2, len(self._calendar) - 1)
        ]
        simulation_dates = self._calendar[
            (self._calendar >= first_prediction)
            & (self._calendar <= simulation_end)
        ]

        cash = self._config.initial_cash
        positions: list[Position] = []
        trades: list[dict[str, object]] = []
        rejects: list[dict[str, object]] = []
        equity_rows: list[dict[str, object]] = []
        realized_gross_profit = 0.0
        realized_net_profit = 0.0
        retained_position_days = 0

        for timestamp in simulation_dates:
            trade_date = timestamp.date()
            prediction_timestamp = self._previous_calendar_day(timestamp)
            candidates = ranked.get(prediction_timestamp)
            sold_instruments: set[str] = set()
            retained_positions: list[Position] = []

            for position in positions:
                if trade_date <= position.buy_date:
                    retained_positions.append(position)
                    continue
                holding_days = self._holding_trade_days(
                    position.buy_date, trade_date
                )
                fixed_horizon = (
                    self._model_spec.strategy.holding_policy
                    == "FIXED_NEXT_TRADING_DAY"
                )
                executable_rank = (
                    self._position_executable_rank(
                        candidates,
                        position.instrument,
                        prediction_timestamp.date(),
                        trade_date,
                        cash + position.buy_notional,
                        set(),
                    )
                    if not fixed_horizon and candidates is not None
                    else None
                )
                predicted_horizon_reached = (
                    self._model_spec.data_level == "L2"
                    and "dynamic-holding-value"
                    in self._model_spec.strategy.label_contract
                    and holding_days >= position.target_holding_days
                )
                max_holding_reached = (
                    fixed_horizon
                    or predicted_horizon_reached
                    or holding_days >= self._config.max_holding_days
                )
                if (
                    executable_rank is not None
                    and executable_rank <= self._config.retain_rank_limit
                ):
                    position.rank_grace_days_used = 0
                should_retain = (
                    not max_holding_reached
                    and executable_rank is not None
                    and (
                        executable_rank <= self._config.retain_rank_limit
                        or (
                            executable_rank
                            <= self._config.fallback_retain_rank_limit
                            and self._config.rank_grace_days > 0
                            and position.rank_grace_days_used
                            < self._config.rank_grace_days
                        )
                    )
                )
                if should_retain:
                    if executable_rank > self._config.retain_rank_limit:
                        position.rank_grace_days_used += 1
                    retained_position_days += 1
                    retained_positions.append(position)
                    continue

                sale, reject_reason = self._try_sell(position, trade_date)
                if sale is None:
                    rejects.append(
                        _reject_record(
                            trade_date,
                            position.instrument,
                            reject_reason or "SELL_UNAVAILABLE",
                        )
                    )
                    retained_positions.append(position)
                    continue
                cash += sale["sellNotional"]
                if fixed_horizon:
                    exit_reason = "FIXED_HORIZON"
                elif predicted_horizon_reached:
                    exit_reason = "PREDICTED_HORIZON"
                elif max_holding_reached:
                    exit_reason = "MAX_HOLDING_DAYS"
                else:
                    exit_reason = "RANK_EXIT"
                trade = _trade_record(
                    position,
                    sale,
                    executable_rank,
                    holding_days,
                    exit_reason,
                )
                trades.append(trade)
                realized_gross_profit += float(trade["grossPnl"])
                realized_net_profit += float(trade["netPnl"])
                sold_instruments.add(position.instrument)

            positions = retained_positions
            while (
                len(positions) < self._position_slots
                and timestamp <= last_buy_date
                and prediction_timestamp is not None
                and candidates is not None
            ):
                held = {position.instrument for position in positions}
                available = candidates.loc[
                    ~candidates["instrument"].map(normalize_instrument).isin(held)
                ]
                portfolio_equity = cash + sum(
                    self._market_value(position, trade_date)
                    for position in positions
                )
                remaining_slots = self._position_slots - len(positions)
                budget = min(
                    cash / remaining_slots,
                    portfolio_equity * self._max_position_fraction,
                )
                purchase, candidate_rejects = self._try_buy(
                    available,
                    prediction_timestamp.date(),
                    trade_date,
                    budget,
                    sold_instruments,
                )
                rejects.extend(candidate_rejects)
                if purchase is None:
                    break
                position, notional = purchase
                positions.append(position)
                cash -= notional

            market_value = sum(
                self._market_value(position, trade_date)
                for position in positions
            )
            equity_rows.append(
                {
                    "tradeDate": trade_date.isoformat(),
                    "cash": cash,
                    "marketValue": market_value,
                    "equity": cash + market_value,
                    "realizedEquity": self._config.initial_cash
                    + realized_gross_profit,
                    "realizedGrossEquity": self._config.initial_cash
                    + realized_gross_profit,
                    "realizedNetEquity": self._config.initial_cash
                    + realized_net_profit,
                    "instrument": ",".join(
                        position.instrument for position in positions
                    )
                    or None,
                    "quantity": sum(
                        position.quantity for position in positions
                    ),
                }
            )

        mark_to_market_equity = (
            equity_rows[-1]["equity"] if equity_rows else cash
        )
        monthly_performance = self._monthly_performance(
            trades, equity_rows
        )
        summary = self._summary(
            trades,
            rejects,
            equity_rows,
            monthly_performance,
            mark_to_market_equity,
            None,
            retained_position_days,
        )
        summary["optimizationConfig"] = {
            "rankingColumn": self._ranking_column,
            "positionSlots": self._position_slots,
            "maxPositionFraction": self._max_position_fraction,
            "rankWeights": list(self._rank_weights),
        }
        utilization = [
            float(row["marketValue"]) / float(row["equity"])
            for row in equity_rows
            if float(row["equity"]) > 0
        ]
        summary["averageCapitalUtilization"] = (
            sum(utilization) / len(utilization) if utilization else 0.0
        )
        summary["openPositions"] = [
            _position_record(position) for position in positions
        ]

        artifact_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame.from_records(trades).to_parquet(
            artifact_dir / "trades.parquet", index=False
        )
        pd.DataFrame.from_records(rejects).to_parquet(
            artifact_dir / "rejects.parquet", index=False
        )
        pd.DataFrame.from_records(equity_rows).to_parquet(
            artifact_dir / "daily_equity.parquet", index=False
        )
        (artifact_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return summary


def run_optimized_portfolio_backtest(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    artifact_dir: Path,
    initial_cash: Decimal | int | float,
    *,
    qlib_dir: Path,
    ranking_column: str,
    position_slots: int,
    max_position_fraction: float,
    rank_weights: tuple[
        float, float, float
    ] = DEFAULT_RANK_SMOOTHING_WEIGHTS,
    slippage_bps: float = 10.0,
    order_fee: float = 5.0,
) -> dict[str, object]:
    backtest_config = BacktestConfig(
        initial_cash=float(initial_cash),
        min_price=config.trading_min_price,
        max_price=config.trading_max_price,
        order_fee=float(order_fee),
        slippage_bps=float(slippage_bps),
        allowed_prefixes=config.trading_allowed_prefixes,
        retain_rank_limit=config.retain_rank_limit,
        fallback_retain_rank_limit=config.fallback_retain_rank_limit,
        rank_grace_days=config.rank_grace_days,
        max_holding_days=config.trading_max_holding_days,
        limit_down_lookback_days=config.trading_limit_down_lookback_days,
        max_recent_limit_downs=config.trading_max_recent_limit_downs,
    )
    return MultiSlotPortfolioBacktester(
        ParquetMarketStore(config.market_dir),
        qlib_dir / "calendars" / "day.txt",
        model_dir / "test_predictions.parquet",
        backtest_config,
        spec,
        ranking_column=ranking_column,
        position_slots=position_slots,
        max_position_fraction=max_position_fraction,
        rank_weights=rank_weights,
    ).run(artifact_dir)


# AI_GENERATE_END---5------------------------------------------------------------
