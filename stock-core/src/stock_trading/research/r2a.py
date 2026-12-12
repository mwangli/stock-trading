# AI_GENERATE_START-1

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from stock_trading.research.config import resolve_model_spec
from stock_trading.research.ranking import rank_prediction_history

if TYPE_CHECKING:
    from stock_trading.research.candidates import StudySplit


R2A_CANDIDATES = (
    "r2a_zero",
    "r2a_mu_xgboost",
    "r2a_fill_lightgbm",
    "r2a_joint",
)


@dataclass
class R2AComponents:
    columns: tuple[str, ...]
    fill_model: Any
    fill_calibrator: Any
    mu_model: Any
    fill_classifier_mode: str


def fit_r2a_components(
    features: pd.DataFrame,
    observations: pd.DataFrame,
    split: StudySplit,
) -> tuple[R2AComponents, dict[str, Any]]:
    """用训练、早停和独立校准时间块拟合 R2-A 的共享部件。"""
    features, observations = _validated_inputs(features, observations)
    _validate_split(split)
    columns = tuple(features.columns)
    fill_target = observations["entry_feasible"].astype("float64")
    mu_target = observations["label"].where(observations["entry_feasible"].eq(True))

    fill_train_x, fill_train_y = _fit_block(features, fill_target, split.train_start, split.train_end)
    fill_early_x, fill_early_y = _fit_block(features, fill_target, split.early_start, split.early_end)
    mu_train_x, mu_train_y = _fit_block(features, mu_target, split.train_start, split.train_end)
    mu_early_x, mu_early_y = _fit_block(features, mu_target, split.early_start, split.early_end)

    fill_spec = resolve_model_spec("L1_daily_LightGBM")
    mu_spec = resolve_model_spec("L1_daily_XGBoost")
    from stock_trading.research.model import _fit_binary_classifier, _fit_model

    fill_model, fill_classifier_mode = _fit_binary_classifier(
        fill_spec,
        fill_train_x,
        fill_train_y,
        fill_early_x,
        fill_early_y,
        "R2AEntryFeasible",
    )
    mu_model = _fit_model(
        mu_spec,
        mu_train_x,
        mu_train_y,
        mu_early_x,
        mu_early_y,
        1,
    )

    calibration_x, calibration_y = _fit_block(
        features,
        fill_target,
        split.calibration_start,
        split.calibration_end,
    )
    fill_probability = _binary_probability(fill_model, calibration_x)
    fill_calibrator = _fit_sigmoid_calibrator(fill_probability, calibration_y)
    components = R2AComponents(
        columns=columns,
        fill_model=fill_model,
        fill_calibrator=fill_calibrator,
        mu_model=mu_model,
        fill_classifier_mode=fill_classifier_mode,
    )
    metadata: dict[str, Any] = {
        "candidateFamily": "R2-A",
        "researchOnly": True,
        "featureContract": "174 D-close-known features",
        "fillTarget": "CandidateData.observations.entry_feasible",
        "muTarget": "CandidateData.label conditioned on historical entry_feasible and known label",
        "jointFormula": "calibrated_p_fill * raw_mu",
        "split": asdict(split),
        "featureNames": list(columns),
        "featureCount": len(columns),
        "fill": {
            "algorithm": fill_spec.algorithm,
            "algorithmParameters": dict(fill_spec.algorithm_parameters),
            "classifierMode": fill_classifier_mode,
            "trainingRows": len(fill_train_y),
            "earlyStoppingRows": len(fill_early_y),
            "calibrationRows": len(calibration_y),
            "calibration": "sigmoid_chronological_disjoint_block",
        },
        "mu": {
            "algorithm": mu_spec.algorithm,
            "algorithmParameters": dict(mu_spec.algorithm_parameters),
            "trainingRows": len(mu_train_y),
            "earlyStoppingRows": len(mu_early_y),
            "targetCondition": "historical_entry_feasible_and_known_label",
        },
        "testUniverseFilteredByFutureFacts": False,
    }
    return components, metadata


