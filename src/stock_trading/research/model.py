# AI_GENERATE_START------------- --------------------------------------------
from __future__ import annotations

import json
import logging
import pickle
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd

from stock_trading.config import AppConfig, MODEL_TRAIN_SPLIT, TRADING_TIME_CONTRACT
from stock_trading.market.domain import shift_trade_date
from stock_trading.research.config import (
    MIN_QLIB_TRADING_DAYS,
    ModelSpec,
    RANKING_CONTRACT_VERSION,
    expected_label_contract,
    strategy_contract_hash,
    trading_time_contract,
)
from stock_trading.research.dataset import (
    DailyAlpha158,
    DailyMinute5PathAlpha158,
    Minute1MorningPathAlpha158,
    QlibBinaryStore,
)
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.research.ranking import (
    DEFAULT_RANK_SMOOTHING_WEIGHTS,
    rank_prediction_history,
    stable_rank_scores,
)
from stock_trading.utils.logging_utils import set_log_context

LOGGER = logging.getLogger(__name__)
EARLY_STOPPING_ROUNDS = 30
MULTI_HORIZONS = (1, 2, 3)
PREDICTION_LOOKBACK_DAYS = 120
class ConfiguredResearchModel:
    """把模型配置映射到统一的数据准备、训练和排名入口。"""

    def __init__(self, config: AppConfig, spec: ModelSpec) -> None:
        self.spec = spec
        self.qlib_dir = spec.prepared_dir(config.prepared_dir)
        self.artifact_dir = spec.model_dir(config.model_dir)
        self._qlib = QlibBinaryStore(
            ParquetMarketStore(config.market_dir, source="derived"),
            self.qlib_dir,
            spec,
        )

    def prepare(
        self,
        codes: list[str],
        start_date: date,
        end_date: date,
        force: bool = False,
    ) -> dict[str, object]:
        return self._qlib.prepare(codes, start_date, end_date, force=force)

    def train(self, destination: Path, segments: ModelSegments) -> dict[str, object]:
        return train_configured_model(
            self.spec,
            self.qlib_dir,
            destination,
            segments,
        )

    def rank(
        self,
        prediction_date: date,
        eligible_instruments: set[str] | None = None,
    ) -> dict[str, object]:
        return predict_configured_model(
            self.spec,
            self.qlib_dir,
            self.artifact_dir,
            prediction_date,
            eligible_instruments,
        )

    def date_range(self) -> tuple[date, date] | None:
        return self._qlib.date_range()

    def available_instruments(self, target_date: date) -> set[str] | None:
        return self._qlib.available_instruments(target_date)


def create_research_model(
    config: AppConfig, spec: ModelSpec
) -> ConfiguredResearchModel:
    return ConfiguredResearchModel(config, spec)


@dataclass(frozen=True)
class ModelSegments:
    train_start: date
    train_end: date
    valid_start: date
    valid_end: date
    test_start: date
    test_end: date

    def __post_init__(self) -> None:
        if not (
            self.train_start <= self.train_end
            < self.valid_start <= self.valid_end
            < self.test_start <= self.test_end
        ):
            raise ValueError("模型数据区间必须有序且互不重叠")


