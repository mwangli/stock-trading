# AI_GENERATE_START--

from __future__ import annotations

import hashlib
import pickle
from dataclasses import asdict
from datetime import date, datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pandas as pd

from stock_trading.research.backtest import BacktestMarketCache
from stock_trading.research.candidate_data import load_candidate_data
from stock_trading.research.candidates import (
    StudySplit,
    backtest_predictions,
    date_slice,
    initial_split,
    rolling_splits,
    write_json,
)
from stock_trading.research.r2a import (
    R2A_CANDIDATES,
    fit_r2a_components,
    r2a_prediction_metrics,
    score_r2a,
)


R2A_CONTRACT_VERSION = "fill-probability-conditional-raw-return-v1"


def _source_hashes() -> dict[str, str]:
    source_dir = Path(__file__).parent
    names = (
        "r2a.py",
        "r2a_study.py",
        "candidate_data.py",
        "candidates.py",
        "backtest.py",
        "model.py",
        "config.py",
        "ranking.py",
    )
    return {
        name: hashlib.sha256((source_dir / name).read_bytes()).hexdigest()
        for name in names
    }


def _component_card(
    candidate: str,
    component_hash: str,
    component_metadata: dict[str, Any],
) -> dict[str, Any]:
    score_formula = {
        "r2a_zero": "0 with deterministic instrument tiebreak",
        "r2a_mu_xgboost": "raw_mu",
        "r2a_fill_lightgbm": "calibrated_p_fill",
        "r2a_joint": "calibrated_p_fill * raw_mu",
    }[candidate]
    return {
        "candidateId": candidate,
        "contractVersion": R2A_CONTRACT_VERSION,
        "scoreFormula": score_formula,
        "componentModelSha256": component_hash,
        "componentTraining": component_metadata,
        "researchOnly": True,
        "activated": False,
        "testUniverseFilteredByFutureFacts": False,
        "rankingPolicy": "full_cross_sectional_rank_then_shared_sequential_execution_scan",
        "abstentionThreshold": None,
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }


def run_r2a_window(
    features: pd.DataFrame,
    observations: pd.DataFrame,
    calendar: pd.DatetimeIndex,
    factors: dict[str, pd.Series],
    split: StudySplit,
    output: Path,
    prepared: Path,
    market: Path,
    *,
    market_cache: BacktestMarketCache,
) -> dict[str, Any]:
    """在一个严格时序窗口评估预先冻结的 R2-A 四个候选。"""
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "split.json", asdict(split))
    components, component_metadata = fit_r2a_components(features, observations, split)
    component_path = output / "components.pkl"
    with component_path.open("wb") as stream:
        pickle.dump(components, stream, protocol=pickle.HIGHEST_PROTOCOL)
    component_hash = hashlib.sha256(component_path.read_bytes()).hexdigest()
    component_metadata = {
        **component_metadata,
        "sha256": component_hash,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "researchOnly": True,
        "activated": False,
    }
    write_json(output / "components-card.json", component_metadata)

    selection_inputs = date_slice(features, split.selection_start, split.selection_end)
    test_inputs = date_slice(features, split.test_start, split.test_end)
    validation_cutoff = calendar[
        calendar.get_loc(pd.Timestamp(split.selection_end)) + 2
    ].strftime("%Y-%m-%d")
    selection_results: dict[str, Any] = {}
    test_predictions: dict[str, pd.DataFrame] = {}
    for candidate in R2A_CANDIDATES:
        print(f"SCORE {output.name} {candidate}", flush=True)
        candidate_dir = output / candidate
        candidate_dir.mkdir()
        write_json(
            candidate_dir / "model-card.json",
            _component_card(candidate, component_hash, component_metadata),
        )
        selection = score_r2a(candidate, components, selection_inputs, observations)
        selection["source_component_hash"] = component_hash
        selection["source_window_id"] = output.name
        write_json(
            candidate_dir / "validation-metrics.json",
            r2a_prediction_metrics(selection),
        )
        selection_results[candidate] = backtest_predictions(
            selection,
            candidate_dir / "validation",
            prepared,
            market,
            factors,
            market_cache=market_cache,
            cutoff=validation_cutoff,
        )
        test = score_r2a(candidate, components, test_inputs, observations)
        test["source_component_hash"] = component_hash
        test["source_window_id"] = output.name
        write_json(candidate_dir / "test-metrics.json", r2a_prediction_metrics(test))
        test_predictions[candidate] = test

    results: dict[str, Any] = {}
    for candidate, frame in test_predictions.items():
        results[candidate] = backtest_predictions(
            frame,
            output / candidate / "test",
            prepared,
            market,
            factors,
            market_cache=market_cache,
        )
    window_contract = {
        "componentsSharedAcrossCandidates": True,
        "selectionUsesTestProfit": False,
        "candidateSelection": "none; all four pre-frozen candidates are reported",
        "testUniverseFilteredByFutureFacts": False,
        "abstentionThreshold": None,
    }
    write_json(
        output / "comparison.json",
        {
            "component": component_metadata,
            "contract": window_contract,
            "validation": selection_results,
            "results": results,
        },
    )
    return {
        "component": component_metadata,
        "contract": window_contract,
        "validation": selection_results,
        "results": results,
    }


