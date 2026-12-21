# AI_GENERATE_START--------------------- ------------------------------------------

from __future__ import annotations

import logging
import shutil
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from qlib.contrib.data.handler import Alpha158
from qlib.contrib.data.loader import Alpha158DL
from qlib.data.dataset.processor import Processor

from stock_trading.market.domain import normalize_instrument, trade_dates
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.market.transform import (
    MINUTE1_FEATURE_FIELDS,
    MINUTE1_MORNING_FEATURE_CONTRACT,
    MINUTE5_FEATURE_FIELDS,
    require_window_contract,
)
from stock_trading.utils.logging_utils import set_log_context, should_log_progress
from stock_trading.research.config import (
    MIN_QLIB_TRADING_DAYS,
    ModelSpec,
    PredictionModelSpec,
    expected_qlib_contract,
)

LOGGER = logging.getLogger(__name__)

BASIC_FEATURE_FIELDS = (
    "turnover_rate",
    "volume_ratio",
    "log_circulating_market_value",
    "signed_log_pe_ttm",
    "signed_log_pb_mrq",
    "signed_log_ps_ttm",
    "signed_log_pcf_ncf_ttm",
)
TUSHARE_DIRECTION_BASIC_FEATURE_FIELDS = (
    "turnover_rate",
    "volume_ratio",
    "log_circulating_market_value",
    "signed_log_pe_ttm",
    "signed_log_pb_mrq",
    "signed_log_ps_ttm",
)


def prediction_basic_features(feature_contract: str) -> tuple[str, ...]:
    if feature_contract == "alpha158-daily-basic-no-pcf-v1":
        return TUSHARE_DIRECTION_BASIC_FEATURE_FIELDS
    raise ValueError(f"不支持的预测特征合同：{feature_contract}")


TRADABILITY_FEATURE_FIELDS = (
    "distance_to_upper_limit",
    "daily_gap_return",
    "daily_range",
    "daily_close_location",
    "limit_up_count_5",
    "limit_up_count_10",
    "limit_down_count_10",
    "locked_limit_up_today",
    "log_daily_amount",
)


class DailyAlpha158(Alpha158):
    """消费标准日线和同日已发布基础指标的 Alpha158。"""

    def get_feature_config(self):
        fields, names = super().get_feature_config()
        fields.extend(f"${field}" for field in BASIC_FEATURE_FIELDS)
        names.extend(field.upper() for field in BASIC_FEATURE_FIELDS)
        return fields, names


class DailyMinute5PathAlpha158(Alpha158):
    """权威日线 Alpha158、基础指标和 5 分钟路径特征。"""

    def __init__(self, *args, **kwargs):
        infer_processors = list(kwargs.pop("infer_processors", ()))
        infer_processors.append(Minute5CrossSectionalNormalizer())
        super().__init__(*args, infer_processors=infer_processors, **kwargs)

    def get_feature_config(self):
        fields, names = Alpha158DL.get_feature_config(
            {
                "kbar": {},
                "price": {
                    "windows": [0],
                    "feature": ["OPEN", "HIGH", "LOW", "VWAP"],
                },
                "rolling": {},
            }
        )
        extra_fields = BASIC_FEATURE_FIELDS + MINUTE5_FEATURE_FIELDS
        fields.extend(f"${field}" for field in extra_fields)
        names.extend(field.upper() for field in extra_fields)
        return fields, names


class DailyMinute5TradabilityAlpha158(Alpha158):
    """日线、分钟路径和仅依赖排名日事实的可成交性特征。"""

    def __init__(self, *args, **kwargs):
        infer_processors = list(kwargs.pop("infer_processors", ()))
        infer_processors.append(TradabilityCrossSectionalNormalizer())
        super().__init__(*args, infer_processors=infer_processors, **kwargs)

    def get_feature_config(self):
        fields, names = Alpha158DL.get_feature_config(
            {
                "kbar": {},
                "price": {
                    "windows": [0],
                    "feature": ["OPEN", "HIGH", "LOW", "VWAP"],
                },
                "rolling": {},
            }
        )
        extra_fields = (
            BASIC_FEATURE_FIELDS
            + MINUTE5_FEATURE_FIELDS
            + TRADABILITY_FEATURE_FIELDS
        )
        fields.extend(f"${field}" for field in extra_fields)
        names.extend(field.upper() for field in extra_fields)
        return fields, names


class Minute5CrossSectionalNormalizer(Processor):
    """按交易日稳健标准化分钟路径字段，避免极端值主导模型。"""

    _FIELDS = frozenset(field.upper() for field in MINUTE5_FEATURE_FIELDS)

    def __call__(self, frame: pd.DataFrame) -> pd.DataFrame:
        columns = [
            column
            for column in frame.columns
            if isinstance(column, tuple)
            and len(column) >= 2
            and column[0] == "feature"
            and str(column[-1]).upper() in self._FIELDS
        ]
        if not columns:
            return frame
        values = frame.loc[:, columns].apply(pd.to_numeric, errors="coerce")
        log_columns = [
            column
            for column in columns
            if "VOLUME" in str(column[-1]).upper()
            or "AMOUNT" in str(column[-1]).upper()
        ]
        if log_columns:
            values.loc[:, log_columns] = np.sign(values[log_columns]) * np.log1p(
                values[log_columns].abs()
            )

        normalized_array = values.to_numpy(dtype="float64", copy=True)
        datetime_values = values.index.get_level_values("datetime")
        for day in datetime_values.unique():
            positions = np.flatnonzero(datetime_values == day)
            block = normalized_array[positions, :]
            lower = np.nanquantile(block, 0.01, axis=0)
            upper = np.nanquantile(block, 0.99, axis=0)
            block = np.clip(block, lower, upper)
            order = np.argsort(np.argsort(block, axis=0), axis=0)
            counts = np.sum(np.isfinite(block), axis=0)
            normalized_array[positions, :] = (
                (order + 1) / np.maximum(counts, 1) - 0.5
            ) * 3.46
        # MultiIndex 列逐列按位置回写，避免 pandas 将整块矩阵序列化到单个单元。
        for index, column in enumerate(columns):
            frame.iloc[:, frame.columns.get_loc(column)] = normalized_array[:, index].astype(
                "float32"
            )
        return frame