def train_configured_model(
    spec: ModelSpec,
    qlib_dir: Path,
    artifact_dir: Path,
    segments: ModelSegments,
) -> dict[str, object]:
    """按固定模型配置训练一个回归模型并写入研究制品。"""
    import qlib
    from qlib.constant import REG_CN
    from qlib.data.dataset import DatasetH
    from qlib.data.dataset.handler import DataHandlerLP

    set_log_context(progress="-/-", target=spec.model_id)
    qlib.init(provider_uri=str(qlib_dir), region=REG_CN, kernels=2)
    label_fields, label_names = _handler_label_spec(spec)
    handler = _configured_handler(spec)(
        instruments="all",
        start_time=segments.train_start,
        end_time=segments.test_end,
        fit_start_time=segments.train_start,
        fit_end_time=segments.train_end,
        label=(label_fields, label_names),
    )
    dataset = DatasetH(
        handler=handler,
        segments={
            "train": (segments.train_start, segments.train_end),
            "valid": (segments.valid_start, segments.valid_end),
            "test": (segments.test_start, segments.test_end),
        },
    )
    set_log_context(progress="-/-", target="训练数据")
    train = dataset.prepare("train", col_set=["feature", "label"], data_key=DataHandlerLP.DK_L)
    valid = dataset.prepare("valid", col_set=["feature", "label"], data_key=DataHandlerLP.DK_L)
    test_features = dataset.prepare("test", col_set="feature", data_key=DataHandlerLP.DK_I)
    if train.empty or valid.empty or test_features.empty:
        raise ValueError(f"模型数据集为空：{spec.model_id}")
    labels = dataset.prepare("test", col_set="label", data_key=DataHandlerLP.DK_R)
    if spec.data_level == "L2" and _uses_dynamic_horizon_labels(spec):
        models = {}
        scored = pd.DataFrame(index=test_features.index)
        for index, horizon in enumerate(MULTI_HORIZONS):
            train_target = train["label"].iloc[:, index].astype(float)
            valid_target = valid["label"].iloc[:, index].astype(float)
            train_mask = train_target.notna()
            valid_mask = valid_target.notna()
            child = _fit_model(
                spec,
                train["feature"].loc[train_mask],
                train_target.loc[train_mask],
                valid["feature"].loc[valid_mask],
                valid_target.loc[valid_mask],
                horizon,
            )
            models[horizon] = child
            scored[f"score_h{horizon}"] = _model_predict(child, test_features)
            scored[f"label_h{horizon}"] = labels.iloc[:, index]
        scored["score"] = scored[[f"score_h{horizon}" for horizon in MULTI_HORIZONS]].max(axis=1)
        scored["label"] = scored[[f"label_h{horizon}" for horizon in MULTI_HORIZONS]].max(axis=1, skipna=False)
        model = {"type": "multi_horizon", "models": models, "horizons": MULTI_HORIZONS}
    else:
        train_target = train["label"].iloc[:, 0].astype(float)
        valid_target = valid["label"].iloc[:, 0].astype(float)
        model = _fit_model(
            spec,
            train["feature"],
            train_target,
            valid["feature"],
            valid_target,
            1,
        )
        scored = pd.DataFrame(
            {"score": _model_predict(model, test_features), "label": labels.iloc[:, 0]},
            index=test_features.index,
        )
    scored.index.names = ["datetime", "instrument"]
    set_log_context(progress="-/-", target=str(artifact_dir))
    return _persist_training_artifacts(
        spec,
        model,
        scored,
        artifact_dir,
        segments,
        len(train),
        len(valid),
        train["feature"].shape[1],
    )


def _handler_label_spec(spec: ModelSpec) -> tuple[list[str], list[str]]:
    if spec.data_level == "L2" and _uses_dynamic_horizon_labels(spec):
        return (
            [f"$label_h{horizon}" for horizon in MULTI_HORIZONS],
            [f"LABEL{horizon}" for horizon in MULTI_HORIZONS],
        )
    return ["$label"], ["LABEL0"]


def _uses_dynamic_horizon_labels(spec: ModelSpec) -> bool:
    return "dynamic-holding-value" in spec.strategy.label_contract


def _fit_model(
    spec: ModelSpec,
    train_features: pd.DataFrame,
    train_target: pd.Series,
    valid_features: pd.DataFrame,
    valid_target: pd.Series,
    horizon: int,
):
    if spec.algorithm == "Ensemble":
        members = dict(spec.algorithm_parameters.get("members") or {})
        if not members:
            raise ValueError("集成模型没有配置成员")
        models = {
            algorithm: _fit_model(
                replace(
                    spec,
                    algorithm=str(algorithm),
                    algorithm_parameters=dict(parameters),
                    training_objective="regression",
                ),
                train_features,
                train_target,
                valid_features,
                valid_target,
                horizon,
            )
            for algorithm, parameters in members.items()
        }
        return {"type": "rank_ensemble", "models": models}
    model = _configured_estimator(spec)
    set_log_context(progress="0/300", target=f"{spec.algorithm}:H{horizon}")
    if spec.training_objective == "ranking":
        import lightgbm as lgb

        train_features, train_relevance, train_groups = _ranking_dataset(
            train_features, train_target
        )
        valid_features, valid_relevance, valid_groups = _ranking_dataset(
            valid_features, valid_target
        )
        model.fit(
            train_features,
            train_relevance,
            group=train_groups,
            eval_set=[(valid_features, valid_relevance)],
            eval_group=[valid_groups],
            eval_at=[5, 10, 20],
            callbacks=[
                lgb.early_stopping(EARLY_STOPPING_ROUNDS, verbose=False),
                _lightgbm_progress_callback(),
            ],
        )
    elif spec.algorithm == "LightGBM":
        import lightgbm as lgb

        model.fit(
            train_features,
            train_target,
            eval_set=[(valid_features, valid_target)],
            eval_names=["valid"],
            eval_metric="l2",
            callbacks=[
                lgb.early_stopping(EARLY_STOPPING_ROUNDS, verbose=False),
                _lightgbm_progress_callback(),
            ],
        )
    else:
        model.fit(
            train_features,
            train_target,
            eval_set=[(valid_features, valid_target)],
            verbose=False,
        )
    return model


