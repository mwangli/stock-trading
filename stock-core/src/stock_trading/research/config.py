# AI_GENERATE_START-----6----------- -----------

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from stock_trading.config import (
    FALLBACK_RETAIN_RANK_LIMIT,
    RANK_GRACE_DAYS,
    RETAIN_RANK_LIMIT,
    TRADING_MAX_HOLDING_DAYS,
    TRADING_TIME_CONTRACT,
)


@dataclass(frozen=True)
class StrategySpec:
    """数据等级唯一绑定的标签和交易合同。"""

    strategy_id: str
    display_name: str
    label_contract: str
    signal_timing: str
    rank_ready_time: str
    execution_date_offset: int
    sell_window: tuple[str, str]
    buy_window: tuple[str, str]
    price_benchmark: str
    holding_policy: str


@dataclass(frozen=True)
class ModelSpec:
    """第一阶段模型矩阵中的一个固定单元格。"""

    model_id: str
    data_level: str
    dataset_id: str
    algorithm: str
    feature_frequency: str
    feature_set: str
    business_description: str
    algorithm_parameters: dict[str, object]
    training_objective: str
    required_fields: tuple[str, ...]
    strategy: StrategySpec
    conditional_return_target: str = "raw"
    training_label_contract: str | None = None

    def prepared_dir(self, root: Path) -> Path:
        return root / self.dataset_id

    def model_dir(self, root: Path) -> Path:
        return root / self.model_id

    @property
    def label_horizon(self) -> int:
        if self.training_objective == "direction":
            return 1
        exit_span = 3 if "dynamic-holding-value" in self.strategy.label_contract else 1
        return self.strategy.execution_date_offset + exit_span

    @property
    def label_name(self) -> str:
        return "T+1"

    @property
    def label_description(self) -> str:
        return self.training_label_contract or self.strategy.label_contract


@dataclass(frozen=True)
class PredictionModelSpec:
    model_id: str
    dataset_id: str
    data_level: str
    feature_frequency: str
    feature_contract: str
    target_contract: str

    def prepared_dir(self, root: Path) -> Path:
        return root / self.dataset_id

    def model_dir(self, root: Path) -> Path:
        return root / self.model_id


L1_TUSHARE_DIRECTION_PREDICTION = PredictionModelSpec(
    model_id="L1_daily_TushareDirection",
    dataset_id="L1_daily_tushare_direction",
    data_level="L1",
    feature_frequency="daily",
    feature_contract="alpha158-daily-basic-no-pcf-v1",
    target_contract="next-trading-day-close-direction-v1",
)


L1_STRATEGY = StrategySpec(
    strategy_id="T1_AM_SELL_PM_BUY",
    display_name="日线收盘信号、次日下午买入再下一交易日上午卖出 T+1",
    label_contract=(
        "sell_vwap(D+2,09:30-11:30) / buy_vwap(D+1,14:00-15:00) - 1"
    ),
    signal_timing="after-close",
    rank_ready_time="15:00",
    execution_date_offset=1,
    sell_window=("09:30", "11:30"),
    buy_window=("14:00", "15:00"),
    price_benchmark="window-vwap",
    holding_policy="FIXED_NEXT_TRADING_DAY",
)
L2_STRATEGY = StrategySpec(
    strategy_id="T1_AM_SELL_PM_BUY",
    display_name="分钟特征、上午卖出下午买入 T+1",
    label_contract=(
        "sell_vwap(D+2,09:30-11:30) / buy_vwap(D+1,14:00-15:00) - 1"
    ),
    signal_timing="after-close",
    rank_ready_time="15:00",
    execution_date_offset=1,
    sell_window=("09:30", "11:30"),
    buy_window=("14:00", "15:00"),
    price_benchmark="window-vwap",
    holding_policy="FIXED_NEXT_TRADING_DAY",
)
L3_STRATEGY = StrategySpec(
    strategy_id="T1_PM_SELL_PM_BUY",
    display_name="午间分钟决策、下午先卖后买",
    label_contract=(
        "sell_vwap(D+1,13:00-14:00) / buy_vwap(D,14:00-15:00) - 1"
    ),
    signal_timing="after-noon-rank",
    rank_ready_time="11:30",
    execution_date_offset=0,
    sell_window=("13:00", "14:00"),
    buy_window=("14:00", "15:00"),
    price_benchmark="window-vwap",
    holding_policy="RANK_EXIT_OR_MAX_HOLD",
)

ALGORITHMS: dict[str, dict[str, object]] = {
    "LightGBM": {
        "learning_rate": 0.05,
        "num_leaves": 31,
        "max_depth": 6,
        "n_estimators": 300,
    },
    "XGBoost": {
        "learning_rate": 0.05,
        "max_depth": 6,
        "n_estimators": 300,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
    },
}


