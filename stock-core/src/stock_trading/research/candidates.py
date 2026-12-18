# AI_GENERATE_START---

from __future__ import annotations

import gc
import hashlib
import json
from importlib.metadata import version
import pickle
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from stock_trading.market.storage import ParquetMarketStore
from stock_trading.performance import evaluate_research_performance
from stock_trading.research.backtest import BacktestConfig, BacktestMarketCache, PortfolioBacktester
from stock_trading.research.config import resolve_model_spec
from stock_trading.research.model import _fit_binary_classifier, _fit_model
from stock_trading.research.ranking import rank_prediction_history
from stock_trading.research.sequence import GRUReturnRegressor


SEQUENCE_CHANNELS = (
    "KMID", "KLEN", "KMID2", "KUP", "KLOW", "KSFT", "OPEN0", "HIGH0",
    "LOW0", "VWAP0", "ROC5", "ROC20", "VMA5", "VSTD5", "TURNOVER_RATE", "VOLUME_RATIO",
)
CANDIDATES = (
    "relative_lightgbm", "relative_xgboost", "direction_lightgbm",
    "return_lightgbm", "return_xgboost", "path_lightgbm", "return_gru",
    "raw_return_lightgbm", "raw_return_ridge",
)
BASELINES = CANDIDATES[:5]


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str, allow_nan=False), encoding="utf-8")


def date_slice(frame: pd.DataFrame | pd.Series, start: Any, end: Any):
    days = frame.index.get_level_values("datetime")
    return frame.loc[(days >= pd.Timestamp(start)) & (days <= pd.Timestamp(end))]


@dataclass(frozen=True)
class StudySplit:
    train_start: str
    train_end: str
    early_start: str
    early_end: str
    calibration_start: str
    calibration_end: str
    selection_start: str
    selection_end: str
    test_start: str
    test_end: str


def split_validation(calendar: pd.DatetimeIndex, train: pd.DatetimeIndex, valid: pd.DatetimeIndex, test: pd.DatetimeIndex) -> StudySplit:
    if len(train) < 60 or len(valid) < 30 or len(test) < 10:
        raise ValueError("训练、验证或测试的有效交易日不足")
    first, second = len(valid) // 3, len(valid) * 2 // 3
    groups = (train[:-2], valid[:first - 2], valid[first:second - 2], valid[second:-2], test)
    if any(group.empty for group in groups):
        raise ValueError("标签成熟隔离后切分为空")
    boundaries = [(group[0], group[-1]) for group in groups]
    for (_, left), (right, _) in zip(boundaries, boundaries[1:]):
        if calendar.get_loc(right) - calendar.get_loc(left) < 3:
            raise ValueError("时间块之间必须隔离两个标签交易日")
    return StudySplit(*(day.strftime("%Y-%m-%d") for pair in boundaries for day in pair))


def initial_split(calendar: pd.DatetimeIndex, start: date, end: date) -> StudySplit:
    days = calendar[(calendar >= pd.Timestamp(start)) & (calendar <= pd.Timestamp(end))]
    train_end, valid_end = len(days) * 70 // 100, len(days) * 85 // 100
    return split_validation(calendar, days[:train_end], days[train_end:valid_end], days[valid_end:])


def rolling_splits(calendar: pd.DatetimeIndex, start: date, end: date) -> list[StudySplit]:
    result = []
    origin = pd.Timestamp(start)
    step = 0
    while True:
        anchor = origin + pd.DateOffset(months=step)
        train_end = origin + pd.DateOffset(months=step + 12)
        valid_end = origin + pd.DateOffset(months=step + 15)
        test_end = origin + pd.DateOffset(months=step + 18)
        if valid_end > pd.Timestamp(end):
            break
        train = calendar[(calendar >= anchor) & (calendar < train_end)]
        valid = calendar[(calendar >= train_end) & (calendar < valid_end)]
        test = calendar[(calendar >= valid_end) & (calendar < test_end) & (calendar <= pd.Timestamp(end))]
        if len(test) < 10:
            break
        result.append(split_validation(calendar, train, valid, test))
        step += 3
    return result