def _ranking_dataset(
    features: pd.DataFrame, target: pd.Series
) -> tuple[pd.DataFrame, pd.Series, list[int]]:
    frame = features.copy()
    frame["__target"] = pd.to_numeric(target, errors="coerce")
    frame = frame.dropna(subset=["__target"]).sort_index(
        level=["datetime", "instrument"]
    )
    if frame.empty:
        raise ValueError("排序模型没有有效训练标签")
    relevance = frame.groupby(level="datetime")["__target"].transform(
        lambda values: (
            values.rank(method="average", pct=True).mul(4).clip(upper=3.999999)
        ).astype("int32")
    )
    groups = [
        len(group)
        for _, group in frame.groupby(level="datetime", sort=True)
    ]
    return frame.drop(columns="__target"), relevance, groups


def _configured_handler(spec: ModelSpec):
    if spec.data_level == "L1":
        return DailyAlpha158
    if spec.data_level == "L2":
        return DailyMinute5PathAlpha158
    if spec.data_level == "L3":
        return Minute1MorningPathAlpha158
    raise ValueError(f"当前阶段不支持的数据等级：{spec.data_level}")


def _configured_estimator(spec: ModelSpec):
    parameters = dict(spec.algorithm_parameters)
    if spec.algorithm == "LightGBM" and spec.training_objective == "ranking":
        import lightgbm as lgb

        return lgb.LGBMRanker(
            objective="lambdarank",
            metric="ndcg",
            n_jobs=2,
            random_state=20261030,
            verbosity=-1,
            **parameters,
        )
    if spec.algorithm == "LightGBM":
        import lightgbm as lgb

        return lgb.LGBMRegressor(
            objective="regression",
            metric="l2",
            n_jobs=2,
            random_state=20261030,
            verbosity=-1,
            **parameters,
        )
    if spec.algorithm == "XGBoost":
        import xgboost as xgb

        return xgb.XGBRegressor(
            objective="reg:squarederror",
            eval_metric="rmse",
            n_jobs=2,
            random_state=20261030,
            early_stopping_rounds=EARLY_STOPPING_ROUNDS,
            **parameters,
        )
    raise ValueError(f"不支持的模型算法：{spec.algorithm}")


