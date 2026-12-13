# AI_GENERATE_START------13-------------- -------------------------------

from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import numpy as np
import pandas as pd

from stock_trading.config import AppConfig, TRADING_TIME_CONTRACT
from stock_trading.market.domain import limit_price, limit_rate, tradable_days
from stock_trading.market.domain import normalize_instrument, to_market_code
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.market.transform import (
    MINUTE1_MORNING_FEATURE_CONTRACT,
    require_window_contract,
)
from stock_trading.research.config import ModelSpec, trading_time_contract
from stock_trading.performance import (
    PERFORMANCE_CONTRACT_VERSION,
    RealizedProfit,
    monthly_realized_performance,
)
from stock_trading.research.ranking import rank_prediction_history
from stock_trading.trading.strategy import PositionExitDecision, decide_position_exit
from stock_trading.utils.logging_utils import set_log_context, should_log_progress


LOGGER = logging.getLogger(__name__)

BACKTEST_ENGINE_CONTRACT_VERSION = "portfolio-state-machine-v2"


def window_benchmark_valid(
    windows: pd.DataFrame, daily: pd.DataFrame, side: str
) -> pd.Series:
    required = (f"{side}_complete", f"{side}_vwap", f"{side}_low", f"{side}_high")
    if not all(field in windows for field in required) or not {"low", "high"}.issubset(daily.columns):
        return pd.Series(False, index=windows.index, dtype=bool)
    raw = daily.reindex(windows.index)
    values = pd.DataFrame({
        "price": pd.to_numeric(windows[f"{side}_vwap"], errors="coerce"),
        "low": pd.to_numeric(windows[f"{side}_low"], errors="coerce"),
        "high": pd.to_numeric(windows[f"{side}_high"], errors="coerce"),
        "daily_low": pd.to_numeric(raw["low"], errors="coerce"),
        "daily_high": pd.to_numeric(raw["high"], errors="coerce"),
    })
    valid = windows[f"{side}_complete"].fillna(False).eq(True)
    valid &= np.isfinite(values).all(axis=1) & values.gt(0).all(axis=1)
    valid &= values["low"].le(values["high"]) & values["daily_low"].le(values["daily_high"])
    valid &= values["low"].ge(values["daily_low"] - 0.001)
    valid &= values["high"].le(values["daily_high"] + 0.001)
    valid &= values["price"].between(values["low"] - 0.01, values["high"] + 0.01)
    valid &= values["price"].between(values["daily_low"] - 0.01, values["daily_high"] + 0.01)
    return valid.astype(bool)


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: float = 10_000.0
    min_price: float = 0.01
    max_price: float = 1_000_000.0
    order_fee: float = 0.0
    slippage_bps: float = 0.0
    lot_size: int = 100
    buy_slices: int = 1
    sell_slices: int = 1
    allowed_prefixes: tuple[str, ...] = ()
    retain_rank_limit: int = 5
    fallback_retain_rank_limit: int = 20
    rank_grace_days: int = 1
    max_holding_days: int = 5
    limit_down_lookback_days: int = 10
    max_recent_limit_downs: int = 2
    settlement_end_date: str | None = None

    def __post_init__(self) -> None:
        if self.initial_cash <= 0 or self.min_price <= 0 or self.max_price < self.min_price:
            raise ValueError("cash and price limits must be positive and ordered")
        if self.lot_size <= 0 or self.buy_slices <= 0 or self.sell_slices <= 0:
            raise ValueError("lot size and order slices must be positive")
        if self.max_holding_days <= 0:
            raise ValueError("max holding days must be positive")
        if self.retain_rank_limit <= 0:
            raise ValueError("retain rank limit must be positive")
        if self.fallback_retain_rank_limit < self.retain_rank_limit:
            raise ValueError(
                "fallback retain rank limit must be greater than or equal to retain rank limit"
            )
        if self.rank_grace_days < 0:
            raise ValueError("rank grace days must be non-negative")
        if self.limit_down_lookback_days <= 0 or self.max_recent_limit_downs < 0:
            raise ValueError("limit-down lookback must be positive and threshold non-negative")


@dataclass
class Position:
    instrument: str
    quantity: int
    buy_date: date
    buy_price: float
    buy_notional: float
    buy_fees: float
    model_rank: int
    executable_rank: int
    target_holding_days: int = 1
    rank_grace_days_used: int = 0
    source_model_hash: str | None = None
    source_window_id: str | None = None


@dataclass
class BacktestMarketCache:
    signal_policy: tuple[int, int] = (10, 2)
    source_contract: tuple[str, ...] | None = None
    daily: dict[str, pd.DataFrame] = field(default_factory=dict)
    signal_tradable: dict[str, pd.Series] = field(default_factory=dict)
    windows: dict[str, pd.DataFrame] = field(default_factory=dict)
    morning: dict[str, pd.DataFrame] = field(default_factory=dict)