def _models_for_level(
    level: str,
    frequency: str,
    feature_set: str,
    required_fields: tuple[str, ...],
    strategy: StrategySpec,
) -> tuple[ModelSpec, ...]:
    return tuple(
        ModelSpec(
            model_id=f"{level}_{frequency}_{algorithm}",
            data_level=level,
            dataset_id=f"{level}_{frequency}",
            algorithm=algorithm,
            feature_frequency=frequency,
            feature_set=feature_set,
            business_description=(
                f"{strategy.display_name}的 {algorithm} 横截面排名模型"
            ),
            algorithm_parameters=dict(parameters),
            training_objective="regression",
            required_fields=required_fields,
            strategy=strategy,
        )
        for algorithm, parameters in ALGORITHMS.items()
    )


_L1_MODELS = _models_for_level(
    "L1",
    "daily",
    "DailyAlpha158Basic",
    ("daily", "basic", "factor"),
    L1_STRATEGY,
)
L1_DIRECTION_LINEAR_MODEL = ModelSpec(
    model_id="L1_daily_DirectionLinear",
    data_level="L1",
    dataset_id="L1_daily",
    algorithm="LogisticRegression",
    feature_frequency="daily",
    feature_set="DailyAlpha158Basic",
    business_description="日线收盘信号的次日涨跌方向横截面线性排序模型",
    algorithm_parameters={"C": 1, "max_iter": 1000, "random_state": 20261030},
    training_objective="direction",
    required_fields=("daily", "basic", "factor"),
    strategy=L1_STRATEGY,
    training_label_contract=(
        "T+1 close vs T close; exclude flat, missing, suspended, "
        "unknown or changed factor"
    ),
)
L1_RANKING_MODEL = ModelSpec(
    model_id="L1_daily_LightGBMRank",
    data_level="L1",
    dataset_id="L1_daily",
    algorithm="LightGBM",
    feature_frequency="daily",
    feature_set="DailyAlpha158Basic",
    business_description="日线收盘信号、次日下午买入再下一交易日上午卖出 T+1 的 LightGBM 横截面排序模型",
    algorithm_parameters=dict(ALGORITHMS["LightGBM"]),
    training_objective="ranking",
    required_fields=("daily", "basic", "factor"),
    strategy=L1_STRATEGY,
)
L1_ENSEMBLE_MODEL = ModelSpec(
    model_id="L1_daily_Ensemble",
    data_level="L1",
    dataset_id="L1_daily",
    algorithm="Ensemble",
    feature_frequency="daily",
    feature_set="DailyAlpha158Basic",
    business_description="日线收盘信号、次日下午买入再下一交易日上午卖出 T+1 的 LightGBM/XGBoost 排名集成模型",
    algorithm_parameters={
        "members": {
            "LightGBM": dict(ALGORITHMS["LightGBM"]),
            "XGBoost": dict(ALGORITHMS["XGBoost"]),
        }
    },
    training_objective="rank_ensemble",
    required_fields=("daily", "basic", "factor"),
    strategy=L1_STRATEGY,
)
_L2_MODELS = _models_for_level(
    "L2",
    "minute5",
    "DailyAlpha158BasicMinute5Path",
    ("daily", "basic", "factor", "minute5"),
    L2_STRATEGY,
)
L2_RANKING_MODEL = ModelSpec(
    model_id="L2_minute5_LightGBMRank",
    data_level="L2",
    dataset_id="L2_minute5",
    algorithm="LightGBM",
    feature_frequency="minute5",
    feature_set="DailyAlpha158BasicMinute5Path",
    business_description="上午卖出下午买入 T+1 的 LightGBM 横截面排序模型",
    algorithm_parameters=dict(ALGORITHMS["LightGBM"]),
    training_objective="ranking",
    required_fields=("daily", "basic", "factor", "minute5"),
    strategy=L2_STRATEGY,
)
L2_TRADABILITY_MODEL = ModelSpec(
    model_id="L2_minute5_TradabilityLightGBM",
    data_level="L2",
    dataset_id="L2_minute5_tradability",
    algorithm="LightGBM",
    feature_frequency="minute5",
    feature_set="DailyAlpha158BasicMinute5PathTradability",
    business_description="下午买入、次日上午卖出的盈利成交概率与条件收益两阶段模型",
    algorithm_parameters=dict(ALGORITHMS["LightGBM"]),
    training_objective="two_stage",
    required_fields=("daily", "basic", "factor", "minute5"),
    strategy=L2_STRATEGY,
)
L2_TRADABILITY_DOWNSIDE_MODEL = ModelSpec(
    model_id="L2_minute5_TradabilityDownsideLightGBM",
    data_level="L2",
    dataset_id="L2_minute5_tradability",
    algorithm="LightGBM",
    feature_frequency="minute5",
    feature_set="DailyAlpha158BasicMinute5PathTradability",
    business_description="负收益幅度敏感的盈利成交概率与条件收益两阶段模型",
    algorithm_parameters=dict(ALGORITHMS["LightGBM"]),
    training_objective="two_stage",
    required_fields=("daily", "basic", "factor", "minute5"),
    strategy=L2_STRATEGY,
    conditional_return_target="downside_sensitive",
)
L2_ENSEMBLE_MODEL = ModelSpec(
    model_id="L2_minute5_Ensemble",
    data_level="L2",
    dataset_id="L2_minute5",
    algorithm="Ensemble",
    feature_frequency="minute5",
    feature_set="DailyAlpha158BasicMinute5Path",
    business_description="上午卖出下午买入 T+1 的 LightGBM/XGBoost 排名集成模型",
    algorithm_parameters={
        "members": {
            "LightGBM": dict(ALGORITHMS["LightGBM"]),
            "XGBoost": dict(ALGORITHMS["XGBoost"]),
        }
    },
    training_objective="rank_ensemble",
    required_fields=("daily", "basic", "factor", "minute5"),
    strategy=L2_STRATEGY,
)