class TradabilityCrossSectionalNormalizer(Minute5CrossSectionalNormalizer):
    """统一标准化分钟路径和可成交性特征。"""

    _FIELDS = frozenset(
        field.upper()
        for field in MINUTE5_FEATURE_FIELDS + TRADABILITY_FEATURE_FIELDS
    )


class Minute1MorningCrossSectionalNormalizer(Minute5CrossSectionalNormalizer):
    """按交易日稳健标准化上午分钟路径字段。"""

    _FIELDS = frozenset(field.upper() for field in MINUTE1_FEATURE_FIELDS)


class Minute1MorningPathAlpha158(Alpha158):
    """D-1 日线和基础指标叠加 D 日上午分钟路径。"""

    def __init__(self, *args, **kwargs):
        infer_processors = list(kwargs.pop("infer_processors", ()))
        infer_processors.append(Minute1MorningCrossSectionalNormalizer())
        super().__init__(*args, infer_processors=infer_processors, **kwargs)

    def get_feature_config(self):
        fields, names = Alpha158DL.get_feature_config(
            {
                "kbar": {},
                "price": {
                    "windows": [0],
                    "feature": ["OPEN", "HIGH", "LOW", "VWAP"],
                },
                "rolling": {},
            }
        )
        extra_fields = BASIC_FEATURE_FIELDS + MINUTE1_FEATURE_FIELDS
        fields.extend(f"${field}" for field in extra_fields)
        names.extend(field.upper() for field in extra_fields)
        return fields, names


def build_labels(
    observation: pd.DataFrame,
    calendar: pd.DatetimeIndex,
    spec: ModelSpec | PredictionModelSpec,
) -> pd.Series:
    """按模型目标生成标签。"""
    if observation.empty:
        return pd.Series(index=calendar, dtype="float32", name="label")
    if isinstance(spec, PredictionModelSpec):
        if spec.target_contract != "next-trading-day-close-direction-v1":
            raise ValueError(f"不支持的预测目标：{spec.target_contract}")
        close = pd.to_numeric(observation["close"], errors="coerce").reindex(calendar)
        factor = pd.to_numeric(observation["factor"], errors="coerce").reindex(calendar)
        tomorrow = close.shift(-1)
        next_factor = factor.shift(-1)
        valid = (
            np.isfinite(close) & np.isfinite(tomorrow) & close.gt(0) & tomorrow.gt(0)
            & np.isfinite(factor) & np.isfinite(next_factor)
            & factor.gt(0) & factor.eq(next_factor) & tomorrow.ne(close)
        )
        return tomorrow.gt(close).astype("float32").where(valid).rename("label")
    if spec.strategy.price_benchmark == "daily-vwap":
        return _daily_vwap_labels(observation, calendar)
    if spec.strategy.price_benchmark == "window-vwap":
        if (
            spec.strategy.execution_date_offset == 1
            and spec.strategy.sell_window == ("09:30", "11:30")
            and spec.strategy.buy_window == ("14:00", "15:00")
        ):
            if "dynamic-holding-value" in spec.strategy.label_contract:
                return _minute5_dynamic_labels(observation, calendar)
            return _minute5_window_labels(observation, calendar)
        if (
            spec.strategy.execution_date_offset == 0
            and spec.strategy.sell_window == ("13:00", "14:00")
            and spec.strategy.buy_window == ("14:00", "15:00")
        ):
            return _minute1_morning_labels(observation, calendar)
    raise ValueError(
        f"当前阶段不支持的特征与标签策略组合：{spec.data_level}/"
        f"{spec.strategy.strategy_id}"
    )


def _minute1_morning_labels(
    observation: pd.DataFrame, calendar: pd.DatetimeIndex
) -> pd.Series:
    required = {
        "minute1_complete",
        "buy_vwap",
        "pm_sell_vwap",
        "buy_complete",
        "pm_sell_complete",
        "buy_locked",
        "pm_sell_locked",
    }
    if not required.issubset(observation.columns):
        raise ValueError("L3 标签缺少上午特征、下午买入或次日下午卖出窗口")
    morning_complete = observation["minute1_complete"].reindex(calendar).fillna(False)
    buy_complete = observation["buy_complete"].reindex(calendar).fillna(False)
    sell_complete = (
        observation["pm_sell_complete"].reindex(calendar).shift(-1).fillna(False)
    )
    buy_locked = observation["buy_locked"].reindex(calendar).fillna(True)
    sell_locked = observation["pm_sell_locked"].reindex(calendar).shift(-1).fillna(True)
    buy_vwap = pd.to_numeric(
        observation["buy_vwap"], errors="coerce"
    ).reindex(calendar)
    sell_vwap = pd.to_numeric(
        observation["pm_sell_vwap"], errors="coerce"
    ).reindex(calendar).shift(-1)
    labels = (sell_vwap / buy_vwap - 1.0).where(
        morning_complete.astype(bool)
        & buy_complete.astype(bool)
        & sell_complete.astype(bool)
        & ~buy_locked.astype(bool)
        & ~sell_locked.astype(bool)
        & buy_vwap.gt(0)
        & sell_vwap.gt(0)
    )
    return labels.astype("float32").rename("label")


def _daily_vwap_labels(
    observation: pd.DataFrame, calendar: pd.DatetimeIndex
) -> pd.Series:
    if not {"amount", "volume"}.issubset(observation.columns):
        raise ValueError("L1 标签缺少 amount/volume 日线字段")
    amount = pd.to_numeric(observation["amount"], errors="coerce").reindex(calendar)
    volume = pd.to_numeric(observation["volume"], errors="coerce").reindex(calendar)
    daily_vwap = amount / volume.where(volume.gt(0))
    buy_vwap = daily_vwap.shift(-1)
    sell_vwap = daily_vwap.shift(-2)
    labels = (sell_vwap / buy_vwap - 1.0).where(
        daily_vwap.gt(0) & buy_vwap.gt(0) & sell_vwap.gt(0)
    )
    return labels.astype("float32").rename("label")


def _window_locked(
    code: str,
    daily: pd.DataFrame,
    window_price: pd.Series,
    direction: int,
) -> pd.Series:
    """窗口价格触碰涨跌停即视为该方向无法成交。"""
    rate = 0.20 if code.startswith(("sz.300", "sh.688")) else 0.10
    limit = np.floor(
        pd.to_numeric(daily["preclose"], errors="coerce").to_numpy(dtype="float64")
        * (1.0 + direction * rate)
        * 100.0
        + 0.5
        + 1e-9
    ) / 100.0
    prices = pd.to_numeric(window_price, errors="coerce").to_numpy(dtype="float64")
    touched = prices >= limit - 0.001 if direction > 0 else prices <= limit + 0.001
    return pd.Series(touched, index=daily.index)


