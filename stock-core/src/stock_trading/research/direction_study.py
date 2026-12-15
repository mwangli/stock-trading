# AI_GENERATE_START-1

from __future__ import annotations

import json
import pickle
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from stock_trading.market.domain import MissingTradeCalendarError, normalize_instrument, to_market_code, trade_dates
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.research.candidate_data import _retain_signal_features
from stock_trading.research.config import resolve_model_spec
from stock_trading.research.dataset import BASIC_FEATURE_FIELDS
from stock_trading.research.model import _fit_binary_classifier


MODEL_ID = "L1_daily_direction_LightGBM"


def _load_features(prepared_dir: Path, start: date, end: date) -> tuple[pd.DataFrame, pd.DatetimeIndex]:
    prepared_calendar = pd.DatetimeIndex(pd.to_datetime(
        (prepared_dir / "calendars/day.txt").read_text(encoding="utf-8").splitlines()
    ))
    if prepared_calendar.empty:
        raise ValueError("prepared 交易日历为空")
    calendar = pd.DatetimeIndex(pd.to_datetime([
        day
        for year in range(prepared_calendar.min().year, prepared_calendar.max().year + 1)
        for day in trade_dates(year)
        if prepared_calendar.min().date() <= day <= prepared_calendar.max().date()
    ]))
    if not prepared_calendar.equals(calendar):
        raise ValueError("prepared 日历必须与该区间官方交易日逐日一致")
    if start > end or start < calendar.min().date() or end > calendar.max().date():
        raise ValueError("预测区间必须位于 prepared 交易日历内")
    following = [day for day in trade_dates(calendar.max().year) if day > calendar.max().date()]
    if not following:
        try:
            following = list(trade_dates(calendar.max().year + 1))
        except MissingTradeCalendarError:
            following = []
    if following:
        calendar = calendar.append(pd.DatetimeIndex([pd.Timestamp(following[0])]))
    spans: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = {}
    for line in (prepared_dir / "instruments/all.txt").read_text(encoding="utf-8").splitlines():
        if line.strip():
            instrument, first, last = line.split()
            spans.setdefault(normalize_instrument(instrument), []).append(
                (pd.Timestamp(first), pd.Timestamp(last))
            )
    if not spans:
        raise ValueError("prepared 股票范围为空")
    import qlib
    from qlib.constant import REG_CN
    from qlib.contrib.data.loader import Alpha158DL
    from qlib.data import D

    fields, names = Alpha158DL.get_feature_config()
    fields.extend(f"${field}" for field in BASIC_FEATURE_FIELDS)
    names.extend(field.upper() for field in BASIC_FEATURE_FIELDS)
    qlib.init(provider_uri=str(prepared_dir), region=REG_CN, kernels=2,
              expression_cache=None, dataset_cache=None)
    frame = D.features(spans, fields + ["$close"], start_time=pd.Timestamp(start),
                       end_time=pd.Timestamp(end), freq="day", disk_cache=0)
    frame.columns = names + ["__signal_close"]
    features = _retain_signal_features(frame, names)
    if features.empty:
        raise ValueError("指定区间没有信号日有效收盘价的特征")
    return features, calendar