def flattened_path(features: pd.DataFrame, calendar: pd.DatetimeIndex, length: int = 20, *, target_index: pd.MultiIndex | None = None) -> pd.DataFrame:
    ordered = features.loc[:, SEQUENCE_CHANNELS].sort_index(level=["instrument", "datetime"])
    checker = GRUReturnRegressor(sequence_length=length)
    checker.calendar_ = calendar
    complete = checker._window_mask(ordered.index)
    index = ordered.index if target_index is None else target_index
    ends = ordered.index.get_indexer(index)
    if (ends < 0).any():
        raise ValueError("路径对照目标索引缺少信号日特征")
    values = ordered.to_numpy(dtype="float32")
    width = len(SEQUENCE_CHANNELS)
    matrix = np.empty((len(index), length * width), dtype="float32")
    for lag in range(length):
        matrix[:, lag * width:(lag + 1) * width] = values[np.maximum(ends - lag, 0)]
    matrix[~complete[ends], :] = np.nan
    columns = [f"{name}_L{lag}" for lag in range(length) for name in SEQUENCE_CHANNELS]
    return pd.DataFrame(matrix, index=index, columns=columns, copy=False)


@dataclass
class CandidatePredictor:
    candidate_id: str
    estimator: Any
    columns: tuple[str, ...]
    calibrator: Any = None

    def predict(self, features: pd.DataFrame, *, history: pd.DataFrame | None = None) -> np.ndarray:
        inputs = features.loc[:, self.columns]
        if self.candidate_id == "return_gru":
            return self.estimator.predict(inputs, history=None if history is None else history.loc[:, self.columns])
        if self.candidate_id == "direction_lightgbm":
            probability = self.estimator.predict_proba(inputs)[:, 1]
            logits = np.log(np.clip(probability, 1e-6, 1 - 1e-6) / np.clip(1 - probability, 1e-6, 1 - 1e-6))
            return self.calibrator.predict_proba(logits.reshape(-1, 1))[:, 1]
        if self.candidate_id == "raw_return_ridge":
            inputs = inputs.fillna(0.0)
        result = np.asarray(self.estimator.predict(inputs), dtype=float)
        if self.candidate_id == "path_lightgbm":
            result[features.loc[:, self.columns].isna().all(axis=1).to_numpy()] = np.nan
        return result


def training_target(observations: pd.DataFrame, candidate: str) -> pd.Series:
    target = observations["label"].copy()
    if candidate.startswith("relative_"):
        groups = target.groupby(level="datetime")
        return (target - groups.transform("mean")) / groups.transform("std").replace(0, np.nan)
    if not candidate.startswith("raw_return_"):
        target = target.where(observations["entry_feasible"].eq(True))
    if candidate == "direction_lightgbm":
        target = target.gt(0).astype(float).where(target.notna())
    return target