def _attach_tradability_features(
    code: str, adjusted: pd.DataFrame, raw_daily: pd.DataFrame
) -> pd.DataFrame:
    """追加排名日已知的涨跌停、位置和流动性特征。"""
    raw = raw_daily.reindex(adjusted.index)
    preclose = pd.to_numeric(raw["preclose"], errors="coerce")
    open_price = pd.to_numeric(raw["open"], errors="coerce")
    high = pd.to_numeric(raw["high"], errors="coerce")
    low = pd.to_numeric(raw["low"], errors="coerce")
    close = pd.to_numeric(raw["close"], errors="coerce")
    amount = pd.to_numeric(raw["amount"], errors="coerce")
    board_rate = 0.20 if code.startswith(("sz.300", "sh.688")) else 0.10
    rates = np.where(raw["is_st"].astype(str).eq("1"), 0.05, board_rate)
    upper_limit = pd.Series(
        np.floor(
            preclose.to_numpy(dtype="float64")
            * (1.0 + rates)
            * 100.0
            + 0.5
            + 1e-9
        )
        / 100.0,
        index=adjusted.index,
    )
    lower_limit = pd.Series(
        np.floor(
            preclose.to_numpy(dtype="float64")
            * (1.0 - rates)
            * 100.0
            + 0.5
            + 1e-9
        )
        / 100.0,
        index=adjusted.index,
    )
    limit_up = close.ge(upper_limit - 0.001).astype("float32")
    limit_down = close.le(lower_limit + 0.001).astype("float32")
    adjusted["distance_to_upper_limit"] = upper_limit / close - 1.0
    adjusted["daily_gap_return"] = open_price / preclose - 1.0
    adjusted["daily_range"] = high / low - 1.0
    adjusted["daily_close_location"] = (
        (close - low) / (high - low).replace(0, np.nan)
    ).fillna(0.5)
    adjusted["limit_up_count_5"] = limit_up.rolling(5, min_periods=1).sum()
    adjusted["limit_up_count_10"] = limit_up.rolling(10, min_periods=1).sum()
    adjusted["limit_down_count_10"] = limit_down.rolling(10, min_periods=1).sum()
    adjusted["locked_limit_up_today"] = low.ge(upper_limit - 0.001).astype(
        "float32"
    )
    adjusted["log_daily_amount"] = np.log1p(amount.where(amount.ge(0)))
    return adjusted


def _minute5_window_labels(
    observation: pd.DataFrame, calendar: pd.DatetimeIndex
) -> pd.Series:
    required = {
        "full_complete",
        "buy_vwap",
        "sell_vwap",
        "buy_complete",
        "sell_complete",
        "buy_locked",
        "sell_locked",
    }
    if not required.issubset(observation.columns):
        raise ValueError("窗口标签缺少完整信号日、买卖窗口或涨跌停锁死字段")
    full_complete = observation["full_complete"].reindex(calendar).fillna(False)
    buy_complete = observation["buy_complete"].reindex(calendar).shift(-1).fillna(False)
    sell_complete = observation["sell_complete"].reindex(calendar).shift(-2).fillna(False)
    buy_locked = observation["buy_locked"].reindex(calendar).shift(-1).fillna(True)
    sell_locked = observation["sell_locked"].reindex(calendar).shift(-2).fillna(True)
    buy_vwap = pd.to_numeric(observation["buy_vwap"], errors="coerce").reindex(calendar).shift(-1)
    sell_vwap = pd.to_numeric(observation["sell_vwap"], errors="coerce").reindex(calendar).shift(-2)
    labels = (sell_vwap / buy_vwap - 1.0).where(
        full_complete.astype(bool)
        & buy_complete.astype(bool)
        & sell_complete.astype(bool)
        & ~buy_locked.astype(bool)
        & ~sell_locked.astype(bool)
        & buy_vwap.gt(0)
        & sell_vwap.gt(0)
    )
    return labels.astype("float32").rename("label")


def _minute5_buy_executable_labels(
    observation: pd.DataFrame, calendar: pd.DatetimeIndex
) -> pd.Series:
    """标记排名日 D 的下一交易日下午买入窗口是否可执行。"""
    required = {
        "full_complete",
        "buy_vwap",
        "buy_complete",
        "buy_locked",
    }
    if not required.issubset(observation.columns):
        raise ValueError("L2 可成交标签缺少完整日或买入窗口字段")
    current_complete = observation["full_complete"].reindex(calendar).fillna(False)
    buy_complete = observation["buy_complete"].reindex(calendar).shift(-1)
    buy_locked = observation["buy_locked"].reindex(calendar).shift(-1)
    buy_vwap = pd.to_numeric(
        observation["buy_vwap"], errors="coerce"
    ).reindex(calendar).shift(-1)
    next_day_known = pd.Series(True, index=calendar).shift(-1).fillna(False)
    executable = (
        buy_complete.fillna(False).astype(bool)
        & ~buy_locked.fillna(True).astype(bool)
        & buy_vwap.gt(0)
    ).astype("float32")
    return executable.where(
        current_complete.astype(bool) & next_day_known.astype(bool)
    ).rename("buy_executable")


def _minute5_horizon_labels(
    observation: pd.DataFrame, calendar: pd.DatetimeIndex
) -> pd.DataFrame:
    required = {
        "full_complete",
        "buy_vwap",
        "sell_vwap",
        "buy_complete",
        "sell_complete",
        "buy_locked",
        "sell_locked",
    }
    if not required.issubset(observation.columns):
        raise ValueError("窗口标签缺少完整信号日、买卖窗口或涨跌停锁死字段")
    full_complete = observation["full_complete"].reindex(calendar).fillna(False)
    buy_complete = observation["buy_complete"].reindex(calendar).shift(-1).fillna(False)
    buy_locked = observation["buy_locked"].reindex(calendar).shift(-1).fillna(True)
    buy_vwap = pd.to_numeric(observation["buy_vwap"], errors="coerce").reindex(calendar).shift(-1)
    labels: dict[str, pd.Series] = {}
    for horizon in (1, 2, 3):
        sell_complete = observation["sell_complete"].reindex(calendar).shift(-(horizon + 1)).fillna(False)
        sell_locked = observation["sell_locked"].reindex(calendar).shift(-(horizon + 1)).fillna(True)
        sell_vwap = pd.to_numeric(observation["sell_vwap"], errors="coerce").reindex(calendar).shift(-(horizon + 1))
        labels[f"label_h{horizon}"] = (
            sell_vwap / buy_vwap - 1.0
        ).where(
            full_complete.astype(bool)
            & buy_complete.astype(bool)
            & sell_complete.astype(bool)
            & ~buy_locked.astype(bool)
            & ~sell_locked.astype(bool)
            & buy_vwap.gt(0)
            & sell_vwap.gt(0)
        ).astype("float32")
    return pd.DataFrame(labels, index=calendar)