def _labels(features: pd.DataFrame, calendar: pd.DatetimeIndex, market_dir: Path) -> pd.DataFrame:
    store = ParquetMarketStore(market_dir)
    target_days = pd.Series(calendar, index=calendar).shift(-1)
    groups = []
    for instrument, group in features.groupby(level="instrument", sort=False):
        code = to_market_code(instrument)
        dates = pd.DatetimeIndex(group.index.get_level_values("datetime"))
        daily_path = market_dir / f"raw/daily/code={code}/bars.parquet"
        factor_path = market_dir / f"derived/factor/code={code}/factors.parquet"
        daily = store.read_daily_history(code).set_index("trade_date").reindex(calendar) if daily_path.is_file() else pd.DataFrame(index=calendar)
        factor_records = store.read_factors(code) if factor_path.is_file() else pd.DataFrame()
        if factor_records.empty:
            factors = pd.Series(np.nan, index=calendar, dtype="float64")
        else:
            factors = pd.to_numeric(
                factor_records.set_index("operate_date")["cumulative_factor"], errors="coerce"
            ).reindex(calendar)
            factors = factors.where(np.isfinite(factors) & factors.gt(0))
        close = pd.to_numeric(daily.get("close", pd.Series(np.nan, index=calendar)), errors="coerce")
        tomorrow = close.shift(-1)
        trading = daily.get("tradestatus", pd.Series(None, index=calendar)).astype(str).eq("1").shift(-1, fill_value=False)
        next_factor = factors.shift(-1)
        valid_close = np.isfinite(close) & close.gt(0) & np.isfinite(tomorrow) & tomorrow.gt(0)
        valid_factor = factors.notna() & next_factor.notna()
        reasons = np.select(
            [target_days.isna(), ~valid_close | ~trading, ~valid_factor, factors.ne(next_factor), tomorrow.eq(close)],
            ["TARGET_NOT_AVAILABLE", "MISSING_OR_SUSPENDED", "FACTOR_UNKNOWN", "CORPORATE_ACTION", "FLAT"],
            default="VALID",
        )
        status = pd.Series(reasons, index=calendar)
        change = tomorrow / close - 1.0
        target = change.gt(0).astype(float).where(status.eq("VALID"))
        block = pd.DataFrame({"target_date": target_days, "label": target, "label_status": status}).reindex(dates)
        block.index = group.index
        groups.append(block)
    return pd.concat(groups).sort_index()


def _split(calendar: pd.DatetimeIndex, start: date, end: date) -> dict[str, pd.DatetimeIndex]:
    days = calendar[(calendar >= pd.Timestamp(start)) & (calendar <= pd.Timestamp(end))]
    a, b, c = len(days) * 70 // 100, len(days) * 77 // 100, len(days) * 85 // 100
    groups = {"train": days[:a - 1], "early": days[a:b - 1],
              "calibration": days[b:c - 1], "test": days[c:]}
    if len(groups["train"]) < 60 or min(len(groups[key]) for key in ("early", "calibration", "test")) < 5:
        raise ValueError("方向研究需要至少60个训练日和各5个早停、校准、测试日")
    return groups


def _select(frame: pd.DataFrame, dates: pd.DatetimeIndex) -> pd.DataFrame:
    return frame.loc[frame.index.get_level_values("datetime").isin(dates)]


def _probability(model: dict[str, Any], features: pd.DataFrame) -> pd.Series:
    values = features.loc[:, model["feature_names"]]
    available = values.notna().any(axis=1)
    result = pd.Series(np.nan, index=features.index, dtype=float)
    if available.any():
        classifier = model["classifier"]
        class_index = list(classifier.classes_).index(1)
        raw = classifier.predict_proba(values.loc[available])[:, class_index]
        logits = np.log(np.clip(raw, 1e-6, 1 - 1e-6) / np.clip(1 - raw, 1e-6, 1 - 1e-6))
        result.loc[available] = model["calibrator"].predict_proba(logits.reshape(-1, 1))[:, 1]
    return result


def _predictions(model: dict[str, Any], features: pd.DataFrame) -> pd.DataFrame:
    probability = _probability(model, features)
    rank = probability.groupby(level="datetime").rank(method="first", ascending=False).astype("Int64")
    return pd.DataFrame({"p_up": probability, "score": 2 * probability - 1,
                         "model_rank": rank, "prediction_available": probability.notna()}, index=features.index)