def _persist_training_artifacts(
    spec: ModelSpec,
    model,
    scored: pd.DataFrame,
    artifact_dir: Path,
    segments: ModelSegments,
    train_rows: int,
    valid_rows: int,
    feature_count: int,
) -> dict[str, object]:
    evaluation = scored.dropna(subset=["score", "label"])
    if evaluation.empty:
        raise ValueError(f"测试集没有有效评分和标签：{spec.model_id}")
    metrics = _cross_sectional_metrics(evaluation)
    prediction_days = int(
        scored.dropna(subset=["score"])
        .index.get_level_values("datetime")
        .nunique()
    )
    artifact_dir.mkdir(parents=True, exist_ok=True)
    ranked_scored = rank_prediction_history(scored.reset_index())
    ranked_scored.to_parquet(
        artifact_dir / "test_predictions.parquet", index=False
    )
    with (artifact_dir / "model.pkl").open("wb") as stream:
        pickle.dump(model, stream)
    payload = {
        "modelId": spec.model_id,
        "featureLevel": spec.data_level,
        "algorithm": spec.algorithm,
        "strategyId": spec.strategy.strategy_id,
        "strategyName": spec.strategy.display_name,
        "strategyContractHash": strategy_contract_hash(spec),
        "dataFeature": spec.feature_frequency,
        "featureSet": spec.feature_set,
        "labelHorizon": spec.label_horizon,
        "labelContract": expected_label_contract(spec),
        "timeContractVersion": TRADING_TIME_CONTRACT,
        "timeContract": trading_time_contract(spec),
        "businessDescription": spec.business_description,
        "model": (
            f"{spec.algorithm} Regression"
            if spec.training_objective == "regression"
            else f"{spec.algorithm} Ranker"
        ),
        "trainingObjective": spec.training_objective,
        "label": spec.label_description,
        "labelPurgedTradeDays": spec.label_horizon + 1,
        "algorithmParameters": spec.algorithm_parameters,
        "requiredFields": spec.required_fields,
        "segments": _segments_record(segments),
        "metrics": metrics,
        "rows": len(scored),
        "labeledRows": len(evaluation),
        "predictionDays": prediction_days,
        "trainingMode": "single-pass",
        "trainRows": train_rows,
        "validRows": valid_rows,
        "featureCount": feature_count,
    }
    (artifact_dir / "metrics.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


def predict_configured_model(
    spec: ModelSpec,
    qlib_dir: Path,
    model_dir: Path,
    prediction_date: date,
    eligible_instruments: set[str] | None = None,
) -> dict[str, object]:
    metrics, calendar = _prediction_context(spec, qlib_dir, model_dir, prediction_date)
    features = _prediction_features(
        spec, qlib_dir, prediction_date, metrics["segments"], calendar
    )
    if features.empty:
        raise ValueError(f"目标日期没有可用模型特征：{prediction_date}")
    universe_rows = len(features)
    scored = _prediction_scores(model_dir, features, eligible_instruments)
    if scored.empty:
        raise ValueError(f"目标日期没有可排名股票：{prediction_date}")
    return {
        "modelId": spec.model_id,
        **_persist_prediction(
            spec, scored, metrics, model_dir, prediction_date, universe_rows
        ),
    }


def _prediction_features(spec: ModelSpec, qlib_dir: Path, prediction_date: date, segments: dict[str, str], calendar: pd.DatetimeIndex) -> pd.DataFrame:
    import qlib
    from qlib.constant import REG_CN
    from qlib.data.dataset import DatasetH
    from qlib.data.dataset.handler import DataHandlerLP

    qlib.init(provider_uri=str(qlib_dir), region=REG_CN, kernels=2)
    inference_start = max(
        calendar.min().date(),
        prediction_date - timedelta(days=PREDICTION_LOOKBACK_DAYS),
    )
    handler = _configured_handler(spec)(
        instruments="all",
        start_time=inference_start,
        end_time=prediction_date,
        fit_start_time=inference_start,
        fit_end_time=prediction_date,
        # Live inference must not drop the newest date because its future label is unavailable.
        label=_handler_label_spec(spec),
        learn_processors=[],
    )
    dataset = DatasetH(handler=handler, segments={"prediction": (prediction_date, prediction_date)})
    return dataset.prepare("prediction", col_set="feature", data_key=DataHandlerLP.DK_I)


def _prediction_context(spec: ModelSpec, qlib_dir: Path, model_dir: Path, prediction_date: date) -> tuple[dict[str, object], pd.DatetimeIndex]:
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    if metrics.get("modelId") != spec.model_id or metrics.get("strategyContractHash") != strategy_contract_hash(spec):
        raise ValueError("模型策略合同不一致；请重新准备数据并训练模型")
    calendar = pd.DatetimeIndex(pd.to_datetime((qlib_dir / "calendars" / "day.txt").read_text(encoding="utf-8").splitlines()))
    if pd.Timestamp(prediction_date) not in calendar:
        raise ValueError(f"Qlib 日历不包含预测日期：{prediction_date}")
    return metrics, calendar


def _prediction_scores(model_dir: Path, features: pd.DataFrame, eligible_instruments: set[str] | None) -> pd.DataFrame:
    if eligible_instruments is not None:
        allowed = {value.upper() for value in eligible_instruments}
        instruments = features.index.get_level_values("instrument").astype(str).str.upper()
        features = features[instruments.isin(allowed)]
        if features.empty:
            return pd.DataFrame(index=features.index)
    with (model_dir / "model.pkl").open("rb") as stream:
        model = pickle.load(stream)
    models = (
        model.get("models")
        if isinstance(model, dict) and model.get("type") == "multi_horizon"
        else None
    )
    reference_model = next(iter(models.values())) if models else model
    columns = _model_feature_names(reference_model)
    if columns:
        missing = sorted(set(columns) - set(features.columns))
        if missing:
            raise ValueError(f"预测特征缺少训练字段：{missing[:5]}")
        features = features.loc[:, columns]
    if models:
        scored = pd.DataFrame(
            {
                f"score_h{horizon}": _model_predict(child, features)
                for horizon, child in models.items()
            },
            index=features.index,
        )
        scored["score"] = scored[
            [f"score_h{horizon}" for horizon in MULTI_HORIZONS]
        ].max(axis=1)
    else:
        scored = pd.DataFrame(
            {"score": _model_predict(model, features)}, index=features.index
        )
    scored = scored.dropna(subset=["score"])
    scored.index.names = ["datetime", "instrument"]
    return scored


def _persist_prediction(
    spec: ModelSpec,
    scored: pd.DataFrame,
    metrics: dict[str, object],
    model_dir: Path,
    prediction_date: date,
    universe_rows: int,
) -> dict[str, object]:
    ranking = scored.reset_index().sort_values(["datetime", "score", "instrument"], ascending=[True, False, True]).reset_index(drop=True)
    ranking["model_rank"] = range(1, len(ranking) + 1)
    ranking = _stabilize_prediction_ranks(ranking, model_dir, prediction_date)
    ranking["label"] = float("nan")
    execution_date = (
        prediction_date
        if spec.strategy.execution_date_offset == 0
        else shift_trade_date(prediction_date, spec.strategy.execution_date_offset)
    ).isoformat()
    ranking["execution_date"] = execution_date
    ranking["generated_at"] = datetime.now(UTC).isoformat()
    ranking["contract_version"] = TRADING_TIME_CONTRACT
    ranking["ranking_contract_version"] = RANKING_CONTRACT_VERSION
    output = model_dir / "predictions" / f"ranking-{prediction_date.isoformat()}.parquet"
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".parquet.tmp")
    ranking.to_parquet(temporary, index=False)
    temporary.replace(output)
    return {
        "model": metrics["model"],
        "featureSet": metrics["featureSet"],
        "predictionDate": prediction_date.isoformat(),
        "executionDate": execution_date,
        "rankingContractVersion": RANKING_CONTRACT_VERSION,
        "universeRows": universe_rows,
        "eligibleRows": len(scored),
        "rankingRows": len(ranking),
        "path": str(output),
        "leadingRanks": [
            {
                "instrument": str(row.instrument),
                "modelRank": int(row.model_rank),
                "stableRank": int(row.stable_rank),
                "score": float(row.score),
            }
            for row in ranking.head(5).itertuples(index=False)
        ],
    }