def fit_candidate(candidate: str, features: pd.DataFrame, observations: pd.DataFrame, calendar: pd.DatetimeIndex, split: StudySplit, *, shared_gru: GRUReturnRegressor | None = None) -> tuple[CandidatePredictor, dict[str, Any]]:
    target = training_target(observations, candidate)
    train_y = date_slice(target, split.train_start, split.train_end).dropna()
    valid_y = date_slice(target, split.early_start, split.early_end).dropna()
    train_y = train_y.reindex(train_y.index.intersection(features.index))
    valid_y = valid_y.reindex(valid_y.index.intersection(features.index))
    if train_y.empty or valid_y.empty:
        raise ValueError(f"{candidate} 没有可用训练/早停标签")
    base = resolve_model_spec("L1_daily_XGBoost" if "xgboost" in candidate else "L1_daily_LightGBM")
    target_condition = (
        "all_observed_full_label_no_feasible_filter" if candidate.startswith("raw_return_")
        else "all_observed" if candidate.startswith("relative_")
        else "historical_entry_feasible_at_10000_cash"
    )
    metadata: dict[str, Any] = {"candidateId": candidate, "split": asdict(split), "targetCondition": target_condition, "label": "raw_sell_window_vwap(D+2)/raw_buy_window_vwap(D+1)-1", "testUniverseFilteredByFutureFacts": False}
    if candidate == "return_gru":
        train_x = date_slice(features.loc[:, SEQUENCE_CHANNELS], features.index.get_level_values("datetime").min(), split.train_end)
        valid_x = date_slice(features.loc[:, SEQUENCE_CHANNELS], calendar[calendar.get_loc(pd.Timestamp(split.train_end)) + 1], split.early_end)
        estimator = GRUReturnRegressor().fit(train_x, train_y, valid_x, valid_y, calendar=calendar)
        columns = SEQUENCE_CHANNELS
        metadata.update({"trainingRows": estimator.training_rows_, "validationRows": estimator.validation_rows_, "bestEpoch": estimator.best_epoch_, "trainingHistory": estimator.training_history_, "algorithm": "GRU", "sequenceLength": 20, "hiddenSize": 32, "maximumTrainingSamples": 250000})
    else:
        if candidate == "path_lightgbm":
            if shared_gru is None:
                raise ValueError("路径树对照必须复用本窗口GRU监督样本")
            train_y = target.reindex(shared_gru.training_index_).dropna()
            valid_y = valid_y.loc[~features.reindex(valid_y.index).isna().all(axis=1)]
        columns = tuple(features.columns[:165]) if candidate.startswith("relative_") else tuple(features.columns)
        train_x, valid_x = features.loc[train_y.index, columns], features.loc[valid_y.index, columns]
        if candidate == "direction_lightgbm":
            from sklearn.linear_model import LogisticRegression
            estimator, mode = _fit_binary_classifier(base, train_x, train_y, valid_x, valid_y, "direction")
            if mode != "learned":
                raise ValueError("方向分类训练集必须同时有上涨、非上涨标签")
            calibration_y = date_slice(target, split.calibration_start, split.calibration_end).dropna()
            calibration_y = calibration_y.reindex(calibration_y.index.intersection(features.index))
            probability = estimator.predict_proba(features.loc[calibration_y.index, columns])[:, 1]
            logits = np.log(np.clip(probability, 1e-6, 1 - 1e-6) / np.clip(1 - probability, 1e-6, 1 - 1e-6))
            calibrator = LogisticRegression(random_state=20261212, C=1e6).fit(logits.reshape(-1, 1), calibration_y.astype(int))
            metadata.update({"calibration": "sigmoid_chronological_disjoint_block", "calibrationRows": len(calibration_y), "algorithm": "LogisticRegression"})
        elif candidate == "raw_return_lightgbm":
            import lightgbm as lgb
            estimator = lgb.LGBMRegressor(
                objective="huber", alpha=0.01,
                learning_rate=0.05, num_leaves=31, max_depth=6, n_estimators=300,
                n_jobs=2, random_state=20261213, verbosity=-1,
            ).fit(train_x, train_y, eval_set=[(valid_x, valid_y)], callbacks=[lgb.early_stopping(20, verbose=False)])
            metadata.update({"algorithm": "LightGBM+Huber", "loss": "huber", "huberAlpha": 0.01, "algorithmParameters": {"objective": "huber", "alpha": 0.01, "learning_rate": 0.05, "num_leaves": 31, "max_depth": 6, "n_estimators": 300, "early_stopping_rounds": 20}})
        elif candidate == "raw_return_ridge":
            from sklearn.linear_model import Ridge
            ridged_mask = train_x.notna().all(axis=1)
            estimator = Ridge(alpha=1.0).fit(train_x.loc[ridged_mask], train_y.loc[ridged_mask])
            metadata.update({"algorithm": "Ridge", "algorithmParameters": {"alpha": 1.0, "dropnaRows": int((~ridged_mask).sum())}})
        else:
            estimator = _fit_model(base, train_x, train_y, valid_x, valid_y, 1)
            metadata.update({"algorithm": base.algorithm, "algorithmParameters": base.algorithm_parameters})
        metadata.update({"trainingRows": len(train_y), "validationRows": len(valid_y)})
    metadata["featureNames"] = list(columns)
    metadata["featureCount"] = len(columns)
    return CandidatePredictor(candidate, estimator, tuple(columns), locals().get("calibrator")), metadata