def _metrics(frame: pd.DataFrame, baseline: float) -> dict[str, Any]:
    from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score

    valid = frame.loc[frame["label"].notna() & frame["prediction_available"]].copy()
    result: dict[str, Any] = {
        "predictionRows": len(frame), "predictionAvailableRows": int(frame["prediction_available"].sum()),
        "predictionCoverage": float(frame["prediction_available"].mean()) if len(frame) else None,
        "labelStatusCounts": {str(k): int(v) for k, v in frame["label_status"].value_counts().items()},
        "evaluatedRows": len(valid), "baselineUpProbability": baseline,
    }
    if valid.empty:
        return result
    y, p = valid["label"].astype(int), valid["p_up"]
    decided = p.ne(0.5)
    predicted = p.gt(0.5)
    correct = predicted.eq(y.astype(bool))
    result.update({
        "accuracy": float(correct[decided].mean()) if decided.any() else None,
        "undecidedRows": int((~decided).sum()),
        "predictedUpAccuracy": float(correct[p.gt(0.5)].mean()) if p.gt(0.5).any() else None,
        "predictedDownAccuracy": float(correct[p.lt(0.5)].mean()) if p.lt(0.5).any() else None,
        "upRecall": float((p[y.eq(1)] > 0.5).mean()) if y.eq(1).any() else None,
        "downRecall": float((p[y.eq(0)] < 0.5).mean()) if y.eq(0).any() else None,
        "brier": float(brier_score_loss(y, p)), "logLoss": float(log_loss(y, p, labels=[0, 1])),
        "baselineBrier": float(brier_score_loss(y, np.full(len(y), baseline))),
        "baselineLogLoss": float(log_loss(y, np.full(len(y), baseline), labels=[0, 1])),
    })
    result["balancedAccuracy"] = ((result["upRecall"] + result["downRecall"]) / 2
                                  if result["upRecall"] is not None and result["downRecall"] is not None else None)
    result["confusion"] = {
        "upAsUp": int((y.eq(1) & p.gt(0.5)).sum()), "upAsDown": int((y.eq(1) & p.lt(0.5)).sum()),
        "downAsUp": int((y.eq(0) & p.gt(0.5)).sum()), "downAsDown": int((y.eq(0) & p.lt(0.5)).sum()),
    }
    bins = pd.cut(p, np.linspace(0, 1, 11), include_lowest=True)
    result["calibrationBins"] = [
        {"bin": str(key), "rows": len(group), "meanProbability": float(group["p_up"].mean()),
         "upFraction": float(group["label"].mean())}
        for key, group in valid.groupby(bins, observed=True)
    ]
    daily_auc, daily_accuracy, top_up, top_down = [], [], [], []
    for _, day in valid.groupby(level="datetime"):
        if day["label"].nunique() == 2:
            daily_auc.append(float(roc_auc_score(day["label"], day["p_up"])))
        decided_day = day.loc[day["p_up"].ne(0.5)]
        if not decided_day.empty:
            daily_accuracy.append(float((decided_day["p_up"].gt(0.5) == decided_day["label"].eq(1)).mean()))
    for _, day in frame.groupby(level="datetime"):
        available = day.loc[day["prediction_available"]].sort_values("p_up", ascending=False, kind="stable")
        up = available.loc[available["p_up"].gt(0.5)].head(5)
        down = available.loc[available["p_up"].lt(0.5)].tail(5)
        for subset, target, output in ((up, 1, top_up), (down, 0, top_down)):
            labeled = subset.loc[subset["label"].notna()]
            if not labeled.empty:
                output.append((int(labeled["label"].eq(target).sum()), len(labeled)))
    def top_summary(values: list[tuple[int, int]]) -> dict[str, Any]:
        count = sum(n for _, n in values)
        return {"correct": sum(k for k, _ in values), "evaluatedRows": count,
                "accuracy": sum(k for k, _ in values) / count if count else None,
                "dailyMeanAccuracy": float(np.mean([k / n for k, n in values])) if values else None,
                "days": len(values)}
    result.update({"dailyMeanAccuracy": float(np.mean(daily_accuracy)) if daily_accuracy else None,
                   "dailyAuc": float(np.mean(daily_auc)) if daily_auc else None,
                   "dailyAucValidDays": len(daily_auc),
                   "dailyAucUnavailableDays": frame.index.get_level_values("datetime").nunique() - len(daily_auc),
                   "top5Up": top_summary(top_up), "top5Down": top_summary(top_down)})
    return result