MODEL_SPECS = (
    *_L1_MODELS,
    L1_DIRECTION_LINEAR_MODEL,
    L1_RANKING_MODEL,
    L1_ENSEMBLE_MODEL,
    *_L2_MODELS,
    L2_RANKING_MODEL,
    L2_TRADABILITY_MODEL,
    L2_TRADABILITY_DOWNSIDE_MODEL,
    L2_ENSEMBLE_MODEL,
    *_models_for_level(
        "L3",
        "minute1_morning",
        "LaggedDailyBasicMinute1MorningPath",
        ("daily", "basic", "factor", "minute1_morning", "minute5"),
        L3_STRATEGY,
    ),
)
DEFAULT_MODEL_ID = "L1_daily_LightGBM"
_MODEL_BY_ID = {spec.model_id: spec for spec in MODEL_SPECS}


def all_model_specs() -> tuple[ModelSpec, ...]:
    """返回全部已配置模型，供批量训练使用。"""
    return MODEL_SPECS


def dataset_specs() -> tuple[ModelSpec, ...]:
    """返回按数据集去重后的模型规格，供统一准备 Qlib 数据使用。"""
    result: list[ModelSpec] = []
    seen: set[str] = set()
    for spec in MODEL_SPECS:
        if spec.dataset_id not in seen:
            result.append(spec)
            seen.add(spec.dataset_id)
    return tuple(result)


def supported_model_ids() -> tuple[str, ...]:
    return tuple(_MODEL_BY_ID)


def resolve_model_spec(value: str | None) -> ModelSpec:
    """只接受当前已配置的完整模型 ID。"""
    model_id = value.strip() if value and value.strip() else DEFAULT_MODEL_ID
    try:
        return _MODEL_BY_ID[model_id]
    except KeyError:
        supported = "、".join(supported_model_ids())
        raise ValueError(
            f"模型 ID 不存在：{model_id}；支持的模型：{supported}"
        ) from None


QLIB_CONTRACT_VERSION = "22"
RANKING_CONTRACT_VERSION = "full-cross-sectional-rank-v1"
MIN_QLIB_TRADING_DAYS = 63


def strategy_contract(spec: ModelSpec) -> dict[str, object]:
    strategy = spec.strategy
    return {
        "version": TRADING_TIME_CONTRACT,
        "strategyId": strategy.strategy_id,
        "featureLevel": spec.data_level,
        "featureFrequency": spec.feature_frequency,
        "signalTiming": strategy.signal_timing,
        "rankReadyTime": strategy.rank_ready_time,
        "executionDateOffset": strategy.execution_date_offset,
        "sellWindow": list(strategy.sell_window),
        "buyWindow": list(strategy.buy_window),
        "priceBenchmark": strategy.price_benchmark,
        "holdingPolicy": strategy.holding_policy,
        "labelContract": strategy.label_contract,
        "rankingSource": "FULL_CROSS_SECTIONAL_RANK",
        "candidateSelection": "SEQUENTIAL_EXECUTABLE_SCAN",
        "retainRankLimit": RETAIN_RANK_LIMIT,
        "fallbackRetainRankLimit": FALLBACK_RETAIN_RANK_LIMIT,
        "rankGraceDays": RANK_GRACE_DAYS,
        "maxHoldingDays": TRADING_MAX_HOLDING_DAYS,
    }


def strategy_contract_hash(spec: ModelSpec) -> str:
    payload = json.dumps(
        strategy_contract(spec),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def expected_label_contract(spec: ModelSpec) -> str:
    return f"{spec.strategy.strategy_id}:{spec.label_description}"


def trading_time_contract(spec: ModelSpec) -> dict[str, object]:
    return strategy_contract(spec)


def expected_qlib_contract(spec: ModelSpec) -> str:
    return f"{QLIB_CONTRACT_VERSION}:{spec.dataset_id}:{strategy_contract_hash(spec)}"


# AI_GENERATE_END-----6----------- -----------