def _stabilize_prediction_ranks(
    ranking: pd.DataFrame,
    model_dir: Path,
    prediction_date: date,
    rank_weights: tuple[float, float, float] = DEFAULT_RANK_SMOOTHING_WEIGHTS,
) -> pd.DataFrame:
    """仅使用当日及此前排名生成交易排序，生产默认保留原始排名。"""
    current = ranking.set_index("instrument")["model_rank"] / max(len(ranking), 1)
    historical: list[pd.Series] = []
    prediction_dir = model_dir / "predictions"
    if prediction_dir.is_dir():
        paths = sorted(
            path
            for path in prediction_dir.glob("ranking-*.parquet")
            if path.stem.removeprefix("ranking-") < prediction_date.isoformat()
        )[-5:]
        for path in paths:
            try:
                frame = pd.read_parquet(path, columns=["instrument", "model_rank"])
            except (OSError, ValueError, KeyError):
                continue
            if frame.empty or frame["instrument"].duplicated().any():
                continue
            ranks = pd.to_numeric(frame["model_rank"], errors="coerce")
            historical.append(
                pd.Series(
                    ranks.to_numpy(dtype="float64") / max(len(frame), 1),
                    index=frame["instrument"].astype(str),
                )
            )

    stable_score = stable_rank_scores(current, historical, rank_weights)
    ranking["stable_rank_score"] = ranking["instrument"].map(stable_score)
    ranking = ranking.sort_values(
        ["stable_rank_score", "score", "instrument"],
        ascending=[True, False, True],
    ).reset_index(drop=True)
    ranking["stable_rank"] = range(1, len(ranking) + 1)
    return ranking


def _model_feature_names(model) -> list[str]:
    if isinstance(model, dict) and model.get("type") == "rank_ensemble":
        model = next(iter(model["models"].values()))
    names = getattr(model, "feature_names_in_", None)
    if names is not None:
        return list(names)
    names = getattr(model, "feature_name_", None)
    return list(names) if names is not None else []