def _minute5_dynamic_labels(
    observation: pd.DataFrame, calendar: pd.DatetimeIndex
) -> pd.Series:
    horizons = _minute5_horizon_labels(observation, calendar)
    return horizons.max(axis=1, skipna=False).astype("float32").rename("label")


QLIB_BASE_FIELDS = (
    "open", "high", "low", "close", "volume", "amount", "vwap", "factor",
)
DAILY_QLIB_FIELDS = QLIB_BASE_FIELDS + BASIC_FEATURE_FIELDS + ("label",)
MINUTE5_QLIB_FIELDS = (
    QLIB_BASE_FIELDS
    + BASIC_FEATURE_FIELDS
    + MINUTE5_FEATURE_FIELDS
    + ("label", "label_h1", "label_h2", "label_h3")
)
MINUTE5_TRADABILITY_QLIB_FIELDS = (
    QLIB_BASE_FIELDS
    + BASIC_FEATURE_FIELDS
    + MINUTE5_FEATURE_FIELDS
    + TRADABILITY_FEATURE_FIELDS
    + (
        "label",
        "label_h1",
        "label_h2",
        "label_h3",
        "buy_executable",
    )
)
MINUTE1_MORNING_QLIB_FIELDS = (
    QLIB_BASE_FIELDS
    + BASIC_FEATURE_FIELDS
    + MINUTE1_FEATURE_FIELDS
    + ("label",)
)

LABEL_FIELDS = (
    "label",
    "label_h1",
    "label_h2",
    "label_h3",
    "buy_executable",
)


def _official_calendar(
    start_date: date, end_date: date,
) -> pd.DatetimeIndex:
    """缺行情不能压缩交易日；缺年度权威日历时明确要求补齐。"""
    if start_date > end_date:
        return pd.DatetimeIndex([])
    return pd.DatetimeIndex([
        value
        for year in range(start_date.year, end_date.year + 1)
        for value in trade_dates(year)
        if start_date <= value <= end_date
    ])