class PortfolioBacktester:
    """按模型时间合同使用完整横截面排名模拟先卖后买。"""

    def __init__(
        self,
        market_store: ParquetMarketStore,
        calendar_path: Path,
        prediction_path: Path,
        config: BacktestConfig,
        model_spec: ModelSpec,
        *,
        ranking_column: str = "stable_rank",
        position_slots: int = 1,
        max_position_fraction: float = 1.0,
        rank_weights: tuple[float, float, float] | None = None,
        market_cache: BacktestMarketCache | None = None,
    ) -> None:
        if ranking_column not in {"model_rank", "stable_rank"}:
            raise ValueError("ranking_column must be model_rank or stable_rank")
        if position_slots <= 0:
            raise ValueError("position_slots must be positive")
        if not 0 < max_position_fraction <= 1:
            raise ValueError("max_position_fraction must be in (0, 1]")
        self._ranking_column = ranking_column
        self._position_slots = position_slots
        self._max_position_fraction = max_position_fraction
        self._rank_weights = rank_weights
        self._market_store = market_store
        self._calendar = pd.DatetimeIndex(
            pd.to_datetime(calendar_path.read_text(encoding="utf-8").splitlines())
        )
        self._predictions = pd.read_parquet(prediction_path).dropna(
            subset=["score", "model_rank", "stable_rank"]
        )
        self._predictions = self._predictions.sort_values(
            ["datetime", "stable_rank", "instrument"],
            ascending=[True, True, True],
        )
        self._predictions["datetime"] = pd.to_datetime(
            self._predictions["datetime"]
        )
        for column in ("source_model_hash", "source_window_id"):
            if column in self._predictions:
                values = self._predictions[column].astype(object)
                self._predictions[column] = values.where(values.notna(), None)
        if rank_weights is not None:
            self._predictions = rank_prediction_history(self._predictions, rank_weights)
        self._config = config
        self._model_spec = model_spec
        stocks = self._market_store.read_stock_basics()
        self._out_dates = {
            normalize_instrument(str(row.code)): pd.Timestamp(row.out_date).date()
            for row in stocks.itertuples(index=False)
            if pd.notna(row.out_date)
        }
        signal_policy = (config.limit_down_lookback_days, config.max_recent_limit_downs)
        cache = market_cache or BacktestMarketCache(signal_policy=signal_policy)
        if cache.signal_policy != signal_policy:
            raise ValueError("行情缓存的日线候选规则与回测配置不同")
        source_contract = (str(market_store._root.resolve()), str(calendar_path.resolve()), model_spec.data_level, model_spec.strategy.price_benchmark)
        if cache.source_contract is not None and cache.source_contract != source_contract:
            raise ValueError("行情缓存不能跨数据来源、日历或行情合同复用")
        cache.source_contract = source_contract
        self._daily = cache.daily
        self._signal_tradable = cache.signal_tradable
        self._windows = cache.windows
        self._morning = cache.morning
        self._buy_reject_cache: dict[tuple[str, str, date, date], str | None] = {}

    def run(self, artifact_dir: Path) -> dict[str, object]:
        ranked = self._tradable_rankings()
        if not ranked:
            raise ValueError("预测为空，无法确定信号评价区间")
        signal_start = min(ranked)
        signal_end = max(ranked)
        offset = self._model_spec.strategy.execution_date_offset
        first_buy_index = int(self._calendar.get_loc(signal_start)) + offset
        last_buy_index = int(self._calendar.get_loc(signal_end)) + offset
        if last_buy_index >= len(self._calendar):
            raise ValueError("交易日历未覆盖最后信号对应的买入日")
        first_buy_date = self._calendar[first_buy_index]
        last_buy_date = self._calendar[last_buy_index]
        settlement_end = self._calendar[
            min(last_buy_index + self._config.max_holding_days, len(self._calendar) - 1)
        ]
        if self._config.settlement_end_date is not None:
            cutoff = pd.Timestamp(self._config.settlement_end_date)
            if cutoff < last_buy_date:
                raise ValueError("结算截止日不能早于最后买入日")
            settlement_end = min(settlement_end, cutoff)
        simulation_dates = self._calendar[
            (self._calendar >= first_buy_date) & (self._calendar <= settlement_end)
        ]
        codes = sorted(self._predictions["instrument"].map(to_market_code).unique())
        set_log_context(progress="0/-", target="回测行情")
        LOGGER.info("加载回测行情：股票数=%d", len(codes))
        self._load_market(codes)

        cash = self._config.initial_cash
        positions: list[Position] = []
        trades: list[dict[str, object]] = []
        rejects: list[dict[str, object]] = []
        equity_rows: list[dict[str, object]] = []
        realized_gross_profit = 0.0
        realized_net_profit = 0.0
        retained_days = 0

        total_dates = len(simulation_dates)
        set_log_context(progress="0/-", target="逐日模拟")
        LOGGER.info("开始逐日模拟：交易日数上限=%d", total_dates)
        for index, timestamp in enumerate(simulation_dates, start=1):
            trade_date = timestamp.date()
            prediction_timestamp = self._prediction_timestamp(timestamp)
            candidates = ranked.get(prediction_timestamp)
            sold_instruments: set[str] = set()
            retained_positions: list[Position] = []
            for position in positions:
                if trade_date <= position.buy_date:
                    retained_positions.append(position)
                    continue
                holding_days = self._holding_trade_days(position.buy_date, trade_date)
                decision_rank = (
                    self._position_decision_rank(candidates, position.instrument)
                    if self._model_spec.strategy.holding_policy != "FIXED_NEXT_TRADING_DAY"
                    else None
                )
                exit_decision = self._position_exit_decision(
                    position, holding_days, decision_rank
                )
                if not exit_decision.should_exit:
                    retained_days += 1
                    retained_positions.append(position)
                    continue
                sale, reject_reason = self._try_sell(position, trade_date)
                if sale is None:
                    rejects.append(_reject_record(
                        trade_date, position.instrument, reject_reason or "SELL_UNAVAILABLE"
                    ))
                    retained_positions.append(position)
                    continue
                cash += sale["sellNotional"]
                trade = _trade_record(
                    position, sale, decision_rank, holding_days, exit_decision.reason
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
                cost_capital = cash + sum(position.buy_notional for position in positions)
                remaining_slots = self._position_slots - len(positions)
                budget = min(
                    cash / remaining_slots,
                    cost_capital * self._max_position_fraction,
                )
                purchase, candidate_rejects = self._try_buy(
                    available, prediction_timestamp.date(), trade_date,
                    budget, sold_instruments,
                )
                rejects.extend(candidate_rejects)
                if purchase is None:
                    break
                position, notional = purchase
                positions.append(position)
                cash -= notional

            market_value = sum(self._market_value(position, trade_date) for position in positions)
            equity_rows.append({
                "tradeDate": trade_date.isoformat(),
                "cash": cash,
                "marketValue": market_value,
                "equity": cash + market_value,
                "realizedEquity": self._config.initial_cash + realized_gross_profit,
                "realizedGrossEquity": self._config.initial_cash + realized_gross_profit,
                "realizedNetEquity": self._config.initial_cash + realized_net_profit,
                "instrument": ",".join(position.instrument for position in positions) or None,
                "quantity": sum(position.quantity for position in positions),
            })
            finished = timestamp >= last_buy_date and not positions
            if finished or should_log_progress(index, total_dates):
                set_log_context(progress=f"{index}/{total_dates}", target=str(trade_date))
                LOGGER.info(
                    "回测状态：权益=%.2f；已平仓=%d；拒绝=%d",
                    equity_rows[-1]["equity"], len(trades), len(rejects),
                )
            if finished:
                break

        set_log_context(progress="-/-", target="收益汇总")
        monthly_performance = self._monthly_performance(
            trades, equity_rows,
            evaluation_start=first_buy_date.date(),
            evaluation_end=last_buy_date.date(),
        )
        summary = self._summary(
            trades, rejects, equity_rows, monthly_performance,
            equity_rows[-1]["equity"], positions, retained_days,
        )
        summary["simulationPeriod"] = {
            "signalStart": signal_start.date().isoformat(),
            "signalEnd": signal_end.date().isoformat(),
            "lastBuyDate": last_buy_date.date().isoformat(),
            "settlementEnd": settlement_end.date().isoformat(),
            "actualEnd": equity_rows[-1]["tradeDate"],
        }
        set_log_context(progress="-/-", target=str(artifact_dir))
        LOGGER.info("开始写入回测制品")
        artifact_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame.from_records(trades).to_parquet(artifact_dir / "trades.parquet", index=False)
        pd.DataFrame.from_records(rejects).to_parquet(artifact_dir / "rejects.parquet", index=False)
        pd.DataFrame.from_records(equity_rows).to_parquet(artifact_dir / "daily_equity.parquet", index=False)
        (artifact_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return summary

    def _load_market(self, codes: list[str]) -> None:
        missing_codes = [code for code in codes if code not in self._daily]
        if not missing_codes:
            LOGGER.info("复用回测行情缓存：股票数=%d", len(codes))
            return
        total_codes = len(missing_codes)
        for index, code in enumerate(missing_codes, start=1):
            daily = self._market_store.read_daily_history(code).set_index("trade_date")
            volume = pd.to_numeric(daily["volume"], errors="coerce")
            amount = pd.to_numeric(daily["amount"], errors="coerce")
            daily["vwap"] = (amount / volume).where(volume > 0)
            self._daily[code] = daily
            self._signal_tradable[code] = tradable_days(
                daily, code, 0.0, float("inf"),
                self._config.limit_down_lookback_days, self._config.max_recent_limit_downs,
            )
            if self._model_spec.strategy.price_benchmark == "window-vwap":
                windows = self._market_store.read_minute_summaries(
                    code, self._calendar.min().date(), self._calendar.max().date()
                )
                self._windows[code] = (
                    windows.set_index("trade_date")
                    if not windows.empty
                    else pd.DataFrame()
                )
                if not windows.empty:
                    require_window_contract(self._windows[code])
                    for side in ("buy", "sell", "pm_sell"):
                        self._windows[code][f"{side}_benchmark_valid"] = window_benchmark_valid(
                            self._windows[code], daily, side
                        )
            if self._model_spec.data_level == "L3":
                morning = self._market_store.read_minute1_morning_summaries(code)
                self._morning[code] = (
                    morning.set_index("trade_date")
                    if not morning.empty
                    else pd.DataFrame()
                )
            if should_log_progress(index, total_codes):
                set_log_context(progress=f"{index}/{total_codes}", target=code)
                LOGGER.info("回测行情加载完成")

    def _tradable_rankings(self) -> dict[pd.Timestamp, pd.DataFrame]:
        """保留完整平滑排名；权限、行情和资金过滤只在交易决策层执行。"""
        frame = self._predictions.assign(
            instrument=self._predictions["instrument"].map(normalize_instrument)
        )
        return {
            pd.Timestamp(day): group.sort_values(
                [self._ranking_column, "instrument"], ascending=[True, True]
            )
            .reset_index(drop=True)
            for day, group in frame.groupby("datetime", sort=True)
        }

    def _try_buy(
        self,
        candidates: pd.DataFrame,
        prediction_date: date,
        buy_date: date,
        cash: float,
        excluded_instruments: set[str],
    ) -> tuple[tuple[Position, float] | None, list[dict[str, object]]]:
        rejects: list[dict[str, object]] = []
        for rank, row in enumerate(candidates.itertuples(index=False), start=1):
            instrument = normalize_instrument(row.instrument)
            model_rank = int(row.model_rank)
            if instrument in excluded_instruments:
                rejects.append(
                    _reject_record(
                        buy_date, instrument, "SOLD_SAME_DAY", model_rank
                    )
                )
                continue
            code = to_market_code(instrument)
            reason = self._buy_reject_reason(
                instrument, code, prediction_date, buy_date
            )
            if reason is not None:
                rejects.append(
                    _reject_record(buy_date, instrument, reason, model_rank)
                )
                continue
            buy_price = self._buy_benchmark(code, buy_date) * (
                1.0 + self._config.slippage_bps / 10_000.0
            )
            quantity, fees = self._affordable_quantity(cash, buy_price)
            if quantity <= 0:
                rejects.append(
                    _reject_record(
                        buy_date, instrument, "INSUFFICIENT_CASH", model_rank
                    )
                )
                continue
            notional = buy_price * quantity
            position = Position(
                instrument=instrument,
                quantity=quantity,
                buy_date=buy_date,
                buy_price=buy_price,
                buy_notional=notional,
                buy_fees=fees,
                model_rank=model_rank,
                executable_rank=1,
                target_holding_days=(
                    self._predicted_holding_days(row)
                    if self._model_spec.data_level == "L2"
                    else 1
                ),
                source_model_hash=getattr(row, "source_model_hash", None),
                source_window_id=getattr(row, "source_window_id", None),
            )
            return (position, notional), rejects
        return None, rejects

    @staticmethod
    def _position_decision_rank(
        candidates: pd.DataFrame | None,
        position_instrument: str,
    ) -> int | None:
        target = normalize_instrument(position_instrument)
        if candidates is None:
            return None
        for rank, row in enumerate(candidates.itertuples(index=False), start=1):
            if normalize_instrument(row.instrument) == target:
                return rank
        return None

    def _position_exit_decision(
        self,
        position: Position,
        holding_days: int,
        decision_rank: int | None,
    ) -> PositionExitDecision:
        dynamic_horizon = (
            self._model_spec.data_level == "L2"
            and "dynamic-holding-value" in self._model_spec.strategy.label_contract
        )
        decision = decide_position_exit(
            holding_policy=self._model_spec.strategy.holding_policy,
            holding_days=holding_days,
            available_quantity=position.quantity,
            decision_rank=decision_rank,
            grace_days_used=position.rank_grace_days_used,
            retain_rank_limit=self._config.retain_rank_limit,
            fallback_retain_rank_limit=self._config.fallback_retain_rank_limit,
            rank_grace_days=self._config.rank_grace_days,
            max_holding_days=self._config.max_holding_days,
            target_holding_days=(
                position.target_holding_days if dynamic_horizon else None
            ),
        )
        position.rank_grace_days_used = decision.grace_days_used
        return decision

    @staticmethod
    def _predicted_holding_days(row: object) -> int:
        values = [
            float(getattr(row, f"score_h{horizon}", float("nan")))
            for horizon in (1, 2, 3)
        ]
        valid = [index for index, value in enumerate(values, start=1) if pd.notna(value)]
        return max(valid, key=lambda index: values[index - 1]) if valid else 1

    def _buy_reject_reason(
        self,
        instrument: str,
        code: str,
        prediction_date: date,
        buy_date: date,
    ) -> str | None:
        cache_key = (instrument, code, prediction_date, buy_date)
        if cache_key not in self._buy_reject_cache:
            self._buy_reject_cache[cache_key] = self._uncached_buy_reject_reason(
                instrument, code, prediction_date, buy_date
            )
        return self._buy_reject_cache[cache_key]

    def _uncached_buy_reject_reason(
        self,
        instrument: str,
        code: str,
        prediction_date: date,
        buy_date: date,
    ) -> str | None:
        if self._config.allowed_prefixes and not any(
            instrument.startswith(prefix) for prefix in self._config.allowed_prefixes
        ):
            return "PREFIX_NOT_ALLOWED"
        out_date = self._out_dates.get(instrument)
        if out_date is not None and out_date < buy_date:
            return "OUTSIDE_LISTING_RANGE"
        decision_daily_date = prediction_date
        reference_price: float | None = None
        if self._model_spec.data_level == "L3":
            previous = self._previous_calendar_day(pd.Timestamp(buy_date))
            if previous is None:
                return "PREDICTION_DAY_DATA_MISSING"
            decision_daily_date = previous.date()
            morning = self._window_row(self._morning[code], buy_date)
            if (
                morning is None
                or not bool(morning["minute1_complete"])
                or str(morning["feature_contract"])
                != MINUTE1_MORNING_FEATURE_CONTRACT
            ):
                return "MORNING_WINDOW_INCOMPLETE"
            reference_price = float(morning["close"])
        prediction = self._daily_row(code, decision_daily_date)
        if prediction is None:
            return "PREDICTION_DAY_DATA_MISSING"
        if str(prediction["tradestatus"]) != "1":
            return "PREDICTION_DAY_UNTRADABLE"
        if str(prediction["is_st"]) == "1":
            return "ST_EXCLUDED"
        if reference_price is None:
            reference_price = float(prediction["close"])
        if not self._config.min_price <= reference_price <= self._config.max_price:
            return "PRICE_OUT_OF_RANGE"
        if not bool(self._signal_tradable[code].get(pd.Timestamp(decision_daily_date), False)):
            return "RECENT_LIMIT_DOWNS"
        buy_daily = self._daily_row(code, buy_date)
        if buy_daily is None:
            return "BUY_DAY_DATA_MISSING"
        if str(buy_daily["tradestatus"]) != "1":
            return "SUSPENDED"
        if self._model_spec.strategy.price_benchmark == "window-vwap":
            window = self._window_row(self._windows[code], buy_date)
            if window is None or not bool(window["buy_complete"]):
                return "BUY_WINDOW_INCOMPLETE"
            if not bool(window["buy_benchmark_valid"]):
                return "BUY_WINDOW_INVALID"
            if _buy_locked_at_limit(code, buy_daily, window):
                return "LIMIT_UP_LOCKED"
        else:
            if _buy_locked_at_limit(code, buy_daily, buy_daily, "low"):
                return "LIMIT_UP_LOCKED"
            if not float(buy_daily["vwap"]) > 0:
                return "BUY_DAILY_VWAP_MISSING"
        return None

    def _try_sell(
        self, position: Position, sell_date: date
    ) -> tuple[dict[str, float] | None, str | None]:
        code = to_market_code(position.instrument)
        daily = self._daily_row(code, sell_date)
        if daily is None:
            return None, "SELL_DAY_DATA_MISSING"
        if str(daily["tradestatus"]) != "1":
            return None, "SELL_DAY_SUSPENDED"
        if self._model_spec.strategy.price_benchmark == "window-vwap":
            window = self._window_row(self._windows[code], sell_date)
            prefix = "pm_sell" if self._model_spec.data_level == "L3" else "sell"
            if window is None or not bool(window[f"{prefix}_complete"]):
                return None, "SELL_WINDOW_INCOMPLETE"
            if not bool(window[f"{prefix}_benchmark_valid"]):
                return None, "SELL_WINDOW_INVALID"
            if _sell_locked_at_limit(code, daily, window, f"{prefix}_high"):
                return None, "LIMIT_DOWN_LOCKED"
            benchmark = float(window[f"{prefix}_vwap"])
        else:
            if _sell_locked_at_limit(code, daily, daily, "high"):
                return None, "LIMIT_DOWN_LOCKED"
            benchmark = float(daily["vwap"])
            if not benchmark > 0:
                return None, "SELL_DAILY_VWAP_MISSING"
        sell_price = benchmark * (
            1.0 - self._config.slippage_bps / 10_000.0
        )
        sell_notional = sell_price * position.quantity
        sell_fees = self._sell_fees(position.quantity)
        return (
            {
                "sellDate": sell_date,
                "sellPrice": sell_price,
                "sellNotional": sell_notional,
                "sellFees": sell_fees,
                "netProceeds": sell_notional - sell_fees,
            },
            None,
        )

    def _buy_benchmark(self, code: str, buy_date: date) -> float:
        if self._model_spec.strategy.price_benchmark == "daily-vwap":
            return float(self._daily_row(code, buy_date)["vwap"])
        return float(self._window_row(self._windows[code], buy_date)["buy_vwap"])

    def _affordable_quantity(self, cash: float, price: float) -> tuple[int, float]:
        quantity = math.floor(cash / (price * self._config.lot_size)) * self._config.lot_size
        fees = self._buy_fees(quantity) if quantity > 0 else 0.0
        return quantity, fees

    def _buy_fees(self, quantity: int) -> float:
        return self._order_fees(quantity, self._config.buy_slices)

    def _sell_fees(self, quantity: int) -> float:
        return self._order_fees(quantity, self._config.sell_slices)

    def _order_fees(self, quantity: int, max_slices: int) -> float:
        slices = min(max_slices, quantity // self._config.lot_size)
        return _money(self._config.order_fee * slices)

    def _market_value(self, position: Position | None, trade_date: date) -> float:
        if position is None:
            return 0.0
        history = self._daily[to_market_code(position.instrument)]
        available = history.loc[history.index <= pd.Timestamp(trade_date)]
        if available.empty:
            return position.buy_notional
        return float(available.iloc[-1]["close"]) * position.quantity

    def _daily_row(self, code: str, trade_date: date) -> pd.Series | None:
        return self._window_row(self._daily[code], trade_date)

    @staticmethod
    def _window_row(frame: pd.DataFrame, trade_date: date) -> pd.Series | None:
        timestamp = pd.Timestamp(trade_date)
        if timestamp not in frame.index:
            return None
        row = frame.loc[timestamp]
        return row.iloc[0] if isinstance(row, pd.DataFrame) else row

    def _previous_calendar_day(self, timestamp: pd.Timestamp) -> pd.Timestamp | None:
        index = self._calendar.get_loc(timestamp)
        return self._calendar[index - 1] if index > 0 else None

    def _prediction_timestamp(
        self, execution_timestamp: pd.Timestamp
    ) -> pd.Timestamp | None:
        offset = self._model_spec.strategy.execution_date_offset
        position = int(self._calendar.get_indexer([execution_timestamp])[0])
        if position < 0 or position < offset:
            return None
        return self._calendar[position - offset]

    def _holding_trade_days(self, buy_date: date, trade_date: date) -> int:
        return int(
            (
                (self._calendar > pd.Timestamp(buy_date))
                & (self._calendar <= pd.Timestamp(trade_date))
            ).sum()
        )

    def _summary(
        self,
        trades: list[dict[str, object]],
        rejects: list[dict[str, object]],
        equity_rows: list[dict[str, object]],
        monthly_performance: list[dict[str, object]],
        mark_to_market_equity: float,
        open_positions: list[Position],
        retained_days: int,
    ) -> dict[str, object]:
        total_fees = sum(
            float(trade["buyFees"]) + float(trade["sellFees"])
            for trade in trades
        )
        total_buy_notional = sum(float(trade["buyNotional"]) for trade in trades)
        total_sell_notional = sum(float(trade["sellNotional"]) for trade in trades)
        net_profit = sum(float(trade["netPnl"]) for trade in trades)
        gross_profit = sum(float(trade["grossPnl"]) for trade in trades)
        gross_equity = pd.Series(
            [self._config.initial_cash]
            + [row["realizedGrossEquity"] for row in equity_rows],
            dtype="float64",
        )
        net_equity = pd.Series(
            [self._config.initial_cash]
            + [row["realizedNetEquity"] for row in equity_rows],
            dtype="float64",
        )
        gross_drawdown = (
            gross_equity / gross_equity.cummax() - 1.0
            if not gross_equity.empty
            else pd.Series(dtype=float)
        )
        net_drawdown = (
            net_equity / net_equity.cummax() - 1.0
            if not net_equity.empty
            else pd.Series(dtype=float)
        )
        daily_returns = gross_equity.pct_change().dropna()
        wins = sum(1 for trade in trades if float(trade["grossPnl"]) > 0)
        reject_counts = pd.Series([row["reason"] for row in rejects]).value_counts().to_dict()
        capital_utilization = [
            float(row["marketValue"]) / float(row["equity"])
            for row in equity_rows if float(row["equity"]) > 0
        ]
        return {
            "config": asdict(self._config),
            "timeContractVersion": TRADING_TIME_CONTRACT,
            "engineContractVersion": BACKTEST_ENGINE_CONTRACT_VERSION,
            "performanceContractVersion": PERFORMANCE_CONTRACT_VERSION,
            "timeContract": trading_time_contract(self._model_spec),
            "simulationType": "window-vwap-benchmark",
            "sameDayRebuyAllowed": False,
            "rankingSource": "FULL_CROSS_SECTIONAL_RANK",
            "candidateSelection": "SEQUENTIAL_EXECUTABLE_SCAN",
            "buyCandidateSelection": "EXECUTABLE_POOL_RANKED",
            "executionLimitations": (
                "窗口VWAP基准，并非逐分钟成交回放；不模拟盘口排队、部分成交和撤单。"
            ),
            "initialCash": self._config.initial_cash,
            "finalEquity": _money(self._config.initial_cash + gross_profit),
            "realizedGrossEquity": _money(self._config.initial_cash + gross_profit),
            "realizedNetEquity": _money(self._config.initial_cash + net_profit),
            "markToMarketEquity": _money(mark_to_market_equity),
            "netProfit": _money(net_profit),
            "netReturn": net_profit / self._config.initial_cash,
            "grossProfitBeforeFees": _money(gross_profit),
            "grossReturnBeforeFees": gross_profit / self._config.initial_cash,
            "feeDrag": total_fees / self._config.initial_cash,
            "closedTrades": len(trades),
            "retainedDays": retained_days,
            "averageHoldingDays": (
                sum(int(trade["holdingDays"]) for trade in trades) / len(trades)
                if trades
                else 0.0
            ),
            "winRate": wins / len(trades) if trades else 0.0,
            "positiveDailyRate": float((daily_returns > 0).mean()) if not daily_returns.empty else 0.0,
            "maxDrawdown": float(gross_drawdown.min()) if not gross_drawdown.empty else 0.0,
            "netMaxDrawdown": float(net_drawdown.min()) if not net_drawdown.empty else 0.0,
            "totalFees": _money(total_fees),
            "totalBuyNotional": _money(total_buy_notional),
            "totalSellNotional": _money(total_sell_notional),
            "turnover": (total_buy_notional + total_sell_notional) / self._config.initial_cash,
            "monthlyPerformance": monthly_performance,
            "monthlyReturnStability": _monthly_return_stability(monthly_performance),
            "openPositions": [_position_record(position) for position in open_positions],
            "optimizationConfig": {
                "rankingColumn": self._ranking_column,
                "positionSlots": self._position_slots,
                "maxPositionFraction": self._max_position_fraction,
                "rankWeights": list(self._rank_weights) if self._rank_weights is not None else None,
            },
            "averageCapitalUtilization": (
                sum(capital_utilization) / len(capital_utilization)
                if capital_utilization else 0.0
            ),
            "rejectCounts": reject_counts,
        }

    def _monthly_performance(
        self,
        trades: list[dict[str, object]],
        equity_rows: list[dict[str, object]],
        *,
        evaluation_start: date,
        evaluation_end: date,
    ) -> list[dict[str, object]]:
        if not equity_rows:
            return []
        first_index = int(self._calendar.get_loc(pd.Timestamp(evaluation_start)))
        last_index = int(self._calendar.get_loc(pd.Timestamp(evaluation_end)))
        if first_index > 0 and self._calendar[first_index - 1].month != evaluation_start.month:
            evaluation_start = evaluation_start.replace(day=1)
        if (
            last_index + 1 < len(self._calendar)
            and self._calendar[last_index + 1].month != evaluation_end.month
        ):
            evaluation_end = (pd.Timestamp(evaluation_end) + pd.offsets.MonthEnd(0)).date()
        end_date = max(
            date.fromisoformat(str(equity_rows[-1]["tradeDate"])), evaluation_end
        )
        rows = monthly_realized_performance(
            [
                RealizedProfit(
                    sell_date=date.fromisoformat(str(trade["sellDate"])),
                    gross_profit=Decimal(str(trade["grossPnl"])),
                    net_profit=Decimal(str(trade["netPnl"])),
                    cost_basis=Decimal(str(trade["buyNotional"])),
                    buy_fees=Decimal(str(trade["buyFees"])),
                )
                for trade in trades
            ],
            evaluation_start,
            end_date,
            Decimal(str(self._config.initial_cash)),
        )
        for row in rows:
            month_start = date.fromisoformat(f"{row['month']}-01")
            month_end = (pd.Timestamp(month_start) + pd.offsets.MonthEnd(0)).date()
            row["complete"] = evaluation_start <= month_start and month_end <= evaluation_end
        return rows


def run_portfolio_backtest(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    artifact_dir: Path,
    initial_cash: Decimal | int | float,
    qlib_dir: Path | None = None,
    fallback_retain_rank_limit: int = 20,
    rank_grace_days: int = 1,
    slippage_bps: float = 0.0,
    order_fee: float | None = 0.0,
) -> dict[str, object]:
    """使用统一交易配置执行一个资金档位的组合回测。"""
    backtest_config = BacktestConfig(
        initial_cash=float(initial_cash),
        min_price=config.trading_min_price,
        max_price=config.trading_max_price,
        order_fee=0.0 if order_fee is None else float(order_fee),
        slippage_bps=float(slippage_bps),
        allowed_prefixes=config.trading_allowed_prefixes,
        retain_rank_limit=config.retain_rank_limit,
        fallback_retain_rank_limit=fallback_retain_rank_limit,
        rank_grace_days=rank_grace_days,
        max_holding_days=config.trading_max_holding_days,
        limit_down_lookback_days=config.trading_limit_down_lookback_days,
        max_recent_limit_downs=config.trading_max_recent_limit_downs,
    )
    return PortfolioBacktester(
        ParquetMarketStore(config.market_dir),
        (qlib_dir or config.prepared_dir) / "calendars" / "day.txt",
        model_dir / "test_predictions.parquet",
        backtest_config,
        model_spec=spec,
    ).run(artifact_dir)


def _buy_locked_at_limit(
    code: str,
    daily: pd.Series,
    window: pd.Series,
    low_field: str = "buy_low",
) -> bool:
    upper_limit = limit_price(float(daily["preclose"]), limit_rate(code, daily), 1)
    return float(window[low_field]) >= upper_limit - 0.001


def _sell_locked_at_limit(
    code: str,
    daily: pd.Series,
    window: pd.Series,
    high_field: str = "sell_high",
) -> bool:
    lower_limit = limit_price(float(daily["preclose"]), limit_rate(code, daily), -1)
    return float(window[high_field]) <= lower_limit + 0.001


def _trade_record(
    position: Position,
    sale: dict[str, float],
    decision_rank: int | None,
    holding_days: int,
    exit_reason: str,
) -> dict[str, object]:
    gross_pnl = sale["sellNotional"] - position.buy_notional
    net_pnl = sale["netProceeds"] - position.buy_notional - position.buy_fees
    return {
        "instrument": position.instrument,
        "sourceModelHash": position.source_model_hash,
        "sourceWindowId": position.source_window_id,
        "modelRank": position.model_rank,
        "entryExecutableRank": position.executable_rank,
        "exitDecisionRank": decision_rank,
        "exitReason": exit_reason,
        "buyDate": position.buy_date.isoformat(),
        "sellDate": sale["sellDate"].isoformat(),
        "quantity": position.quantity,
        "buyPrice": position.buy_price,
        "sellPrice": sale["sellPrice"],
        "buyNotional": position.buy_notional,
        "sellNotional": sale["sellNotional"],
        "buyFees": position.buy_fees,
        "sellFees": sale["sellFees"],
        "grossPnl": gross_pnl,
        "netPnl": net_pnl,
        "grossReturn": gross_pnl / position.buy_notional,
        "netReturn": net_pnl / (position.buy_notional + position.buy_fees),
        "holdingDays": holding_days,
    }


def _reject_record(
    trade_date: date, instrument: str, reason: str, model_rank: int | None = None
) -> dict[str, object]:
    return {
        "tradeDate": trade_date.isoformat(),
        "instrument": instrument,
        "modelRank": model_rank,
        "reason": reason,
    }


def _position_record(position: Position) -> dict[str, object]:
    return {
        "instrument": position.instrument,
        "sourceModelHash": position.source_model_hash,
        "sourceWindowId": position.source_window_id,
        "quantity": position.quantity,
        "buyDate": position.buy_date.isoformat(),
        "buyPrice": position.buy_price,
        "buyNotional": position.buy_notional,
        "buyFees": position.buy_fees,
        "modelRank": position.model_rank,
        "executableRank": position.executable_rank,
        "targetHoldingDays": position.target_holding_days,
        "rankGraceDaysUsed": position.rank_grace_days_used,
    }


def _money(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _monthly_return_stability(
    monthly_performance: list[dict[str, object]],
) -> dict[str, object]:
    monthly_performance = [
        row for row in monthly_performance
        if row.get("complete") and row.get("realizedGrossMonthlyReturn") is not None
    ]
    returns = pd.Series(
        [float(row["realizedGrossMonthlyReturn"]) for row in monthly_performance],
        dtype="float64",
    )
    if returns.empty:
        return {
            "score": 0.0,
            "averageMonthlyReturn": 0.0,
            "monthlyReturnVolatility": 0.0,
            "positiveMonthRate": 0.0,
            "maxConsecutiveLossMonths": 0,
            "bestMonth": None,
            "worstMonth": None,
            "definition": "平均月毛收益率 / 月毛收益率总体标准差",
        }
    average_return = float(returns.mean())
    volatility = float(returns.std(ddof=0))
    loss_streak = 0
    max_loss_streak = 0
    for value in returns:
        loss_streak = loss_streak + 1 if value < 0 else 0
        max_loss_streak = max(max_loss_streak, loss_streak)
    best_index = int(returns.idxmax())
    worst_index = int(returns.idxmin())
    return {
        "score": average_return / volatility if volatility > 0 else 0.0,
        "averageMonthlyReturn": average_return,
        "monthlyReturnVolatility": volatility,
        "positiveMonthRate": float((returns > 0).mean()),
        "maxConsecutiveLossMonths": max_loss_streak,
        "bestMonth": monthly_performance[best_index]["month"],
        "worstMonth": monthly_performance[worst_index]["month"],
        "definition": "平均月毛收益率 / 月毛收益率总体标准差",
    }


def backtest_artifact_valid(
    directory: Path,
    *,
    initial_cash: float | None = None,
    retain_rank_limit: int | None = None,
    fallback_retain_rank_limit: int | None = None,
    rank_grace_days: int | None = None,
    max_holding_days: int | None = None,
    slippage_bps: float | None = None,
    order_fee: float | None = None,
    limit_down_lookback_days: int | None = None,
    max_recent_limit_downs: int | None = None,
    position_slots: int | None = None,
    max_position_fraction: float | None = None,
) -> bool:
    """检查回测摘要、交易、拒绝和权益制品是否完整。"""
    required = (
        directory / "summary.json",
        directory / "trades.parquet",
        directory / "rejects.parquet",
        directory / "daily_equity.parquet",
    )
    if not all(path.is_file() for path in required):
        return False
    try:
        summary = read_backtest_summary(directory)
        equity = pd.read_parquet(directory / "daily_equity.parquet")
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    required_summary = {
        "grossReturnBeforeFees",
        "realizedGrossEquity",
        "realizedNetEquity",
        "retainedDays",
        "averageHoldingDays",
        "netMaxDrawdown",
        "monthlyPerformance",
        "monthlyReturnStability",
        "sameDayRebuyAllowed",
        "rankingSource",
        "candidateSelection",
        "buyCandidateSelection",
        "engineContractVersion",
        "openPositions",
        "simulationPeriod",
        "optimizationConfig",
    }
    required_equity = {"realizedGrossEquity", "realizedNetEquity"}
    config = summary.get("config")
    optimization_config = summary.get("optimizationConfig")
    if (
        summary.get("timeContractVersion") != TRADING_TIME_CONTRACT
        or summary.get("engineContractVersion") != BACKTEST_ENGINE_CONTRACT_VERSION
        or summary.get("performanceContractVersion") != PERFORMANCE_CONTRACT_VERSION
        or summary.get("simulationType") != "window-vwap-benchmark"
        or summary.get("sameDayRebuyAllowed") is not False
        or summary.get("rankingSource") != "FULL_CROSS_SECTIONAL_RANK"
        or summary.get("candidateSelection") != "SEQUENTIAL_EXECUTABLE_SCAN"
        or summary.get("buyCandidateSelection")
        != "EXECUTABLE_POOL_RANKED"
        or not required_summary.issubset(summary)
        or not required_equity.issubset(equity.columns)
        or not isinstance(config, dict)
        or not isinstance(optimization_config, dict)
        or not isinstance(summary.get("openPositions"), list)
        or not isinstance(summary.get("simulationPeriod"), dict)
        or not {"signalStart", "signalEnd", "lastBuyDate", "settlementEnd", "actualEnd"}.issubset(summary["simulationPeriod"])
        or equity.empty
    ):
        return False
    if initial_cash is not None and float(summary.get("initialCash", 0)) != float(
        initial_cash
    ):
        return False
    if (
        retain_rank_limit is not None
        and int(config.get("retain_rank_limit", 0)) != retain_rank_limit
    ):
        return False
    if (
        fallback_retain_rank_limit is not None
        and int(config.get("fallback_retain_rank_limit", 0))
        != fallback_retain_rank_limit
    ):
        return False
    if (
        rank_grace_days is not None
        and int(config.get("rank_grace_days", -1)) != rank_grace_days
    ):
        return False
    if (
        max_holding_days is not None
        and int(config.get("max_holding_days", 0)) != max_holding_days
    ):
        return False
    if (
        limit_down_lookback_days is not None
        and int(config.get("limit_down_lookback_days", 0))
        != limit_down_lookback_days
    ):
        return False
    if (
        max_recent_limit_downs is not None
        and int(config.get("max_recent_limit_downs", -1))
        != max_recent_limit_downs
    ):
        return False
    if (
        slippage_bps is not None
        and float(config.get("slippage_bps", -1.0)) != float(slippage_bps)
    ):
        return False
    if (
        order_fee is not None
        and float(config.get("order_fee", -1.0)) != float(order_fee)
    ):
        return False
    if position_slots is not None and (
        not isinstance(optimization_config, dict)
        or int(optimization_config.get("positionSlots", 0)) != position_slots
    ):
        return False
    if max_position_fraction is not None and (
        not isinstance(optimization_config, dict)
        or float(optimization_config.get("maxPositionFraction", -1.0))
        != float(max_position_fraction)
    ):
        return False
    return True


def read_backtest_summary(directory: Path) -> dict[str, object]:
    """读取模型回测摘要。"""
    return json.loads((directory / "summary.json").read_text(encoding="utf-8"))

# AI_GENERATE_END------13-------------- -------------------------------