def run_direction_study(prepared_dir: Path, market_dir: Path, output_dir: Path,
                        start: date, end: date) -> dict[str, Any]:
    from sklearn.linear_model import LogisticRegression

    prepared_dir, market_dir, output_dir = map(Path, (prepared_dir, market_dir, output_dir))
    if output_dir.exists():
        raise ValueError(f"研究制品目录已存在: {output_dir}")
    features, calendar = _load_features(prepared_dir, start, end)
    labels = _labels(features, calendar, market_dir)
    splits = _split(calendar, start, end)
    available = features.notna().any(axis=1)
    target = labels["label"].where(available)
    samples = {}
    for key in ("train", "early", "calibration"):
        selected = _select(target.to_frame("label"), splits[key])["label"].dropna()
        if selected.nunique() != 2:
            raise ValueError(f"{key} 段必须同时包含上涨和下跌标签")
        samples[key] = selected
    spec = resolve_model_spec("L1_daily_LightGBM")
    classifier, mode = _fit_binary_classifier(spec, features.loc[samples["train"].index], samples["train"],
                                               features.loc[samples["early"].index], samples["early"], "direction")
    if mode != "learned":
        raise ValueError("方向分类器没有完成训练")
    calibration = classifier.predict_proba(features.loc[samples["calibration"].index])[:, list(classifier.classes_).index(1)]
    logits = np.log(np.clip(calibration, 1e-6, 1 - 1e-6) / np.clip(1 - calibration, 1e-6, 1 - 1e-6))
    calibrator = LogisticRegression(random_state=20261212, C=1e6).fit(logits.reshape(-1, 1), samples["calibration"].astype(int))
    model = {"model_id": MODEL_ID, "classifier": classifier, "calibrator": calibrator,
             "feature_names": list(features.columns),
             "conditional_probability": "next_day_up_given_valid_nonflat_close_and_known_unchanged_factors",
             "splits": {key: {"start": str(days[0].date()), "end": str(days[-1].date())} for key, days in splits.items()}}
    test_features = _select(features, splits["test"])
    predictions = _predictions(model, test_features).join(labels.reindex(test_features.index))
    predictions["model_id"] = MODEL_ID
    metrics = _metrics(predictions, float(samples["train"].mean()))
    metrics.update({"modelId": MODEL_ID, "splits": model["splits"],
                    "universe": "prepared 股票范围内信号日收盘价有效的股票；不代表全市场",
                    "labelContract": "下一交易日收盘相对信号日收盘，上涨/下跌；平盘及无法确认的标签排除",
                    "probabilityCondition": model["conditional_probability"],
                    "researchOnly": True})
    output_dir.mkdir(parents=True)
    with (output_dir / "model.pkl").open("wb") as stream:
        pickle.dump(model, stream, protocol=pickle.HIGHEST_PROTOCOL)
    predictions.reset_index().to_parquet(output_dir / "test_predictions.parquet", index=False)
    (output_dir / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    return metrics


def predict_direction(prepared_dir: Path, model_dir: Path, output_path: Path, signal_date: date) -> pd.DataFrame:
    output_path = Path(output_path)
    if output_path.exists():
        raise ValueError(f"预测制品已存在: {output_path}")
    with (Path(model_dir) / "model.pkl").open("rb") as stream:
        model = pickle.load(stream)
    if model.get("model_id") != MODEL_ID:
        raise ValueError("模型制品不是方向研究模型")
    if signal_date <= date.fromisoformat(model["splits"]["calibration"]["end"]):
        raise ValueError("预测日期必须晚于模型校准期，不能将样本内预测作为未来预测")
    features, calendar = _load_features(Path(prepared_dir), signal_date, signal_date)
    predictions = _predictions(model, features).reset_index()
    predictions = predictions.sort_values(["p_up", "instrument"], ascending=[False, True], na_position="last")
    position = calendar.get_loc(pd.Timestamp(signal_date))
    predictions["target_date"] = calendar[position + 1] if position + 1 < len(calendar) else pd.NaT
    predictions["model_id"] = MODEL_ID
    predictions.to_parquet(output_path, index=False)
    return predictions


# AI_GENERATE_END-1