def score_r2a(
    candidate: str,
    components: R2AComponents | None,
    features: pd.DataFrame,
    observations: pd.DataFrame,
) -> pd.DataFrame:
    """在完整候选池中保存 R2-A 分量并生成稳定完整排名。"""
    if candidate not in R2A_CANDIDATES:
        raise ValueError(f"不支持的 R2-A 候选：{candidate}")
    features, observations = _validated_inputs(features, observations)
    frame = observations.copy()
    if candidate == "r2a_zero":
        values = np.zeros(len(frame), dtype="float64")
        frame["p_fill"] = values
        frame["raw_mu"] = values
        frame["joint_score"] = values
        frame["score"] = values
        frame["prediction_available"] = True
    else:
        if components is None:
            raise ValueError("非零 R2-A 候选必须提供已冻结部件")
        inputs = _component_features(features, components)
        p_fill = _calibrated_fill_probability(
            components.fill_model,
            components.fill_calibrator,
            inputs,
        )
        raw_mu = _regression_prediction(components.mu_model, inputs)
        joint_score = p_fill * raw_mu
        frame["p_fill"] = p_fill
        frame["raw_mu"] = raw_mu
        frame["joint_score"] = joint_score
        if candidate == "r2a_mu_xgboost":
            score = raw_mu
        elif candidate == "r2a_fill_lightgbm":
            score = p_fill
        else:
            score = joint_score
        frame["score"] = score
        frame["prediction_available"] = np.isfinite(score)
    ranked = rank_prediction_history(frame.reset_index())
    ranked.attrs["candidateId"] = candidate
    ranked.attrs["predictionContract"] = "full_pool_no_future_fact_filter"
    return ranked


def r2a_prediction_metrics(frame: pd.DataFrame) -> dict[str, Any]:
    """报告冻结排名上的可成交概率、条件收益和执行诊断指标。"""
    required = {
        "datetime",
        "instrument",
        "entry_feasible",
        "label",
        "p_fill",
        "raw_mu",
        "prediction_available",
        "model_rank",
    }
    missing = sorted(required - set(frame.columns))
    if missing:
        raise ValueError(f"R2-A 评分结果缺少字段：{missing}")
    full_pool = frame.copy()
    fill = full_pool.loc[
        full_pool["entry_feasible"].notna() & np.isfinite(full_pool["p_fill"])
    ]
    conditional_mu = full_pool.loc[
        full_pool["entry_feasible"].eq(True)
        & full_pool["label"].notna()
        & np.isfinite(full_pool["raw_mu"])
    ]
    top1 = full_pool.sort_values(["datetime", "model_rank", "instrument"]).groupby(
        "datetime", sort=True, as_index=False
    ).head(1)
    first_entry = full_pool.loc[full_pool["entry_feasible"].eq(True)].sort_values(
        ["datetime", "model_rank", "instrument"]
    ).groupby("datetime", sort=True, as_index=False).head(1)
    return {
        "predictionRows": len(full_pool),
        "predictionDays": int(full_pool["datetime"].nunique()),
        "missingPredictionsRankedLast": int((~full_pool["prediction_available"].eq(True)).sum()),
        "fillRows": len(fill),
        "fillAuc": _binary_auc(fill["entry_feasible"], fill["p_fill"]),
        "fillBrier": _brier(fill["entry_feasible"], fill["p_fill"]),
        "fillLogLoss": _log_loss(fill["entry_feasible"], fill["p_fill"]),
        "conditionalMuRows": len(conditional_mu),
        "conditionalMuMae": _finite_mean(
            (conditional_mu["raw_mu"] - conditional_mu["label"]).abs()
        ),
        "firstEntryFeasibleLabelMeanReturn": _finite_mean(first_entry["label"]),
        "firstEntryFeasibleLabelCoverage": (
            float(first_entry["label"].notna().mean()) if len(first_entry) else None
        ),
        "top1EntryInfeasibleRatio": (
            float((~top1["entry_feasible"].eq(True)).mean()) if len(top1) else None
        ),
        "testUniverseFilteredByFutureFacts": False,
    }