def scored_frame(predictor: CandidatePredictor, features: pd.DataFrame, observations: pd.DataFrame, *, history: pd.DataFrame | None = None) -> pd.DataFrame:
    values = predictor.predict(features, history=history)
    available = np.isfinite(values)
    if not available.any():
        raise ValueError(f"{predictor.candidate_id} 整段没有有效预测")
    frame = observations.reindex(features.index).copy()
    frame["prediction"] = values
    frame["prediction_available"] = available
    if predictor.candidate_id == "direction_lightgbm":
        frame["p_up"] = values
        frame["direction_score"] = 2 * values - 1
    elif predictor.candidate_id.startswith("relative_"):
        frame["relative_score"] = values
    else:
        frame["expected_raw_return"] = values
        frame["bounded_display_score"] = np.tanh(values / 0.02)
    scores = 2 * values - 1 if predictor.candidate_id == "direction_lightgbm" else values.copy()
    # 无完整序列的股票保留在排名尾部，缺失预测不伪装成收益估计.
    scores[~available] = np.min(scores[available]) - 1e-6
    frame["score"] = scores
    return rank_prediction_history(frame.reset_index())


def prediction_metrics(frame: pd.DataFrame) -> dict[str, Any]:
    from sklearn.metrics import accuracy_score, brier_score_loss, log_loss, roc_auc_score
    valid = frame.loc[frame["label"].notna() & frame["prediction_available"]].copy()
    correlations = valid.groupby("datetime").apply(lambda day: day["prediction"].corr(day["label"], method="spearman") if day["prediction"].nunique() > 1 and day["label"].nunique() > 1 else np.nan, include_groups=False)
    result: dict[str, Any] = {"predictionRows": len(frame), "labeledRows": len(valid), "missingPredictionsRankedLast": int((~frame["prediction_available"]).sum()), "rankIc": float(correlations.mean()) if correlations.notna().any() else None}
    if valid.empty:
        return result
    result["rawReturnMae"] = float((valid["prediction"] - valid["label"]).abs().mean())
    if str(frame.attrs.get("candidateId", "")).startswith("relative_"):
        result.pop("rawReturnMae")
        result["predictionSemantics"] = "cross_sectional_zscore_not_absolute_return"
    by_day = frame.groupby("datetime", sort=True)
    top = by_day.head(1)
    buyable = frame.loc[frame["entry_feasible"].eq(True)].groupby("datetime", sort=True).head(1)
    result.update({"top1ObservedMeanReturn": _finite_mean(top["label"]), "firstEntryFeasibleObservedMeanReturn": _finite_mean(buyable["label"]), "top1EntryInfeasibleRatio": float((~top["entry_feasible"].eq(True)).mean()), "firstEntryFeasibleLabelCoverage": float(buyable["label"].notna().mean()) if len(buyable) else None})
    if frame.attrs.get("direction"):
        binary, probability = valid["label"].gt(0).astype(int), valid["prediction"]
        result.pop("rawReturnMae")
        result["probabilityTargetCondition"] = "historical_entry_feasible_at_10000_cash_and_observed_reference_return"
        result["probabilityDiagnosticsUniverse"] = "all_observed_labels_domain_shift_diagnostic"
        entry = valid.loc[valid["entry_feasible"].eq(True)]
        if len(entry):
            entry_y, entry_p = entry["label"].gt(0).astype(int), entry["prediction"]
            result["entryFeasibleDirectionMetrics"] = {"rows": len(entry), "accuracy": float(accuracy_score(entry_y, entry_p.ge(0.5))), "brier": float(brier_score_loss(entry_y, entry_p)), "logLoss": float(log_loss(entry_y, entry_p, labels=[0, 1]))}
        result.update({"accuracy": float(accuracy_score(binary, probability.ge(0.5))), "brier": float(brier_score_loss(binary, probability)), "logLoss": float(log_loss(binary, probability, labels=[0, 1])), "auc": float(roc_auc_score(binary, probability)) if binary.nunique() > 1 else None})
        bins = pd.cut(probability, np.linspace(0, 1, 11), include_lowest=True)
        result["calibrationBins"] = [{"bin": str(key), "rows": len(group), "meanProbability": float(group["prediction"].mean()), "upFraction": float(group["label"].gt(0).mean())} for key, group in valid.groupby(bins, observed=True)]
    return result