class QlibBinaryStore:
    """从权威 Parquet 确定性准备最小 Qlib 文件数据源。"""

    def __init__(
        self,
        market_store: ParquetMarketStore,
        target: Path,
        spec: ModelSpec | PredictionModelSpec,
    ) -> None:
        self._market_store = market_store
        self._target = target
        self._spec = spec
        self._feature_frequency = spec.feature_frequency
        fields_by_frequency = {
            "daily": DAILY_QLIB_FIELDS,
            "minute5": MINUTE5_QLIB_FIELDS,
            "minute1_morning": MINUTE1_MORNING_QLIB_FIELDS,
        }
        if isinstance(spec, PredictionModelSpec):
            self._qlib_fields = QLIB_BASE_FIELDS + prediction_basic_features(spec.feature_contract) + ("label",)
            self._expected_contract = f"prediction-v1:{spec.dataset_id}:{spec.feature_contract}:{spec.target_contract}"
        else:
            self._qlib_fields = (
                MINUTE5_TRADABILITY_QLIB_FIELDS
                if self._feature_frequency == "minute5"
                and spec.training_objective == "two_stage"
                else fields_by_frequency[self._feature_frequency]
            )
            self._expected_contract = expected_qlib_contract(spec)
        self._basic_by_code: dict[str, pd.DataFrame] = {}

    def prepare(
        self,
        codes: list[str],
        start_date: date,
        end_date: date,
        force: bool = False,
    ) -> dict[str, object]:
        """有效时跳过，只增加新日期或新股票，必要时全量重建。"""
        existing_range = self.date_range()
        existing_instruments = self.instruments()
        expected = {normalize_instrument(code) for code in codes}
        try:
            existing_days = len(self._read_calendar(self._target))
        except (OSError, ValueError):
            existing_days = 0
        structure_valid = (
            existing_instruments is not None
            and existing_days > 0
            and all(
                self._feature_files_valid(instrument, existing_days)
                for instrument in existing_instruments
            )
        )
        if (
            force
            or existing_range is None
            or existing_instruments is None
            or not structure_valid
            or self._contract_version() != self._expected_contract
            or existing_range[0] > start_date
            or not existing_instruments.issubset(expected)
        ):
            result = self.rebuild(codes, start_date, end_date)
            return {"mode": "rebuilt", "skipped": False} | result

        if (
            existing_range == (start_date, end_date)
            and existing_instruments == expected
        ):
            return {
                "mode": "reused",
                "skipped": True,
                "codes": len(codes),
                "calendarDays": existing_days,
                "startDate": existing_range[0].isoformat(),
                "endDate": existing_range[1].isoformat(),
                "path": str(self._target),
            }

        effective_start = existing_range[0]
        effective_end = max(existing_range[1], end_date)
        result = self._increment(
            codes,
            effective_start,
            effective_end,
            existing_range,
            existing_instruments,
        )
        mode = (
            "incremental"
            if result["appendedDays"] or result["newInstruments"]
            else "refreshed"
        )
        return {"mode": mode, "skipped": False} | result

    def rebuild(
        self, codes: list[str], start_date: date, end_date: date
    ) -> dict[str, object]:
        self._load_basic_cache(codes, start_date, end_date)
        frames: dict[str, pd.DataFrame] = {}
        total_codes = len(codes)
        set_log_context(step="1/3", progress="0/-", target="Qlib 日线")
        LOGGER.info("开始读取并复权日线：股票数=%d", total_codes)
        for index, code in enumerate(codes, start=1):
            frames[code] = self._adjusted_daily(code, start_date, end_date)
            if should_log_progress(index, total_codes):
                set_log_context(progress=f"{index}/{total_codes}", target=code)
                LOGGER.info("Qlib 日线处理完成")
        calendar = _official_calendar(start_date, end_date)
        if len(calendar) < MIN_QLIB_TRADING_DAYS:
            raise ValueError(f"Qlib calendar requires at least {MIN_QLIB_TRADING_DAYS} trading days for Alpha158")

        temporary = self._target.with_name(f".{self._target.name}.building")
        shutil.rmtree(temporary, ignore_errors=True)
        (temporary / "calendars").mkdir(parents=True)
        (temporary / "instruments").mkdir(parents=True)
        (temporary / "features").mkdir(parents=True)
        self._write_calendar(temporary, calendar)

        instruments: list[tuple[str, str, str]] = []
        label_count = 0
        set_log_context(step="2/3", progress="0/-", target="Qlib 特征")
        LOGGER.info("开始生成标签和特征：交易日数=%d", len(calendar))
        for index, (code, frame) in enumerate(frames.items(), start=1):
            valid = frame.dropna(subset=["close"])
            if valid.empty:
                LOGGER.warning("股票范围内无有效日线，已跳过：%s", code)
                continue
            aligned = frame.reindex(calendar)
            labels = build_labels(frame, calendar, self._spec)
            aligned["label"] = labels.reindex(calendar)
            if self._spec.data_level == "L2":
                horizons = _minute5_horizon_labels(frame, calendar)
                for field in ("label_h1", "label_h2", "label_h3"):
                    aligned[field] = horizons[field]
                if self._spec.training_objective == "two_stage":
                    aligned["buy_executable"] = _minute5_buy_executable_labels(
                        frame, calendar
                    )
            qlib_code = normalize_instrument(code)
            self._write_features(temporary, qlib_code, aligned)
            instruments.append(
                (
                    qlib_code,
                    valid.index.min().strftime("%Y-%m-%d"),
                    valid.index.max().strftime("%Y-%m-%d"),
                )
            )
            label_count += int(aligned["label"].notna().sum())
            if should_log_progress(index, total_codes):
                set_log_context(progress=f"{index}/{total_codes}", target=code)
                LOGGER.info("Qlib 特征写入完成：累计标签=%d", label_count)

        instrument_path = temporary / "instruments" / "all.txt"
        instrument_path.write_text(
            "".join(f"{code}\t{start}\t{end}\n" for code, start, end in instruments),
            encoding="utf-8",
        )
        self._write_contract(temporary)
        self._replace_target(temporary)
        set_log_context(step="3/3", progress="-/-", target=str(self._target))
        LOGGER.info("Qlib 制品切换完成")
        return {
            "codes": len(codes),
            "calendarDays": len(calendar),
            "startDate": calendar.min().strftime("%Y-%m-%d"),
            "endDate": calendar.max().strftime("%Y-%m-%d"),
            "labels": label_count,
            "path": str(self._target),
        }

    def is_valid(
        self, codes: list[str], start_date: date, end_date: date
    ) -> bool:
        """检查 Qlib 日历、股票清单和特征文件是否覆盖目标范围。"""
        calendar_path = self._target / "calendars" / "day.txt"
        instruments_path = self._target / "instruments" / "all.txt"
        try:
            calendar = [
                date.fromisoformat(value)
                for value in calendar_path.read_text(encoding="utf-8").splitlines()
                if value.strip()
            ]
            instruments = {
                value.split("\t", maxsplit=1)[0]
                for value in instruments_path.read_text(encoding="utf-8").splitlines()
                if value.strip()
            }
        except (OSError, ValueError):
            return False
        expected = {normalize_instrument(code) for code in codes}
        return (
            len(calendar) >= MIN_QLIB_TRADING_DAYS
            and start_date <= calendar[0] <= start_date + timedelta(days=15)
            and calendar[-1] == end_date
            and instruments == expected
            and self._contract_version() == self._expected_contract
            and all(
                self._feature_files_valid(instrument, len(calendar))
                for instrument in expected
            )
        )

    def is_date_ready(self, target_date: date) -> bool:
        """检查目标交易日及现有股票特征是否可直接用于预测。"""
        instruments = self.available_instruments(target_date)
        return instruments is not None and len(instruments) >= 100

    def available_instruments(self, target_date: date) -> set[str] | None:
        """返回目标日期可读取完整特征的股票集合。"""
        calendar_path = self._target / "calendars" / "day.txt"
        instruments_path = self._target / "instruments" / "all.txt"
        try:
            calendar_values = [
                date.fromisoformat(value)
                for value in calendar_path.read_text(encoding="utf-8").splitlines()
                if value.strip()
            ]
            calendar = set(calendar_values)
            instruments = {
                value.split("\t", maxsplit=1)[0]
                for value in instruments_path.read_text(encoding="utf-8").splitlines()
                if value.strip()
            }
        except (OSError, ValueError):
            return None
        if (
            target_date not in calendar
            or self._contract_version() != self._expected_contract
        ):
            return None
        return {
            instrument
            for instrument in instruments
            if self._feature_files_valid(instrument, len(calendar_values))
        }

    def date_range(self) -> tuple[date, date] | None:
        """返回现有 Qlib 日历范围；文件不存在或无效时返回空。"""
        calendar_path = self._target / "calendars" / "day.txt"
        try:
            calendar = [
                date.fromisoformat(value)
                for value in calendar_path.read_text(encoding="utf-8").splitlines()
                if value.strip()
            ]
        except (OSError, ValueError):
            return None
        if not calendar or calendar != sorted(set(calendar)):
            return None
        return calendar[0], calendar[-1]

    def instruments(self) -> set[str] | None:
        """返回现有 Qlib 股票集合；文件不存在或格式无效时返回空。"""
        instruments_path = self._target / "instruments" / "all.txt"
        try:
            instruments = {
                value.split("\t", maxsplit=1)[0]
                for value in instruments_path.read_text(encoding="utf-8").splitlines()
                if value.strip()
            }
            return {normalize_instrument(value) for value in instruments}
        except (OSError, ValueError):
            return None

    def _feature_files_valid(
        self, instrument: str, calendar_days: int | None = None
    ) -> bool:
        directory = self._target / "features" / instrument.lower()
        try:
            return all(
                (directory / f"{field}.day.bin").is_file()
                and (directory / f"{field}.day.bin").stat().st_size > 4
                and (
                    calendar_days is None
                    or (directory / f"{field}.day.bin").stat().st_size
                    == (calendar_days + 1) * 4
                )
                for field in self._qlib_fields
            )
        except OSError:
            return False

    def _adjusted_daily(
        self, code: str, start_date: date, end_date: date
    ) -> pd.DataFrame:
        history_start = (
            start_date - timedelta(days=31)
            if self._feature_frequency == "minute1_morning"
            else start_date
        )
        daily = self._market_store.read_daily_history(code).set_index("trade_date")
        daily = daily[
            (daily.index.date >= history_start)
            & (daily.index.date <= end_date)
            & daily["tradestatus"].astype(str).eq("1")
        ]
        if not isinstance(self._spec, PredictionModelSpec):
            daily = daily[~daily["is_st"].astype(str).eq("1")]
        factors = self._market_store.read_factors(code).set_index("operate_date")
        if isinstance(self._spec, PredictionModelSpec):
            exact = pd.to_numeric(factors["cumulative_factor"], errors="coerce").reindex(daily.index)
            if exact.isna().any() or not np.isfinite(exact).all() or exact.le(0).any():
                raise ValueError(f"方向模型需要逐日完整的复权因子：{code}")
        adjusted = self._same_day_daily_features(daily, factors)
        if isinstance(self._spec, PredictionModelSpec):
            return self._attach_basic_features(code, adjusted)
        if self._feature_frequency == "daily":
            windows_frame = self._market_store.read_minute_summaries(
                code, start_date, end_date
            )
            if windows_frame.empty:
                windows = pd.DataFrame(
                    index=adjusted.index,
                    columns=(
                        "buy_complete", "sell_complete", "buy_vwap",
                        "sell_vwap", "buy_low", "sell_high",
                    ),
                )
            else:
                windows = windows_frame.set_index("trade_date")
                require_window_contract(windows)
            windows = windows.reindex(adjusted.index)
            adjusted["full_complete"] = True
            for side in ("buy", "sell"):
                adjusted[f"{side}_complete"] = (
                    windows[f"{side}_complete"].fillna(False).astype(bool)
                )
                adjusted[f"{side}_vwap"] = pd.to_numeric(
                    windows[f"{side}_vwap"], errors="coerce"
                ) * adjusted["factor"]
            raw = daily.reindex(adjusted.index)
            adjusted["buy_locked"] = _window_locked(
                code, raw, windows["buy_low"], 1
            )
            adjusted["sell_locked"] = _window_locked(
                code, raw, windows["sell_high"], -1
            )
            return self._attach_basic_features(code, adjusted)

        if self._feature_frequency == "minute1_morning":
            morning = self._market_store.read_minute1_morning_summaries(code)
            if morning.empty:
                return pd.DataFrame(columns=MINUTE1_MORNING_QLIB_FIELDS)
            morning = morning.set_index("trade_date")
            morning = morning[
                morning["minute1_complete"].fillna(False).astype(bool)
                & morning["feature_contract"].eq(
                    MINUTE1_MORNING_FEATURE_CONTRACT
                )
            ]
            morning = morning[
                (morning.index.date >= start_date)
                & (morning.index.date <= end_date)
            ]
            feature_calendar = _official_calendar(history_start, end_date)
            lagged = adjusted.reindex(feature_calendar).shift(1).reindex(morning.index)
            for field in MINUTE1_FEATURE_FIELDS:
                lagged[field] = pd.to_numeric(morning[field], errors="coerce")
            lagged["minute1_complete"] = True

            windows_frame = self._market_store.read_minute_summaries(
                code, start_date, end_date
            )
            if windows_frame.empty:
                windows = pd.DataFrame(
                    index=morning.index,
                    columns=(
                        "buy_complete", "pm_sell_complete", "buy_vwap",
                        "pm_sell_vwap", "buy_low", "pm_sell_high",
                    ),
                )
            else:
                windows = windows_frame.set_index("trade_date")
                require_window_contract(windows)
            aligned_windows = windows.reindex(morning.index)
            raw_daily = daily.reindex(morning.index)
            current_factor = self._adjustment_factor(
                factors, morning.index, code
            )
            lagged["buy_complete"] = aligned_windows.get(
                "buy_complete", pd.Series(False, index=morning.index)
            ).fillna(False).astype(bool)
            lagged["pm_sell_complete"] = aligned_windows.get(
                "pm_sell_complete", pd.Series(False, index=morning.index)
            ).fillna(False).astype(bool)
            lagged["buy_vwap"] = pd.to_numeric(
                aligned_windows["buy_vwap"], errors="coerce"
            ) * current_factor
            lagged["pm_sell_vwap"] = pd.to_numeric(
                aligned_windows["pm_sell_vwap"], errors="coerce"
            ) * current_factor
            lagged["buy_locked"] = _window_locked(
                code, raw_daily, aligned_windows["buy_low"], 1
            )
            lagged["pm_sell_locked"] = _window_locked(
                code, raw_daily, aligned_windows["pm_sell_high"], -1
            )
            return self._attach_basic_features(code, lagged, lag_days=1)

        if self._feature_frequency == "minute5":
            source = self._market_store.read_minute_summaries(
                code, start_date, end_date
            ).set_index("trade_date")
            require_window_contract(source)
            source = source[source["full_complete"].fillna(False).astype(bool)]
            source = source[source.index.isin(adjusted.index)]
            adjusted = adjusted.reindex(source.index)
            for field in MINUTE5_FEATURE_FIELDS:
                adjusted[field] = source[field].astype(float)
            raw = daily.reindex(source.index)
            adjusted = _attach_tradability_features(code, adjusted, raw)
            adjusted["buy_locked"] = _window_locked(
                code, raw, source["buy_low"], 1
            )
            adjusted["sell_locked"] = _window_locked(
                code, raw, source["sell_high"], -1
            )
        else:
            raise ValueError(f"当前阶段不支持的数据频率：{self._feature_frequency}")

        factor = adjusted["factor"]
        adjusted["full_complete"] = True
        adjusted["buy_complete"] = source["buy_complete"].fillna(False).astype(bool)
        adjusted["sell_complete"] = source["sell_complete"].fillna(False).astype(bool)
        adjusted["buy_vwap"] = pd.to_numeric(
            source["buy_vwap"], errors="coerce"
        ) * factor
        adjusted["sell_vwap"] = pd.to_numeric(
            source["sell_vwap"], errors="coerce"
        ) * factor
        return self._attach_basic_features(code, adjusted)

    @staticmethod
    def _adjustment_factor(
        factors: pd.DataFrame,
        target_index: pd.DatetimeIndex,
        code: str,
    ) -> pd.Series:
        factors = factors.sort_index()
        cumulative = pd.to_numeric(
            factors["cumulative_factor"], errors="coerce"
        ).reindex(target_index, method="ffill")
        if cumulative.isna().any() or cumulative.le(0).any():
            raise ValueError(f"复权因子不能覆盖模型特征范围：{code}")
        baseline = pd.to_numeric(
            factors["cumulative_factor"], errors="coerce"
        ).dropna()
        if baseline.empty or not float(baseline.iloc[0]) > 0:
            raise ValueError(f"复权因子基准值无效：{code}")
        return cumulative / float(baseline.iloc[0])

    def _load_basic_cache(
        self,
        codes: list[str],
        start_date: date,
        end_date: date,
    ) -> None:
        effective_start = (
            start_date - timedelta(days=31)
            if self._feature_frequency == "minute1_morning"
            else start_date
        )
        frame = self._market_store.read_basic_panel(
            effective_start, end_date, set(codes)
        )
        if frame.empty:
            raise ValueError("L1 basic 数据为空，无法准备模型特征")
        self._basic_by_code = {
            str(code): values.set_index("trade_date").sort_index()
            for code, values in frame.groupby("code", sort=False)
        }

    def _attach_basic_features(
        self, code: str, adjusted: pd.DataFrame, lag_days: int = 0
    ) -> pd.DataFrame:
        if adjusted.empty:
            for field in BASIC_FEATURE_FIELDS:
                adjusted[field] = np.nan
            return adjusted
        basic = self._basic_by_code.get(code)
        if basic is None:
            for field in BASIC_FEATURE_FIELDS:
                adjusted[field] = np.nan
            return adjusted
        if lag_days:
            calendar = _official_calendar(
                min(basic.index.min().date(), adjusted.index.min().date()),
                max(basic.index.max().date(), adjusted.index.max().date()),
            )
            aligned = basic.reindex(calendar).shift(lag_days).reindex(adjusted.index)
        else:
            aligned = basic.reindex(adjusted.index)
        adjusted["turnover_rate"] = pd.to_numeric(
            aligned["turnover_rate"], errors="coerce"
        )
        adjusted["volume_ratio"] = pd.to_numeric(
            aligned["volume_ratio"], errors="coerce"
        )
        circulating = pd.to_numeric(
            aligned["circulating_market_value"], errors="coerce"
        )
        adjusted["log_circulating_market_value"] = np.log1p(
            circulating.where(circulating.gt(0))
        )
        for source_field, feature_field in (
            ("pe_ttm", "signed_log_pe_ttm"),
            ("pb_mrq", "signed_log_pb_mrq"),
            ("ps_ttm", "signed_log_ps_ttm"),
            ("pcf_ncf_ttm", "signed_log_pcf_ncf_ttm"),
        ):
            values = pd.to_numeric(aligned[source_field], errors="coerce")
            adjusted[feature_field] = np.sign(values) * np.log1p(values.abs())
        return adjusted

    @staticmethod
    def _same_day_daily_features(
        daily: pd.DataFrame,
        factors: pd.DataFrame,
    ) -> pd.DataFrame:
        """仅使用排名日 D 收盘后已经完整落库的日线字段。"""
        daily = daily.sort_index().copy()
        factor = QlibBinaryStore._adjustment_factor(
            factors, daily.index, "daily"
        )
        source = pd.DataFrame(index=daily.index)
        for field in ("open", "high", "low", "close"):
            source[field] = pd.to_numeric(
                daily[field], errors="coerce"
            ) * factor
        source["volume"] = pd.to_numeric(
            daily["volume"], errors="coerce"
        ) / factor
        source["amount"] = pd.to_numeric(daily["amount"], errors="coerce")
        source["vwap"] = source["amount"] / source["volume"].replace(0, np.nan)
        source["factor"] = factor
        return source

    @staticmethod
    def _write_calendar(target: Path, calendar: pd.DatetimeIndex) -> None:
        (target / "calendars" / "day.txt").write_text(
            "".join(f"{value.strftime('%Y-%m-%d')}\n" for value in calendar),
            encoding="utf-8",
        )

    def _increment(
        self,
        codes: list[str],
        start_date: date,
        end_date: date,
        existing_range: tuple[date, date],
        existing_instruments: set[str],
    ) -> dict[str, object]:
        self._load_basic_cache(codes, start_date, end_date)
        existing_calendar = self._read_calendar(self._target)
        new_start = existing_range[1] + timedelta(days=1)
        new_calendar = _official_calendar(new_start, end_date)
        new_instruments = {
            normalize_instrument(code) for code in codes
        } - existing_instruments
        calendar = existing_calendar.append(new_calendar)
        temporary = self._target.with_name(f".{self._target.name}.building")
        shutil.rmtree(temporary, ignore_errors=True)
        shutil.copytree(self._target, temporary)
        intervals = self._read_instrument_intervals(self._target)
        label_count = 0
        total_codes = len(codes)
        set_log_context(step="1/2", progress="0/-", target="Qlib 增量")
        LOGGER.info(
            "开始增量准备 Qlib：新增交易日=%d；新增股票=%d",
            len(new_calendar),
            len(new_instruments),
        )
        try:
            for index, code in enumerate(codes, start=1):
                instrument = normalize_instrument(code)
                full = self._adjusted_daily(code, start_date, end_date)
                labels = build_labels(full, calendar, self._spec).reindex(calendar)
                horizon_labels = (
                    _minute5_horizon_labels(full, calendar)
                    if self._spec.data_level == "L2"
                    else pd.DataFrame(index=calendar)
                )
                all_labels = {"label": labels} | {
                    field: horizon_labels[field]
                    for field in ("label_h1", "label_h2", "label_h3")
                    if field in horizon_labels
                }
                if (
                    self._spec.data_level == "L2"
                    and self._spec.training_objective == "two_stage"
                ):
                    all_labels["buy_executable"] = (
                        _minute5_buy_executable_labels(full, calendar)
                    )
                feature_fields = tuple(
                    field for field in self._qlib_fields if field not in LABEL_FIELDS
                )
                if instrument in existing_instruments:
                    if new_calendar.empty:
                        latest = full.reindex(calendar[-1:])
                        for field in feature_fields:
                            self._overwrite_last_field(
                                temporary, instrument, field, latest[field]
                            )
                    else:
                        aligned = full.reindex(new_calendar)
                        for field in feature_fields:
                            self._append_field(
                                temporary, instrument, field, aligned[field]
                            )
                    for field, values in all_labels.items():
                        label_values = values.reindex(calendar)
                        if new_calendar.empty:
                            self._overwrite_last_field(
                                temporary, instrument, field, label_values.iloc[-1:]
                            )
                        else:
                            if (
                                self._spec.data_level == "L3"
                                and len(existing_calendar)
                            ):
                                self._overwrite_last_field(
                                    temporary,
                                    instrument,
                                    field,
                                    label_values.reindex(existing_calendar[-1:]),
                                )
                            self._append_field(
                                temporary, instrument, field, label_values.reindex(new_calendar)
                            )
                    valid = full.dropna(subset=["close"])
                    old_start, old_end = intervals[instrument]
                    intervals[instrument] = (
                        old_start,
                        max(old_end, valid.index.max().date())
                        if not valid.empty
                        else old_end,
                    )
                else:
                    valid = full.dropna(subset=["close"])
                    if valid.empty:
                        LOGGER.warning("新增股票范围内无有效日线，已跳过：%s", code)
                        continue
                    aligned = full.reindex(calendar)
                    for field, values in all_labels.items():
                        aligned[field] = values
                    self._write_features(temporary, instrument, aligned)
                    intervals[instrument] = (
                        valid.index.min().date(),
                        valid.index.max().date(),
                    )

                for field, values in all_labels.items():
                    self._write_field(temporary, instrument, field, values)
                label_count += int(labels.notna().sum())
                if should_log_progress(index, total_codes):
                    set_log_context(progress=f"{index}/{total_codes}", target=code)
                    LOGGER.info("Qlib 增量股票处理完成")

            self._write_calendar(temporary, calendar)
            self._write_instrument_intervals(temporary, intervals)
            self._write_contract(temporary)
            prepared = QlibBinaryStore(self._market_store, temporary, self._spec)
            if not prepared.is_valid(codes, start_date, end_date):
                raise ValueError("Qlib 增量制品检查失败")
            self._replace_target(temporary)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        set_log_context(step="2/2", progress="-/-", target=str(self._target))
        return {
            "codes": len(codes),
            "calendarDays": len(calendar),
            "appendedDays": len(new_calendar),
            "newInstruments": len(new_instruments),
            "labels": label_count,
            "startDate": calendar.min().strftime("%Y-%m-%d"),
            "endDate": calendar.max().strftime("%Y-%m-%d"),
            "path": str(self._target),
        }

    def _write_features(self, target: Path, code: str, frame: pd.DataFrame) -> None:
        for field in self._qlib_fields:
            QlibBinaryStore._write_field(target, code, field, frame[field])

    @staticmethod
    def _write_field(
        target: Path, code: str, field: str, values: pd.Series
    ) -> None:
        directory = target / "features" / code.lower()
        directory.mkdir(parents=True, exist_ok=True)
        payload = values.to_numpy(dtype="float32")
        np.hstack(([0.0], payload)).astype("<f4").tofile(
            directory / f"{field}.day.bin"
        )

    @staticmethod
    def _append_field(
        target: Path, code: str, field: str, values: pd.Series
    ) -> None:
        path = target / "features" / code.lower() / f"{field}.day.bin"
        with path.open("ab") as stream:
            stream.write(values.to_numpy(dtype="<f4").tobytes())

    @staticmethod
    def _overwrite_last_field(
        target: Path, code: str, field: str, values: pd.Series
    ) -> None:
        path = target / "features" / code.lower() / f"{field}.day.bin"
        payload = values.to_numpy(dtype="<f4")
        if len(payload) != 1:
            raise ValueError(f"Qlib 最新字段刷新行数异常：{code}:{field}")
        with path.open("r+b") as stream:
            stream.seek(-4, 2)
            stream.write(payload.tobytes())

    @staticmethod
    def _read_calendar(target: Path) -> pd.DatetimeIndex:
        return pd.DatetimeIndex(
            pd.to_datetime(
                [
                    value
                    for value in (target / "calendars" / "day.txt")
                    .read_text(encoding="utf-8")
                    .splitlines()
                    if value.strip()
                ]
            )
        )

    @staticmethod
    def _read_instrument_intervals(
        target: Path,
    ) -> dict[str, tuple[date, date]]:
        result: dict[str, tuple[date, date]] = {}
        for line in (target / "instruments" / "all.txt").read_text(
            encoding="utf-8"
        ).splitlines():
            if not line.strip():
                continue
            instrument, start, end = line.split("\t")
            result[normalize_instrument(instrument)] = (
                date.fromisoformat(start),
                date.fromisoformat(end),
            )
        return result

    @staticmethod
    def _write_instrument_intervals(
        target: Path, intervals: dict[str, tuple[date, date]]
    ) -> None:
        (target / "instruments" / "all.txt").write_text(
            "".join(
                f"{instrument}\t{start.isoformat()}\t{end.isoformat()}\n"
                for instrument, (start, end) in sorted(intervals.items())
            ),
            encoding="utf-8",
        )

    def _contract_version(self) -> str | None:
        try:
            return (self._target / ".contract-version").read_text(
                encoding="ascii"
            ).strip()
        except OSError:
            return None

    def _write_contract(self, target: Path) -> None:
        (target / ".contract-version").write_text(
            self._expected_contract, encoding="ascii"
        )

    def _replace_target(self, temporary: Path) -> None:
        backup = self._target.with_name(f".{self._target.name}.previous")
        shutil.rmtree(backup, ignore_errors=True)
        if self._target.exists():
            self._target.replace(backup)
        try:
            temporary.replace(self._target)
        except BaseException:
            if backup.exists() and not self._target.exists():
                backup.replace(self._target)
            raise
        shutil.rmtree(backup, ignore_errors=True)

# AI_GENERATE_END--------------------- ------------------------------------------
