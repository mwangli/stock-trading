# AI_GENERATE_START-------------------------- ----------------------------------------------

from __future__ import annotations

import json
import logging
import pickle
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from stock_trading.config import AppConfig, MODEL_TRAIN_SPLIT, TRADING_TIME_CONTRACT
from stock_trading.market.domain import shift_trade_date
from stock_trading.research.config import (
    MIN_QLIB_TRADING_DAYS,
    ModelSpec,
    PredictionModelSpec,
    RANKING_CONTRACT_VERSION,
    expected_label_contract,
    expected_qlib_contract,
    strategy_contract_hash,
    trading_time_contract,
)
from stock_trading.research.dataset import (
    DailyAlpha158,
    DailyMinute5PathAlpha158,
    DailyMinute5TradabilityAlpha158,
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
TWO_STAGE_SCORE_FORMULA = (
    "profitable_execution_probability_rank_with_conditional_return_tie_break_v2"
)
CONDITIONAL_RETURN_TIE_BREAK_WEIGHT = 1e-6
DOWNSIDE_RETURN_PENALTY = 2.0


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


def _prediction_data_contract(spec: PredictionModelSpec, qlib_dir: Path) -> pd.DatetimeIndex:
    from stock_trading.research.dataset import prediction_basic_features

    if spec.data_level != "L1" or spec.feature_frequency != "daily":
        raise ValueError("方向预测只支持 L1 日线")
    if spec.target_contract != "next-trading-day-close-direction-v1":
        raise ValueError("方向预测目标合同不匹配")
    prediction_basic_features(spec.feature_contract)
    if qlib_dir.name != spec.dataset_id:
        raise ValueError("预测数据集目录与模型合同不一致")
    contract = f"prediction-v1:{spec.dataset_id}:{spec.feature_contract}:{spec.target_contract}"
    if (qlib_dir / ".contract-version").read_text(encoding="ascii").strip() != contract:
        raise ValueError("预测数据集合同不一致")
    calendar = pd.DatetimeIndex(pd.to_datetime(
        (qlib_dir / "calendars" / "day.txt").read_text(encoding="utf-8").splitlines(), errors="raise"
    ))
    if calendar.empty or not calendar.is_monotonic_increasing or calendar.has_duplicates:
        raise ValueError("预测数据集交易日历无效")
    return calendar


def _prediction_direction_features(
    spec: PredictionModelSpec, qlib_dir: Path, start: date, end: date, *, include_label: bool,
) -> tuple[pd.DataFrame, pd.Series | None]:
    import qlib
    from qlib.constant import REG_CN
    from qlib.contrib.data.loader import Alpha158DL
    from qlib.data import D
    from stock_trading.market.domain import normalize_instrument
    from stock_trading.research.candidate_data import _retain_signal_features
    from stock_trading.research.dataset import prediction_basic_features

    fields, names = Alpha158DL.get_feature_config()
    fields.extend(f"${field}" for field in prediction_basic_features(spec.feature_contract))
    names.extend(field.upper() for field in prediction_basic_features(spec.feature_contract))
    if len(set(names)) != len(names):
        raise ValueError("预测特征名称重复")
    qlib.init(provider_uri=str(qlib_dir), region=REG_CN, kernels=1, expression_cache=None, dataset_cache=None)
    expressions = fields + ["$close"] + (["$label"] if include_label else [])
    frame = D.features(D.instruments(market="all"), expressions, start_time=start, end_time=end, freq="day", disk_cache=0)
    frame.columns = names + ["__signal_close"] + (["__label"] if include_label else [])
    features = _retain_signal_features(frame, names).replace([np.inf, -np.inf], np.nan)
    if features.index.has_duplicates:
        raise ValueError("预测特征包含重复日期和证券")
    labels = None
    if include_label:
        labels = frame["__label"].copy().reorder_levels(["datetime", "instrument"])
        labels.index = pd.MultiIndex.from_arrays(
            [pd.to_datetime(labels.index.get_level_values("datetime")),
             labels.index.get_level_values("instrument").map(normalize_instrument)],
            names=["datetime", "instrument"],
        )
        if labels.index.has_duplicates:
            raise ValueError("预测标签包含重复日期和证券")
        labels = pd.to_numeric(labels.reindex(features.index), errors="coerce")
    return features, labels


def _direction_rankings(features: pd.DataFrame, pipeline, model_id: str, artifact_hash: str) -> pd.DataFrame:
    available = features.notna().any(axis=1)
    features = features.loc[available]
    if features.empty:
        raise ValueError("预测区间没有可评分特征")
    probability = pipeline.predict_proba(features)[:, list(pipeline.classes_).index(1)]
    if not np.isfinite(probability).all() or ((probability < 0) | (probability > 1)).any():
        raise ValueError("模型得分无效")
    result = pd.DataFrame({"score": probability}, index=features.index).reset_index()
    result = result.sort_values(["datetime", "score", "instrument"], ascending=[True, False, True]).reset_index(drop=True)
    result["model_rank"] = result.groupby("datetime", sort=False).cumcount() + 1
    result["model_id"] = model_id
    result["model_artifact_hash"] = artifact_hash
    result["generated_at"] = datetime.now(UTC).isoformat()
    return result


def train_direction_prediction(
    spec: PredictionModelSpec, qlib_dir: Path, artifact_dir: Path, segments: ModelSegments,
) -> dict[str, object]:
    import hashlib
    import tempfile
    import warnings
    from stock_trading.runtime.jobs import execution_lock
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    qlib_dir, artifact_dir = Path(qlib_dir), Path(artifact_dir)
    calendar = _prediction_data_contract(spec, qlib_dir)
    if artifact_dir.name != spec.model_id or artifact_dir.exists():
        raise ValueError("独立模型目录名称不匹配或已存在")
    boundaries = (segments.train_start, segments.train_end, segments.valid_start,
                  segments.valid_end, segments.test_start, segments.test_end)
    positions = [calendar.get_indexer([pd.Timestamp(value)])[0] for value in boundaries]
    if any(position < 0 for position in positions):
        raise ValueError("训练、验证和测试边界必须为数据集交易日")
    if positions[1] + 1 >= positions[2] or positions[3] + 1 >= positions[4] or positions[5] + 1 >= len(calendar):
        raise ValueError("次日标签跨越数据分段或尚未成熟")
    features, labels = _prediction_direction_features(spec, qlib_dir, segments.train_start, segments.test_end, include_label=True)
    if labels is None or features.empty:
        raise ValueError("方向模型训练特征或标签为空")
    feature_names = list(features.columns)
    sample_dates = features.index.get_level_values("datetime")
    sample_available = features.notna().any(axis=1)
    valid_label = labels.isin([0.0, 1.0]) & sample_available
    masks = {
        "train": valid_label & (sample_dates >= pd.Timestamp(segments.train_start)) & (sample_dates <= pd.Timestamp(segments.train_end)),
        "valid": valid_label & (sample_dates >= pd.Timestamp(segments.valid_start)) & (sample_dates <= pd.Timestamp(segments.valid_end)),
        "test": valid_label & (sample_dates >= pd.Timestamp(segments.test_start)) & (sample_dates <= pd.Timestamp(segments.test_end)),
    }
    if any(not mask.any() for mask in masks.values()) or labels[masks["train"]].nunique() != 2:
        raise ValueError("方向模型分段样本不足或训练标签未包含两个类别")
    pipeline = make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
                             LogisticRegression(C=1, max_iter=1000, random_state=20261030))
    with warnings.catch_warnings():
        warnings.simplefilter("error", ConvergenceWarning)
        pipeline.fit(features.loc[masks["train"], feature_names], labels[masks["train"]].astype(int))
    if set(pipeline.classes_) != {0, 1}:
        raise ValueError("方向模型类别不完整")
    model = {"model_type": "research_linear_raw_rank", "pipeline": pipeline, "feature_names": feature_names,
             "feature_contract": spec.feature_contract, "target_contract": spec.target_contract,
             "model_id": spec.model_id, "dataset_id": spec.dataset_id}
    artifact_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".prediction-training-", dir=artifact_dir.parent) as temporary:
        staging = Path(temporary) / spec.model_id
        staging.mkdir()
        with (staging / "model.pkl").open("xb") as stream:
            pickle.dump(model, stream, protocol=pickle.HIGHEST_PROTOCOL)
        with (staging / "model.pkl").open("rb") as stream:
            artifact_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        test_period = (sample_dates >= pd.Timestamp(segments.test_start)) & (sample_dates <= pd.Timestamp(segments.test_end))
        test_predictions = _direction_rankings(features.loc[test_period & sample_available, feature_names], pipeline, spec.model_id, artifact_hash)
        label_frame = labels.loc[test_period].rename("label").reset_index()
        test_predictions = test_predictions.merge(label_frame, on=["datetime", "instrument"], how="left", validate="one_to_one")
        test_predictions.to_parquet(staging / "test_predictions.parquet", index=False)
        split = {name: getattr(segments, name).isoformat() for name in
                 ("train_start", "train_end", "valid_start", "valid_end", "test_start", "test_end")}
        metrics = {
            "modelId": spec.model_id, "datasetId": spec.dataset_id, "algorithm": "LogisticRegression",
            "model": "LogisticRegression", "featureSet": spec.feature_contract,
            "trainingObjective": "direction", "featureContract": spec.feature_contract,
            "targetContract": spec.target_contract, "featureNames": feature_names, "segments": split,
            "trainRows": int(masks["train"].sum()), "validRows": int(masks["valid"].sum()),
            "testRows": int(masks["test"].sum()), "positiveClass": 1, "modelArtifactHash": artifact_hash,
            "trainedAt": datetime.now(UTC).isoformat(),
            "scoreSemantics": "uncalibrated positive-class probability",
        }
        (staging / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        manifest = {"modelId": spec.model_id, "datasetId": spec.dataset_id, "featureContract": spec.feature_contract,
                    "targetContract": spec.target_contract, "featureNames": feature_names, "segments": split,
                    "modelArtifactHash": artifact_hash, "parameters": {"C": 1, "max_iter": 1000, "random_state": 20261030}}
        (staging / "model_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        from stock_trading.research.artifacts import validate_model_artifacts

        validate_model_artifacts(staging, spec)
        with execution_lock(artifact_dir.parent / f".{spec.model_id}.lock", wait=True):
            if artifact_dir.exists():
                raise ValueError("独立模型目录已存在，拒绝覆盖")
            staging.rename(artifact_dir)
    return metrics


def predict_direction_model(
    spec: PredictionModelSpec, qlib_dir: Path, model_dir: Path, prediction_date: date,
    expected_instruments: set[str],
) -> pd.DataFrame:
    import hashlib

    qlib_dir, model_dir = Path(qlib_dir), Path(model_dir)
    calendar = _prediction_data_contract(spec, qlib_dir)
    if pd.Timestamp(prediction_date) not in calendar or model_dir.name != spec.model_id:
        raise ValueError("预测日期或模型目录不匹配")
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    if (metrics.get("modelId") != spec.model_id or metrics.get("datasetId") != spec.dataset_id
            or metrics.get("featureContract") != spec.feature_contract or metrics.get("targetContract") != spec.target_contract):
        raise ValueError("模型预测合同不一致")
    test_end = pd.Timestamp(metrics["segments"]["test_end"])
    trained_at = datetime.fromisoformat(metrics["trainedAt"])
    if trained_at.tzinfo is None or trained_at > datetime.now(UTC):
        raise ValueError("模型训练完成时间无效")
    from zoneinfo import ZoneInfo

    if prediction_date < trained_at.astimezone(ZoneInfo("Asia/Shanghai")).date():
        raise ValueError("不能使用生成时间晚于预测日期的模型")
    test_end_position = calendar.get_indexer([test_end])[0]
    prediction_position = calendar.get_indexer([pd.Timestamp(prediction_date)])[0]
    if test_end_position < 0 or prediction_position <= test_end_position + 1:
        raise ValueError("预测日期必须晚于测试标签成熟日期")
    with (model_dir / "model.pkl").open("rb") as stream:
        content = stream.read()
    artifact_hash = hashlib.sha256(content).hexdigest()
    if artifact_hash != metrics.get("modelArtifactHash"):
        raise ValueError("模型文件哈希不一致")
    model = pickle.loads(content)
    if (not isinstance(model, dict) or model.get("model_type") != "research_linear_raw_rank"
            or model.get("model_id") != spec.model_id or model.get("dataset_id") != spec.dataset_id
            or model.get("feature_contract") != spec.feature_contract or model.get("target_contract") != spec.target_contract
            or model.get("feature_names") != metrics.get("featureNames")):
        raise ValueError("模型文件与预测合同不一致")
    features, _ = _prediction_direction_features(spec, qlib_dir, prediction_date, prediction_date, include_label=False)
    names = model["feature_names"]
    if list(features.columns) != names:
        raise ValueError("模型推理特征与训练特征不一致")
    from stock_trading.market.domain import normalize_instrument

    expected = {normalize_instrument(code) for code in expected_instruments}
    scored = set(features.loc[features.notna().any(axis=1)].index.get_level_values("instrument"))
    if not expected or scored != expected:
        raise ValueError("预测特征未覆盖完整股票范围，不能生成排名")
    return _direction_rankings(features.loc[:, names], model["pipeline"], spec.model_id, artifact_hash)


def train_configured_model(
    spec: ModelSpec,
    qlib_dir: Path,
    artifact_dir: Path,
    segments: ModelSegments,
) -> dict[str, object]:
    """按固定模型配置训练一个回归模型并写入研究制品。"""
    if spec.training_objective == "direction":
        raise ValueError("方向排序模型须使用方向研究流程训练")
    if (qlib_dir / ".contract-version").read_text(encoding="ascii").strip() != expected_qlib_contract(spec):
        raise ValueError("Qlib 标签或特征合同已过期；请重新准备数据")
    import qlib
    from qlib.constant import REG_CN
    from qlib.data.dataset import DatasetH
    from qlib.data.dataset.handler import DataHandlerLP

    set_log_context(progress="-/-", target=spec.model_id)
    qlib.init(provider_uri=str(qlib_dir), region=REG_CN, kernels=2)
    label_fields, label_names = _handler_label_spec(spec)
    handler_kwargs: dict[str, object] = {
        "instruments": "all",
        "start_time": segments.train_start,
        "end_time": segments.test_end,
        "fit_start_time": segments.train_start,
        "fit_end_time": segments.train_end,
        "label": (label_fields, label_names),
    }
    if spec.training_objective == "two_stage":
        # 二元可成交标签必须保持原始 0/1，不能随收益标签做截面 Z-Score。
        handler_kwargs["learn_processors"] = []
    handler = _configured_handler(spec)(
        **handler_kwargs,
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
    training_diagnostics: dict[str, object] = {}
    if spec.training_objective == "two_stage":
        train_return = train["label"].iloc[:, 0].astype(float)
        train_executable = train["label"].iloc[:, 1].astype(float)
        valid_return = valid["label"].iloc[:, 0].astype(float)
        valid_executable = valid["label"].iloc[:, 1].astype(float)
        train_profitable = (
            train_executable.eq(1.0) & train_return.gt(0.0)
        ).astype(float)
        valid_profitable = (
            valid_executable.eq(1.0) & valid_return.gt(0.0)
        ).astype(float)
        train_classifier_mask = train_executable.notna()
        valid_classifier_mask = valid_executable.notna()
        profitable_execution_model, classifier_mode = _fit_binary_classifier(
            spec,
            train["feature"].loc[train_classifier_mask],
            train_profitable.loc[train_classifier_mask],
            valid["feature"].loc[valid_classifier_mask],
            valid_profitable.loc[valid_classifier_mask],
            "ProfitableExecution",
        )
        train_return_mask = train_executable.eq(1.0) & train_return.notna()
        valid_return_mask = valid_executable.eq(1.0) & valid_return.notna()
        if not train_return_mask.any() or not valid_return_mask.any():
            raise ValueError("两阶段模型没有可用于条件收益训练的可成交样本")
        return_model = _fit_model(
            replace(spec, training_objective="regression"),
            train["feature"].loc[train_return_mask],
            _conditional_return_target(spec, train_return.loc[train_return_mask]),
            valid["feature"].loc[valid_return_mask],
            _conditional_return_target(spec, valid_return.loc[valid_return_mask]),
            1,
        )
        model = {
            "type": "two_stage",
            "profitableExecutionModel": profitable_execution_model,
            "conditionalReturnModel": return_model,
            "scoreFormula": TWO_STAGE_SCORE_FORMULA,
            "conditionalReturnTieBreakWeight": CONDITIONAL_RETURN_TIE_BREAK_WEIGHT,
            "conditionalReturnTarget": spec.conditional_return_target,
            "classifierMode": classifier_mode,
        }
        scored = _two_stage_predictions(model, test_features)
        scored["label"] = labels.iloc[:, 0]
        scored["buy_executable"] = labels.iloc[:, 1]
        scored["profitable_execution"] = (
            scored["buy_executable"].eq(1.0) & scored["label"].gt(0.0)
        ).astype(float).where(scored["buy_executable"].notna())
        training_diagnostics = _two_stage_diagnostics(
            scored,
            train_profitable.loc[train_classifier_mask],
            valid_profitable.loc[valid_classifier_mask],
            train_executable,
            valid_executable,
            int(train_return_mask.sum()),
            int(valid_return_mask.sum()),
            classifier_mode,
        )
    elif spec.data_level == "L2" and _uses_dynamic_horizon_labels(spec):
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
        training_diagnostics,
    )


def _handler_label_spec(spec: ModelSpec) -> tuple[list[str], list[str]]:
    if spec.training_objective == "two_stage":
        return ["$label", "$buy_executable"], ["LABEL0", "BUY_EXECUTABLE"]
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


def _fit_binary_classifier(
    spec: ModelSpec,
    train_features: pd.DataFrame,
    train_target: pd.Series,
    valid_features: pd.DataFrame,
    valid_target: pd.Series,
    target_name: str,
):
    import lightgbm as lgb

    if train_target.empty:
        raise ValueError("可成交分类训练集为空")
    if train_target.nunique() < 2:
        from sklearn.dummy import DummyClassifier

        model = DummyClassifier(strategy="prior")
        model.fit(train_features, train_target.astype(int))
        return model, "constant"
    model = lgb.LGBMClassifier(
        objective="binary",
        metric="binary_logloss",
        n_jobs=2,
        random_state=20261030,
        verbosity=-1,
        **dict(spec.algorithm_parameters),
    )
    set_log_context(progress="0/300", target=f"{spec.algorithm}:{target_name}")
    model.fit(
        train_features,
        train_target.astype(int),
        eval_set=[(valid_features, valid_target.astype(int))],
        eval_names=["valid"],
        eval_metric="binary_logloss",
        callbacks=[
            lgb.early_stopping(EARLY_STOPPING_ROUNDS, verbose=False),
            _lightgbm_progress_callback(),
        ],
    )
    return model, "learned"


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
        if spec.training_objective == "two_stage":
            return DailyMinute5TradabilityAlpha158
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
    training_diagnostics: dict[str, object] | None = None,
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
        "model": _model_description(spec),
        "trainingObjective": spec.training_objective,
        "label": spec.label_description,
        "conditionalReturnTarget": spec.conditional_return_target,
        "labelPurgedTradeDays": spec.label_horizon,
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
    if training_diagnostics:
        payload["tradabilityDiagnostics"] = training_diagnostics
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
    missing: list[str] = []
    if eligible_instruments is not None:
        ranked = set(scored.index.get_level_values("instrument").astype(str).str.upper())
        missing = sorted({value.upper() for value in eligible_instruments} - ranked)
        if missing:
            LOGGER.warning("目标日期缺少预测分数：数量=%d", len(missing))
    return {
        "modelId": spec.model_id,
        "missingInstruments": missing,
        **_persist_prediction(
            spec, scored, metrics, model_dir, prediction_date, universe_rows
        ),
    }


def _prediction_features(spec: ModelSpec, qlib_dir: Path, prediction_date: date, segments: dict[str, str], calendar: pd.DatetimeIndex) -> pd.DataFrame:
    import qlib
    from qlib.constant import REG_CN
    if spec.training_objective == "direction":
        from qlib.contrib.data.loader import Alpha158DL
        from qlib.data import D
        from stock_trading.research.candidate_data import _retain_signal_features
        from stock_trading.research.dataset import BASIC_FEATURE_FIELDS

        qlib.init(provider_uri=str(qlib_dir), region=REG_CN, kernels=1, expression_cache=None, dataset_cache=None)
        fields, names = Alpha158DL.get_feature_config()
        fields.extend(f"${field}" for field in BASIC_FEATURE_FIELDS)
        names.extend(field.upper() for field in BASIC_FEATURE_FIELDS)
        frame = D.features(D.instruments(market="all"), fields + ["$close"], start_time=prediction_date, end_time=prediction_date, freq="day", disk_cache=0)
        frame.columns = names + ["__signal_close"]
        features = _retain_signal_features(frame, names)
        return features.loc[features.notna().any(axis=1)]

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
    if (qlib_dir / ".contract-version").read_text(encoding="ascii").strip() != expected_qlib_contract(spec):
        raise ValueError("Qlib 标签或特征合同已过期；请重新准备数据")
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
    if isinstance(model, dict) and model.get("model_type") == "research_linear_raw_rank":
        columns = model["feature_names"]
        missing = sorted(set(columns) - set(features.columns))
        if missing:
            raise ValueError(f"预测特征缺少训练字段：{missing[:5]}")
        values = features.loc[:, columns].replace([np.inf, -np.inf], np.nan)
        pipeline = model["pipeline"]
        scores = pipeline.predict_proba(values)[:, list(pipeline.classes_).index(1)]
        scored = pd.DataFrame({"score": scores}, index=features.index)
        scored.index.names = ["datetime", "instrument"]
        return scored.dropna(subset=["score"])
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
    if isinstance(model, dict) and model.get("type") == "two_stage":
        scored = _two_stage_predictions(model, features)
    elif models:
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
    if spec.training_objective == "direction":
        ranking["stable_rank_score"] = ranking["model_rank"] / len(ranking)
        ranking["stable_rank"] = ranking["model_rank"]
    else:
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
                frame = pd.read_parquet(
                    path,
                    columns=[
                        "instrument", "model_rank", "contract_version",
                        "ranking_contract_version",
                    ],
                )
            except (OSError, ValueError, KeyError):
                continue
            if (
                frame.empty
                or frame["instrument"].duplicated().any()
                or not frame["contract_version"].eq(TRADING_TIME_CONTRACT).all()
                or not frame["ranking_contract_version"].eq(RANKING_CONTRACT_VERSION).all()
            ):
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
    if isinstance(model, dict) and model.get("type") == "two_stage":
        model = model["conditionalReturnModel"]
    if isinstance(model, dict) and model.get("type") == "rank_ensemble":
        model = next(iter(model["models"].values()))
    names = getattr(model, "feature_names_in_", None)
    if names is not None:
        return list(names)
    names = getattr(model, "feature_name_", None)
    return list(names) if names is not None else []


def _model_predict(model, features: pd.DataFrame):
    if isinstance(model, dict) and model.get("type") == "two_stage":
        return _two_stage_predictions(model, features)["score"].to_numpy()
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


def _two_stage_predictions(
    model: dict[str, object], features: pd.DataFrame
) -> pd.DataFrame:
    profitable_probability = pd.Series(
        _model_probability(model["profitableExecutionModel"], features),
        index=features.index,
        dtype="float64",
    )
    conditional_return = pd.Series(
        _model_predict(model["conditionalReturnModel"], features),
        index=features.index,
        dtype="float64",
    )
    conditional_rank = _cross_sectional_percentile_rank(conditional_return)
    profitable_rank = _cross_sectional_percentile_rank(profitable_probability)
    tie_break_weight = float(
        model.get(
            "conditionalReturnTieBreakWeight",
            CONDITIONAL_RETURN_TIE_BREAK_WEIGHT,
        )
    )
    return pd.DataFrame(
        {
            "profitable_execution_probability": profitable_probability,
            "conditional_return": conditional_return,
            "score": profitable_rank + conditional_rank * tie_break_weight,
        },
        index=features.index,
    )


def _model_probability(model, features: pd.DataFrame):
    best_iteration = getattr(model, "best_iteration_", None)
    kwargs = {"num_iteration": best_iteration} if best_iteration else {}
    probability = model.predict_proba(features, **kwargs)
    classes = list(getattr(model, "classes_", (0, 1)))
    if 1 not in classes:
        return probability[:, 0] * 0.0
    return probability[:, classes.index(1)]


def _two_stage_diagnostics(
    scored: pd.DataFrame,
    train_profitable: pd.Series,
    valid_profitable: pd.Series,
    train_executable: pd.Series,
    valid_executable: pd.Series,
    train_conditional_rows: int,
    valid_conditional_rows: int,
    classifier_mode: str,
) -> dict[str, object]:
    observed = scored.dropna(
        subset=["buy_executable", "profitable_execution_probability"]
    )
    labels = observed["profitable_execution"].astype(float)
    probability = observed["profitable_execution_probability"].astype(float).clip(
        0.0, 1.0
    )
    predicted_profitable = probability.ge(0.5)
    true_profitable = labels.eq(1.0)
    true_profitable_count = int(true_profitable.sum())
    predicted_profitable_count = int(predicted_profitable.sum())
    correctly_predicted_profitable = int(
        (predicted_profitable & true_profitable).sum()
    )
    test_conditional_rows = int(
        (observed["buy_executable"].eq(1.0) & observed["label"].notna()).sum()
    )
    return {
        "scoreFormula": TWO_STAGE_SCORE_FORMULA,
        "primarySignal": "profitable_execution_probability",
        "conditionalReturnRole": "tie_break_only",
        "conditionalReturnTieBreakWeight": CONDITIONAL_RETURN_TIE_BREAK_WEIGHT,
        "classifierMode": classifier_mode,
        "trainProfitableExecutionRate": float(train_profitable.mean()),
        "validProfitableExecutionRate": float(valid_profitable.mean()),
        "testProfitableExecutionRate": float(labels.mean()),
        "trainExecutableRate": float(train_executable.dropna().mean()),
        "validExecutableRate": float(valid_executable.dropna().mean()),
        "testExecutableRate": float(observed["buy_executable"].mean()),
        "testClassifierAuc": _binary_auc(labels, probability),
        "testClassifierBrierScore": float(((probability - labels) ** 2).mean()),
        "testClassifierAccuracy": float(
            (probability.ge(0.5).astype(float) == labels).mean()
        ),
        "testProfitableExecutionAveragePrecision": _binary_average_precision(
            labels, probability
        ),
        "testProfitableExecutionPrecision": (
            correctly_predicted_profitable / predicted_profitable_count
            if predicted_profitable_count
            else 0.0
        ),
        "testProfitableExecutionRecall": (
            correctly_predicted_profitable / true_profitable_count
            if true_profitable_count
            else 0.0
        ),
        "trainConditionalRows": train_conditional_rows,
        "validConditionalRows": valid_conditional_rows,
        "testConditionalRows": test_conditional_rows,
    }


def _binary_auc(labels: pd.Series, scores: pd.Series) -> float:
    positive = labels.eq(1.0)
    positive_count = int(positive.sum())
    negative_count = int((~positive).sum())
    if positive_count == 0 or negative_count == 0:
        return float("nan")
    ranks = scores.rank(method="average")
    return float(
        (
            ranks.loc[positive].sum()
            - positive_count * (positive_count + 1) / 2
        )
        / (positive_count * negative_count)
    )


def _binary_average_precision(labels: pd.Series, scores: pd.Series) -> float:
    observed = pd.DataFrame({"label": labels, "score": scores}).dropna()
    positive_count = int(observed["label"].eq(1.0).sum())
    if positive_count == 0:
        return 0.0
    ordered = observed.sort_values("score", ascending=False, kind="stable")
    positives = ordered["label"].eq(1.0).astype(int)
    precision = positives.cumsum() / pd.Series(
        range(1, len(positives) + 1), index=positives.index, dtype="float64"
    )
    return float(precision.loc[positives.eq(1)].sum() / positive_count)


def _model_description(spec: ModelSpec) -> str:
    if spec.training_objective == "two_stage":
        if spec.conditional_return_target == "downside_sensitive":
            return f"{spec.algorithm} Profitable Execution + Downside-Sensitive Return"
        return f"{spec.algorithm} Profitable Execution + Conditional Return"
    if spec.training_objective == "regression":
        return f"{spec.algorithm} Regression"
    return f"{spec.algorithm} Ranker"


def _conditional_return_target(spec: ModelSpec, target: pd.Series) -> pd.Series:
    if spec.conditional_return_target == "raw":
        return target
    if spec.conditional_return_target == "downside_sensitive":
        return target.where(target >= 0.0, target * DOWNSIDE_RETURN_PENALTY)
    raise ValueError(
        "不支持的条件收益目标变换："
        f"{spec.conditional_return_target}"
    )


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
    quantile_return_means = {
        column: (
            0.0
            if pd.isna(quantiles[column].mean())
            else float(quantiles[column].mean())
        )
        for column in quantiles.columns
    }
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
        "quantileReturnMeans": quantile_return_means,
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
    label_horizon: int = 2,
    *,
    split: tuple[int, int, int] | None = None,
    date_range: tuple[date, date] | None = None,
) -> ModelSegments:
    calendar = [date.fromisoformat(value) for value in calendar_path.read_text(encoding="utf-8").splitlines() if value.strip()]
    if date_range is not None:
        calendar = [day for day in calendar if date_range[0] <= day <= date_range[1]]
    if maximum_days is not None:
        if maximum_days <= 0:
            raise ValueError("训练窗口交易日数必须大于 0")
        calendar = calendar[-maximum_days:]
    if len(calendar) < MIN_QLIB_TRADING_DAYS:
        raise ValueError(f"自动切分至少需要 {MIN_QLIB_TRADING_DAYS} 个交易日，当前={len(calendar)}")
    ratios = tuple(Decimal(str(value)) for value in (split if split is not None else MODEL_TRAIN_SPLIT))
    if any(not ratio.is_finite() or ratio <= 0 for ratio in ratios):
        raise ValueError("训练、验证和测试比例必须全部大于 0")
    total = sum(ratios, Decimal("0"))
    train_end_index = int(Decimal(len(calendar)) * ratios[0] / total) - 1
    valid_end_index = int(Decimal(len(calendar)) * (ratios[0] + ratios[1]) / total) - 1
    purge = label_horizon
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
    step_months: int = 6,
    label_horizon: int = 2,
    minimum_windows: int = 6,
) -> tuple[ModelSegments, ...]:
    """生成固定月长、只向前滚动且带标签隔离的稳定性评估窗口。"""
    calendar = pd.DatetimeIndex(
        pd.to_datetime(calendar_path.read_text(encoding="utf-8").splitlines())
    ).sort_values()
    if calendar.empty:
        raise ValueError("交易日历为空，无法生成 walk-forward 窗口")
    purge = label_horizon
    first_test_target = calendar.min() + pd.DateOffset(
        months=train_months + valid_months
    )
    if len(calendar) <= purge:
        raise ValueError("交易日历不足以覆盖标签成熟跨度")
    mature_end = calendar[-1 - purge]
    windows: list[ModelSegments] = []
    test_target = first_test_target
    while test_target <= mature_end:
        train_target = test_target - pd.DateOffset(months=train_months + valid_months)
        valid_target = test_target - pd.DateOffset(months=valid_months)
        test_end_target = test_target + pd.DateOffset(months=test_months)
        train_days = calendar[(calendar >= train_target) & (calendar < valid_target)]
        valid_days = calendar[(calendar >= valid_target) & (calendar < test_target)]
        test_days = calendar[
            (calendar >= test_target)
            & (calendar < test_end_target)
            & (calendar <= mature_end)
        ]
        if min(len(train_days), len(valid_days)) > purge and len(test_days):
            windows.append(
                ModelSegments(
                    train_start=train_days[0].date(),
                    train_end=train_days[-1 - purge].date(),
                    valid_start=valid_days[0].date(),
                    valid_end=valid_days[-1 - purge].date(),
                    test_start=test_days[0].date(),
                    test_end=test_days[-1].date(),
                )
            )
        test_target += pd.DateOffset(months=step_months)
    if len(windows) < minimum_windows:
        raise ValueError(
            f"walk-forward 至少需要 {minimum_windows} 个窗口，当前只能生成 {len(windows)} 个"
        )
    return tuple(windows)


# AI_GENERATE_END-------------------------- ----------------------------------------------