def _finite_mean(series: pd.Series) -> float | None:
    value = series.mean()
    return float(value) if pd.notna(value) and np.isfinite(value) else None


def settlement_audit(trades: pd.DataFrame, factors: dict[str, pd.Series]) -> dict[str, Any]:
    affected = []
    for trade in trades.itertuples(index=False):
        factor = factors.get(str(trade.instrument))
        period = factor.loc[pd.Timestamp(trade.buyDate):pd.Timestamp(trade.sellDate)] if factor is not None else pd.Series(dtype=float)
        known = len(period) >= int(trade.holdingDays) + 1 and period.notna().all()
        same = known and bool(np.isclose(period.to_numpy(dtype=float), period.iloc[0], rtol=1e-10, atol=1e-12).all())
        if not same:
            affected.append({"instrument": trade.instrument, "buyDate": str(trade.buyDate), "sellDate": str(trade.sellDate), "rawPriceGrossPnl": float(trade.grossPnl)})
    recomputed = (trades["sellPrice"] - trades["buyPrice"]) * trades["quantity"] if len(trades) else pd.Series(dtype=float)
    reconciled = bool(np.allclose(recomputed, trades["grossPnl"], atol=0.011, rtol=0)) if len(trades) else True
    return {"corporateActionOrUnknownFactorTrades": affected, "unresolvedTradeCount": len(affected), "rawPriceProfitReconciled": reconciled, "reliableSettlement": not affected and reconciled}


def backtest_predictions(predictions: pd.DataFrame, output: Path, prepared: Path, market: Path, factors: dict[str, pd.Series], *, market_cache: BacktestMarketCache, cutoff: str | None = None) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    prediction_path = output / "predictions.parquet"
    predictions.to_parquet(prediction_path, index=False)
    tester = PortfolioBacktester(ParquetMarketStore(market), prepared / "calendars/day.txt", prediction_path, BacktestConfig(allowed_prefixes=("SH60", "SZ00"), settlement_end_date=cutoff), resolve_model_spec("L1_daily_LightGBM"), ranking_column="model_rank", market_cache=market_cache)
    summary = tester.run(output)
    trades = pd.read_parquet(output / "trades.parquet")
    audit = settlement_audit(trades, factors)
    evaluation = evaluate_research_performance(summary, trades.to_dict("records"), evidence={"oosDatesUnique": not predictions.duplicated(["datetime", "instrument"]).any(), "holdout": {"untouched": False, "candidateFrozenBeforeStart": False, "evaluationCount": 0}})
    evaluation.update({"settlementAudit": audit, "numericPassed": all(evaluation["checks"].values()), "formalDeliveryPassed": evaluation["passed"] and audit["reliableSettlement"]})
    if not audit["reliableSettlement"]:
        evaluation.update({"decision": "INSUFFICIENT_SETTLEMENT_EVIDENCE", "passed": False})
    write_json(output / "evaluation.json", evaluation)
    diagnostics = {
        "meanBoughtModelRank": float(trades["modelRank"].mean()) if len(trades) else None,
        "medianBoughtModelRank": float(trades["modelRank"].median()) if len(trades) else None,
        "top1ClosedTradeFraction": float(trades["modelRank"].eq(1).mean()) if len(trades) else None,
        "buyRejectReasons": summary["rejectCounts"],
        "openPositions": len(summary["openPositions"]),
    }
    write_json(output / "execution-diagnostics.json", diagnostics)
    return {"summary": summary, "evaluation": evaluation, "executionDiagnostics": diagnostics}


def choose_baseline(results: dict[str, dict[str, Any]]) -> str:
    def key(candidate: str):
        result = results[candidate]
        summary = result["summary"]
        reliable = result["evaluation"]["settlementAudit"]["reliableSettlement"]
        profit = float(summary["grossProfitBeforeFees"])
        drawdown = abs(float(summary["maxDrawdown"]))
        eligible = reliable and not summary.get("openPositions") and profit > 0 and drawdown <= 0.15
        return (eligible, reliable, profit / 10000.0 - drawdown, candidate)
    return max((candidate for candidate in BASELINES if candidate in results), key=key)