def run_r2a_study(
    prepared_dir: Path,
    market_dir: Path,
    output_dir: Path,
    start: date,
    end: date,
    *,
    rolling: bool = True,
) -> dict[str, Any]:
    """运行独立 R2-A 候选研究，不登记、激活或覆盖任何训练模型。"""
    if output_dir.exists():
        raise ValueError("R2-A 研究输出目录已存在；请指定新目录，禁止覆盖冻结制品")
    if start >= end:
        raise ValueError("R2-A 研究开始日期必须早于结束日期")
    output_dir.mkdir(parents=True)
    manifest = {
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "contractVersion": R2A_CONTRACT_VERSION,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "candidates": list(R2A_CANDIDATES),
        "fillTarget": "entry_feasible under shared D+1 afternoon buy rule",
        "returnTarget": "raw_sell_window_vwap(D+2)/raw_buy_window_vwap(D+1)-1 conditional on historical entry_feasible",
        "jointScore": "calibrated_p_fill * raw_mu",
        "calibration": "strictly later chronological calibration block",
        "capital": 10000,
        "positionSlots": 1,
        "fees": 0,
        "assumedSlippageBps": 0,
        "sameDayRebuyAllowed": False,
        "holdingPolicy": "FIXED_NEXT_TRADING_DAY",
        "rankingPolicy": "FULL_CROSS_SECTIONAL_RANK_THEN_SHARED_SEQUENTIAL_EXECUTION_SCAN",
        "abstentionThreshold": None,
        "rolling": {
            "enabled": rolling,
            "trainMonths": 12,
            "validMonths": 3,
            "testMonths": 3,
            "stepMonths": 3,
            "purgeDays": 2,
        },
        "genuinelyUntouchedHoldoutMonths": 0,
        "liveOrders": False,
        "activation": False,
        "sourceSha256": _source_hashes(),
        "libraryVersions": {
            name: version("xgboost-cpu" if name == "xgboost" else name)
            for name in ("pandas", "numpy", "pyqlib", "lightgbm", "xgboost", "scikit-learn")
        },
    }
    write_json(output_dir / "study-frozen.json", manifest)
    data = load_candidate_data(prepared_dir, market_dir, start, end, output_dir)
    if data.observations["entry_feasible"].notna().sum() == 0:
        raise ValueError("指定区间没有可成交历史标签")
    end_position = data.calendar.get_indexer([pd.Timestamp(end)])[0]
    if (
        end_position < 0
        or end_position + 2 >= len(data.calendar)
        or pd.Timestamp(start) not in data.calendar
    ):
        raise ValueError("研究日期必须是交易日，且日历必须覆盖最后信号后的两个交易日")
    split = initial_split(data.calendar, start, end)
    market_cache = BacktestMarketCache()
    initial = run_r2a_window(
        data.features,
        data.observations,
        data.calendar,
        data.factors,
        split,
        output_dir / "initial",
        prepared_dir,
        market_dir,
        market_cache=market_cache,
    )
    folds = rolling_splits(data.calendar, start, end) if rolling else []
    rolling_results: list[dict[str, Any]] = []
    for number, fold in enumerate(folds, 1):
        result = run_r2a_window(
            date_slice(
                data.features,
                pd.Timestamp(fold.train_start) - pd.Timedelta(days=65),
                fold.test_end,
            ),
            data.observations,
            data.calendar,
            data.factors,
            fold,
            output_dir / f"fold-{number:02d}",
            prepared_dir,
            market_dir,
            market_cache=market_cache,
        )
        rolling_results.append(result)
    combined: dict[str, Any] = {}
    if rolling_results:
        for candidate in R2A_CANDIDATES:
            pieces = [
                pd.read_parquet(
                    output_dir
                    / f"fold-{number:02d}"
                    / candidate
                    / "test"
                    / "predictions.parquet"
                )
                for number in range(1, len(rolling_results) + 1)
            ]
            predictions = pd.concat(pieces, ignore_index=True)
            if predictions.duplicated(["datetime", "instrument"]).any():
                raise ValueError("R2-A 滚动测试预测日期重复")
            expected = data.calendar[
                (data.calendar >= folds[0].test_start)
                & (data.calendar <= folds[-1].test_end)
            ]
            observed = pd.DatetimeIndex(predictions["datetime"].unique()).sort_values()
            if not observed.equals(expected):
                raise ValueError("R2-A 滚动测试预测未连续覆盖全部交易日")
            combined[candidate] = backtest_predictions(
                predictions,
                output_dir / "rolling" / candidate,
                prepared_dir,
                market_dir,
                data.factors,
                market_cache=market_cache,
            )
    report = {
        "manifest": manifest,
        "quality": data.quality,
        "initial": initial,
        "rolling": combined,
        "decision": "INSUFFICIENT_EVIDENCE",
        "formalDeliveryPassed": False,
        "note": "历史区间已接触；不存在全新六个月留出，不能交付声称已达正式准入的模型。研究毛收益不是实际成交收益。",
    }
    write_json(output_dir / "report.json", report)
    return report


# AI_GENERATE_END--