def _model_predict(model, features: pd.DataFrame):
    if isinstance(model, dict) and model.get("type") == "rank_ensemble":
        ranked = [
            _cross_sectional_percentile_rank(
                pd.Series(_model_predict(child, features), index=features.index)
            )
            for child in model["models"].values()
        ]
        return pd.concat(ranked, axis=1).mean(axis=1).to_numpy()
    if model.__class__.__module__.startswith("xgboost"):
        return model.predict(features)
    best_iteration = getattr(model, "best_iteration_", None)
    kwargs = {"num_iteration": best_iteration} if best_iteration else {}
    return model.predict(features, **kwargs)


def _cross_sectional_percentile_rank(scores: pd.Series) -> pd.Series:
    """按交易日归一化成员分数，保证离线测试与单日实时排名一致。"""
    if isinstance(scores.index, pd.MultiIndex) and "datetime" in scores.index.names:
        return scores.groupby(level="datetime").rank(method="average", pct=True)
    return scores.rank(method="average", pct=True)


def _cross_sectional_metrics(frame: pd.DataFrame) -> dict[str, object]:
    rows = [_daily_correlations(group) for _, group in frame.groupby(level="datetime", sort=True)]
    daily = pd.DataFrame(rows)
    rank_ic = daily["rankIc"].dropna()
    quantile_spreads = [
        _daily_quantile_spread(group)
        for _, group in frame.groupby(level="datetime", sort=True)
    ]
    spread = pd.Series(quantile_spreads, dtype="float64").dropna()
    quantiles = pd.DataFrame(
        [
            _daily_quantile_returns(group)
            for _, group in frame.groupby(level="datetime", sort=True)
        ]
    )
    return {
        "dailySamples": len(daily),
        "validIcDays": int(daily["ic"].notna().sum()),
        "validRankIcDays": int(daily["rankIc"].notna().sum()),
        "constantScoreDays": int(daily["constantScore"].sum()),
        "icMean": float(daily["ic"].mean()),
        "icStd": float(daily["ic"].std()),
        "rankIcMean": float(daily["rankIc"].mean()),
        "rankIcStd": float(daily["rankIc"].std()),
        "rankIcPositiveRatio": float((rank_ic > 0).mean()) if not rank_ic.empty else 0.0,
        "topBottomQuantileSpreadMean": float(spread.mean()) if not spread.empty else 0.0,
        "topBottomQuantileSpreadPositiveRatio": (
            float((spread > 0).mean()) if not spread.empty else 0.0
        ),
        "quantileReturnMeans": {
            column: (
                0.0
                if pd.isna(quantiles[column].mean())
                else float(quantiles[column].mean())
            )
            for column in quantiles.columns
        },
    }