def run_window(features: pd.DataFrame, observations: pd.DataFrame, calendar: pd.DatetimeIndex, factors: dict[str, pd.Series], split: StudySplit, output: Path, prepared: Path, market: Path, *, market_cache: BacktestMarketCache) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "split.json", asdict(split))
    validation_results, frozen, predictions = {}, {}, {}
    gru = None
    for candidate in ("relative_lightgbm", "relative_xgboost", "direction_lightgbm", "return_lightgbm", "return_xgboost", "return_gru", "path_lightgbm", "raw_return_lightgbm", "raw_return_ridge"):
        print(f"TRAIN {output.name} {candidate}", flush=True)
        candidate_dir = output / candidate
        candidate_dir.mkdir()
        if candidate == "path_lightgbm":
            path_index = gru.training_index_.union(date_slice(features, split.early_start, split.early_end).index).union(date_slice(features, split.selection_start, split.test_end).index)
            path_features = flattened_path(features, calendar, target_index=path_index)
            inputs = path_features
        else:
            inputs = features
        predictor, metadata = fit_candidate(candidate, inputs, observations, calendar, split, shared_gru=gru)
        if candidate == "return_gru":
            gru = predictor.estimator
        with (candidate_dir / "model.pkl").open("wb") as stream:
            pickle.dump(predictor, stream, protocol=pickle.HIGHEST_PROTOCOL)
        model_hash = hashlib.sha256((candidate_dir / "model.pkl").read_bytes()).hexdigest()
        metadata.update({"sha256": model_hash, "createdAt": datetime.now(timezone.utc).isoformat(), "researchOnly": True, "activated": False})
        write_json(candidate_dir / "model-card.json", metadata)
        selection_x = date_slice(inputs, split.selection_start, split.selection_end)
        history = date_slice(inputs, inputs.index.get_level_values("datetime").min(), split.selection_start) if candidate == "return_gru" else None
        scored = scored_frame(predictor, selection_x, observations, history=history)
        scored["source_model_hash"], scored["source_window_id"] = model_hash, output.name
        scored.attrs["candidateId"] = candidate
        scored.attrs["direction"] = candidate == "direction_lightgbm"
        write_json(candidate_dir / "validation-metrics.json", prediction_metrics(scored))
        validation_cutoff = calendar[calendar.get_loc(pd.Timestamp(split.selection_end)) + 2].strftime("%Y-%m-%d")
        validation_results[candidate] = backtest_predictions(scored, candidate_dir / "validation", prepared, market, factors, market_cache=market_cache, cutoff=validation_cutoff)
        test_x = date_slice(inputs, split.test_start, split.test_end)
        history = date_slice(inputs, inputs.index.get_level_values("datetime").min(), split.test_start) if candidate == "return_gru" else None
        test = scored_frame(predictor, test_x, observations, history=history)
        test["source_model_hash"], test["source_window_id"] = model_hash, output.name
        predictions[candidate] = test
        frozen[candidate] = metadata
        if candidate == "path_lightgbm":
            del path_features, inputs
        del predictor
        gc.collect()
    selected = choose_baseline(validation_results)
    freeze = {"baseline": selected, "shadow": "return_gru", "selectionUsesTestProfit": False, "selectionRule": "reliable+positive+DD<=15%,then reliable,then validationReturn-minus-absDrawdown; no passing candidate is still only a research reference", "models": {key: value["sha256"] for key, value in frozen.items()}, "frozenAt": datetime.now(timezone.utc).isoformat()}
    write_json(output / "selection-frozen.json", freeze)
    results = {}
    for candidate, frame in predictions.items():
        frame.attrs["candidateId"] = candidate
        frame.attrs["direction"] = candidate == "direction_lightgbm"
        write_json(output / candidate / "test-metrics.json", prediction_metrics(frame))
        results[candidate] = backtest_predictions(frame, output / candidate / "test", prepared, market, factors, market_cache=market_cache)
    write_json(output / "comparison.json", {"selection": freeze, "results": results})
    return {"selection": freeze, "results": results}