def _validated_inputs(
    features: pd.DataFrame,
    observations: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if not isinstance(features.index, pd.MultiIndex) or not isinstance(observations.index, pd.MultiIndex):
        raise ValueError("features 和 observations 必须使用 datetime/instrument MultiIndex")
    if list(features.index.names) != ["datetime", "instrument"] or list(observations.index.names) != ["datetime", "instrument"]:
        raise ValueError("MultiIndex 名称必须为 datetime, instrument")
    if features.index.has_duplicates or observations.index.has_duplicates:
        raise ValueError("R2-A 输入索引不能重复")
    required = {"entry_feasible", "label"}
    missing = sorted(required - set(observations.columns))
    if missing:
        raise ValueError(f"observations 缺少字段：{missing}")
    future_fact_columns = {"entry_feasible", "exit_feasible", "label", "label_reason"}
    leaked = sorted(future_fact_columns & set(features.columns))
    if leaked:
        raise ValueError(f"R2-A 特征不能包含未来事实字段：{leaked}")
    features = features.sort_index()
    observations = observations.reindex(features.index)
    if observations["entry_feasible"].isna().any():
        raise ValueError("完整特征池必须具备 entry_feasible 观测")
    return features, observations


def _validate_split(split: StudySplit) -> None:
    boundaries = (
        (split.train_start, split.train_end),
        (split.early_start, split.early_end),
        (split.calibration_start, split.calibration_end),
        (split.selection_start, split.selection_end),
        (split.test_start, split.test_end),
    )
    dates = [(pd.Timestamp(start), pd.Timestamp(end)) for start, end in boundaries]
    if any(start > end for start, end in dates):
        raise ValueError("R2-A 时间块起止日期必须有序")
    if any(left[1] >= right[0] for left, right in zip(dates, dates[1:])):
        raise ValueError("R2-A 训练、早停、校准、选择和测试时间块必须严格前后分离")


def _fit_block(
    features: pd.DataFrame,
    target: pd.Series,
    start: str,
    end: str,
) -> tuple[pd.DataFrame, pd.Series]:
    dates = features.index.get_level_values("datetime")
    mask = (dates >= pd.Timestamp(start)) & (dates <= pd.Timestamp(end))
    labels = target.loc[mask].dropna()
    if labels.empty:
        raise ValueError(f"R2-A 时间块没有可用目标：{start} 至 {end}")
    return features.loc[labels.index], labels


def _fit_sigmoid_calibrator(probability: np.ndarray, target: pd.Series):
    from sklearn.linear_model import LogisticRegression

    values = _logits(probability)
    labels = target.astype(int)
    if labels.nunique() < 2:
        raise ValueError("R2-A 校准块必须同时包含可买和不可买样本")
    return LogisticRegression(random_state=20261212, C=1e6).fit(
        values.reshape(-1, 1), labels
    )


def _component_features(features: pd.DataFrame, components: R2AComponents) -> pd.DataFrame:
    missing = sorted(set(components.columns) - set(features.columns))
    if missing:
        raise ValueError(f"R2-A 评分特征缺少训练字段：{missing[:5]}")
    return features.loc[:, components.columns]


def _calibrated_fill_probability(model: Any, calibrator: Any, features: pd.DataFrame) -> np.ndarray:
    probability = _binary_probability(model, features)
    calibrated = _binary_probability(calibrator, _logits(probability).reshape(-1, 1))
    return np.asarray(calibrated, dtype="float64")


def _binary_probability(model: Any, features: pd.DataFrame | np.ndarray) -> np.ndarray:
    probability = np.asarray(model.predict_proba(features), dtype="float64")
    classes = list(getattr(model, "classes_", (0, 1)))
    if 1 not in classes:
        return np.zeros(len(probability), dtype="float64")
    return probability[:, classes.index(1)]


def _regression_prediction(model: Any, features: pd.DataFrame) -> np.ndarray:
    kwargs: dict[str, Any] = {}
    best_iteration = getattr(model, "best_iteration_", None)
    if best_iteration:
        kwargs["num_iteration"] = best_iteration
    return np.asarray(model.predict(features, **kwargs), dtype="float64")


def _logits(probability: np.ndarray) -> np.ndarray:
    values = np.clip(np.asarray(probability, dtype="float64"), 1e-6, 1 - 1e-6)
    return np.log(values / (1 - values))


def _binary_auc(target: pd.Series, probability: pd.Series) -> float | None:
    observed = pd.DataFrame({"target": target, "probability": probability}).dropna()
    if observed.empty or observed["target"].nunique() < 2:
        return None
    ranks = observed["probability"].rank(method="average")
    positives = observed["target"].astype(bool)
    positive_count = int(positives.sum())
    negative_count = len(observed) - positive_count
    return float(
        (ranks.loc[positives].sum() - positive_count * (positive_count + 1) / 2)
        / (positive_count * negative_count)
    )


def _brier(target: pd.Series, probability: pd.Series) -> float | None:
    if len(target) == 0:
        return None
    return float(((probability - target.astype(float)) ** 2).mean())


def _log_loss(target: pd.Series, probability: pd.Series) -> float | None:
    if len(target) == 0:
        return None
    values = probability.clip(1e-15, 1 - 1e-15)
    labels = target.astype(float)
    return float(-(labels * np.log(values) + (1 - labels) * np.log(1 - values)).mean())


def _finite_mean(values: pd.Series) -> float | None:
    value = values.mean()
    return float(value) if pd.notna(value) and np.isfinite(value) else None


# AI_GENERATE_END-1