def _daily_quantile_spread(group: pd.DataFrame) -> float:
    valid = group.dropna(subset=["score", "label"]).sort_values("score")
    if len(valid) < 20:
        return float("nan")
    size = max(1, len(valid) // 10)
    return float(valid.tail(size)["label"].mean() - valid.head(size)["label"].mean())


def _daily_quantile_returns(group: pd.DataFrame) -> dict[str, float]:
    valid = group.dropna(subset=["score", "label"]).sort_values("score")
    if len(valid) < 100:
        return {
            "top1Pct": float("nan"),
            "top5Pct": float("nan"),
            "top10Pct": float("nan"),
            "bottom10Pct": float("nan"),
        }
    result: dict[str, float] = {}
    for percentage in (1, 5, 10):
        size = max(1, int(len(valid) * percentage / 100))
        result[f"top{percentage}Pct"] = float(valid.tail(size)["label"].mean())
    bottom_size = max(1, int(len(valid) * 0.10))
    result["bottom10Pct"] = float(valid.head(bottom_size)["label"].mean())
    return result


def _daily_correlations(group: pd.DataFrame) -> dict[str, object]:
    constant_score = group["score"].nunique() < 2
    constant_label = group["label"].nunique() < 2
    return {
        "ic": float("nan") if constant_score or constant_label else group["score"].corr(group["label"], method="pearson"),
        "rankIc": float("nan") if constant_score or constant_label else group["score"].corr(group["label"], method="spearman"),
        "constantScore": constant_score,
    }


def _segments_record(segments: ModelSegments) -> dict[str, str]:
    return {key: value.isoformat() for key, value in asdict(segments).items()}


def _lightgbm_progress_callback():
    def callback(environment) -> None:
        current = environment.iteration + 1
        total = environment.end_iteration
        if current == 1 or current == total or current % 25 == 0:
            set_log_context(progress=f"{current}/{total}", target="LightGBM")
            LOGGER.info("训练迭代完成")

    callback.order = 20
    callback.before_iteration = False
    return callback


def automatic_model_segments(
    calendar_path: Path,
    maximum_days: int | None = None,
    label_horizon: int = 1,
) -> ModelSegments:
    calendar = [date.fromisoformat(value) for value in calendar_path.read_text(encoding="utf-8").splitlines() if value.strip()]
    if maximum_days is not None:
        if maximum_days <= 0:
            raise ValueError("训练窗口交易日数必须大于 0")
        calendar = calendar[-maximum_days:]
    if len(calendar) < MIN_QLIB_TRADING_DAYS:
        raise ValueError(f"自动切分至少需要 {MIN_QLIB_TRADING_DAYS} 个交易日，当前={len(calendar)}")
    ratios = tuple(Decimal(str(value)) for value in MODEL_TRAIN_SPLIT)
    if any(not ratio.is_finite() or ratio <= 0 for ratio in ratios):
        raise ValueError("训练、验证和测试比例必须全部大于 0")
    total = sum(ratios, Decimal("0"))
    train_end_index = int(Decimal(len(calendar)) * ratios[0] / total) - 1
    valid_end_index = int(Decimal(len(calendar)) * (ratios[0] + ratios[1]) / total) - 1
    purge = label_horizon + 1
    if min(train_end_index + 1, valid_end_index - train_end_index, len(calendar) - valid_end_index - 1) <= purge:
        raise ValueError("训练、验证或测试区间不足以完成 T+1 标签隔离")
    return ModelSegments(
        train_start=calendar[0],
        train_end=calendar[train_end_index - purge],
        valid_start=calendar[train_end_index + 1],
        valid_end=calendar[valid_end_index - purge],
        test_start=calendar[valid_end_index + 1],
        test_end=calendar[-1 - purge],
    )


def walk_forward_model_segments(
    calendar_path: Path,
    *,
    train_months: int = 24,
    valid_months: int = 6,
    test_months: int = 6,
    step_months: int = 3,
    label_horizon: int = 1,
    minimum_windows: int = 6,
) -> tuple[ModelSegments, ...]:
    """生成固定月长、只向前滚动且带标签隔离的稳定性评估窗口。"""
    calendar = pd.DatetimeIndex(
        pd.to_datetime(calendar_path.read_text(encoding="utf-8").splitlines())
    ).sort_values()
    if calendar.empty:
        raise ValueError("交易日历为空，无法生成 walk-forward 窗口")
    purge = label_horizon + 1
    first_test_target = calendar.min() + pd.DateOffset(
        months=train_months + valid_months
    )
    final_test_target = calendar.max() - pd.DateOffset(months=test_months)
    windows: list[ModelSegments] = []
    test_target = first_test_target
    while test_target <= final_test_target:
        train_target = test_target - pd.DateOffset(months=train_months + valid_months)
        valid_target = test_target - pd.DateOffset(months=valid_months)
        test_end_target = test_target + pd.DateOffset(months=test_months)
        train_days = calendar[(calendar >= train_target) & (calendar < valid_target)]
        valid_days = calendar[(calendar >= valid_target) & (calendar < test_target)]
        test_days = calendar[(calendar >= test_target) & (calendar < test_end_target)]
        if min(len(train_days), len(valid_days), len(test_days)) > purge:
            windows.append(
                ModelSegments(
                    train_start=train_days[0].date(),
                    train_end=train_days[-1 - purge].date(),
                    valid_start=valid_days[0].date(),
                    valid_end=valid_days[-1 - purge].date(),
                    test_start=test_days[0].date(),
                    test_end=test_days[-1 - purge].date(),
                )
            )
        test_target += pd.DateOffset(months=step_months)
    if len(windows) < minimum_windows:
        raise ValueError(
            f"walk-forward 至少需要 {minimum_windows} 个窗口，当前只能生成 {len(windows)} 个"
        )
    return tuple(windows)


# AI_GENERATE_END------------- --------------------------------------------