def run_candidate_study(prepared_dir: Path, market_dir: Path, output_dir: Path, start: date, end: date, *, rolling: bool = True) -> dict[str, Any]:
    from stock_trading.research.candidate_data import load_candidate_data
    if output_dir.exists():
        raise ValueError("研究输出目录已存在；请指定新目录，禁止覆盖冻结制品")
    if start >= end:
        raise ValueError("研究开始日期必须早于结束日期")
    output_dir.mkdir(parents=True)
    manifest = {"createdAt": datetime.now(timezone.utc).isoformat(), "start": start.isoformat(), "end": end.isoformat(), "candidates": CANDIDATES, "capital": 10000, "positionSlots": 1, "fees": 0, "assumedSlippageBps": 0, "sameDayRebuyAllowed": False, "holdingPolicy": "FIXED_NEXT_TRADING_DAY", "baselineSelection": "validation_only", "shadow": "return_gru", "rolling": {"enabled": rolling, "trainMonths": 12, "validMonths": 3, "testMonths": 3, "stepMonths": 3, "purgeDays": 2}, "genuinelyUntouchedHoldoutMonths": 0, "liveOrders": False, "activation": False}
    source_dir = Path(__file__).parent
    manifest["sourceSha256"] = {name: hashlib.sha256((source_dir / name).read_bytes()).hexdigest() for name in ("candidates.py", "candidate_data.py", "sequence.py", "backtest.py", "model.py", "config.py", "dataset.py", "ranking.py")}
    manifest["libraryVersions"] = {name: version("xgboost-cpu" if name == "xgboost" else name) for name in ("pandas", "numpy", "pyqlib", "lightgbm", "xgboost", "torch", "scikit-learn")}
    write_json(output_dir / "study-frozen.json", manifest)
    data = load_candidate_data(prepared_dir, market_dir, start, end, output_dir)
    if data.observations["label"].notna().sum() == 0:
        raise ValueError("指定区间没有有效窗口标签")
    end_position = data.calendar.get_indexer([pd.Timestamp(end)])[0]
    if end_position < 0 or end_position + 2 >= len(data.calendar) or pd.Timestamp(start) not in data.calendar:
        raise ValueError("研究日期必须是交易日，且日历必须覆盖最后信号后的两个交易日")
    split = initial_split(data.calendar, start, end)
    market_cache = BacktestMarketCache()
    initial = run_window(data.features, data.observations, data.calendar, data.factors, split, output_dir / "initial", prepared_dir, market_dir, market_cache=market_cache)
    rolling_results = []
    folds = rolling_splits(data.calendar, start, end) if rolling else []
    for number, fold in enumerate(folds, 1):
        result = run_window(date_slice(data.features, pd.Timestamp(fold.train_start) - pd.Timedelta(days=65), fold.test_end), data.observations, data.calendar, data.factors, fold, output_dir / f"fold-{number:02d}", prepared_dir, market_dir, market_cache=market_cache)
        rolling_results.append(result)
    combined = {}
    if rolling_results:
        for candidate in (*CANDIDATES, "nested_baseline"):
            pieces = []
            for number, result in enumerate(rolling_results, 1):
                member = result["selection"]["baseline"] if candidate == "nested_baseline" else candidate
                pieces.append(pd.read_parquet(output_dir / f"fold-{number:02d}" / member / "test/predictions.parquet"))
            predictions = pd.concat(pieces, ignore_index=True)
            if predictions.duplicated(["datetime", "instrument"]).any():
                raise ValueError("滚动测试预测日期重复")
            expected = data.calendar[(data.calendar >= folds[0].test_start) & (data.calendar <= folds[-1].test_end)]
            observed = pd.DatetimeIndex(predictions["datetime"].unique()).sort_values()
            if not observed.equals(expected):
                raise ValueError("滚动测试预测未连续覆盖全部交易日")
            combined[candidate] = backtest_predictions(predictions, output_dir / "rolling" / candidate, prepared_dir, market_dir, data.factors, market_cache=market_cache)
    report = {"manifest": manifest, "quality": data.quality, "initial": initial, "rolling": combined, "decision": "INSUFFICIENT_EVIDENCE", "formalDeliveryPassed": False, "note": "历史区间已接触；不存在全新六个月留出，不能交付声称已达正式准入的模型。研究毛收益不是实际成交收益。"}
    write_json(output_dir / "report.json", report)
    return report

# AI_GENERATE_END---
