# AI_GENERATE_START-----10-- -------------

from __future__ import annotations

import json
import hashlib
import logging
import shutil
from dataclasses import asdict, replace
from datetime import date, time, timedelta
from pathlib import Path
from uuid import uuid4

import pandas as pd
import numpy as np

from stock_trading.config import AppConfig, MODEL_TRAIN_SPLIT, TRADING_TIME_CONTRACT
from stock_trading.market.domain import (
    latest_completed_trade_date,
    latest_trade_date,
    live_codes,
    normalize_instrument,
    research_codes,
    shanghai_now,
    shift_trade_date,
    trade_dates,
    utc_now,
)
from stock_trading.market.quality import (
    audit_research_quality,
    factors_valid,
    minute1_codes_on,
    minute5_codes_on,
    require_data_quality,
    research_coverage_ranges,
    valid_basic_codes,
    valid_daily_codes,
    valid_model_codes,
)
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.research.artifacts import (
    load_valid_prediction_artifact,
    model_artifacts_valid,
    model_directory,
    prediction_artifact_path,
    replace_model_directory,
    staging_model_directory,
    validate_model_artifacts,
)
from stock_trading.research.backtest import (
    BACKTEST_ENGINE_CONTRACT_VERSION,
    backtest_artifact_valid,
    read_backtest_summary,
    run_portfolio_backtest,
)
from stock_trading.research.config import (
    MIN_QLIB_TRADING_DAYS,
    ModelSpec,
    strategy_contract_hash,
)
from stock_trading.research.model import (
    ConfiguredResearchModel,
    _prediction_context,
    _prediction_features,
    _prediction_scores,
    automatic_model_segments,
    create_research_model,
    walk_forward_model_segments,
)
from stock_trading.research.optimization import run_optimized_portfolio_backtest
from stock_trading.state.store import StateStore
from stock_trading.state.workflows import _record_task
from stock_trading.trading.post_trade import ModelReviewService, RealizedProfitService
from stock_trading.utils.logging_utils import set_log_context

LOGGER = logging.getLogger(__name__)


def prepare_workflow(
    config: AppConfig,
    spec: ModelSpec,
    start_date: date,
    end_date: date,
    force: bool = False,
) -> dict[str, object]:
    """读取 raw 股票元数据和 derived 行情指标，幂等准备指定范围的 Qlib。"""
    store = ParquetMarketStore(config.market_dir, source="derived")
    metadata_store = ParquetMarketStore(config.market_dir)
    try:
        stocks = metadata_store.read_stock_basics()
    except (OSError, ValueError, KeyError) as error:
        raise ValueError(
            "未找到原始股票基础信息；请先执行 stock data-collect --level 1"
        ) from error
    codes = research_codes(stocks, start_date, end_date)
    if not codes:
        raise ValueError("股票基础信息中没有满足当前日期范围的研究股票")
    LOGGER.info(
        "开始准备研究数据：股票数=%d；日期=%s 至 %s",
        len(codes),
        start_date,
        end_date,
    )
    if spec.training_objective == "direction" and spec.feature_frequency == "daily":
        ranges = research_coverage_ranges(stocks, codes, start_date, end_date)
        starts = {code: bounds[0] for code, bounds in ranges.items()}
        ends = {code: bounds[1] for code, bounds in ranges.items()}
        daily_codes = valid_daily_codes(
            store, codes, start_date, end_date, start_dates=starts, end_dates=ends
        )
        ready_codes = valid_model_codes(
            store, daily_codes, spec.feature_frequency, start_date, end_date, 1
        )
    else:
        ready_codes = ready_research_codes(
            store, spec, stocks, codes, start_date, end_date
        )
    quality = require_data_quality(
        "prepare",
        len(codes),
        len(ready_codes),
        config.data_quality_min_ratio,
        enforce=not (spec.training_objective == "direction" and spec.feature_frequency == "daily"),
    )
    prepared = create_research_model(config, spec).prepare(
        ready_codes, start_date, end_date, force=force
    )
    LOGGER.info(
        "Qlib 准备完成：模式=%s；股票数=%d；日期=%s 至 %s",
        prepared["mode"],
        prepared["codes"],
        prepared["startDate"],
        prepared["endDate"],
    )
    return {
        "modelId": spec.model_id,
        "startDate": start_date.isoformat(),
        "endDate": end_date.isoformat(),
        "researchCodes": len(ready_codes),
        "dataQuality": quality,
        "qlib": prepared,
    }


def _rank_inputs(
    config: AppConfig, spec: ModelSpec, prediction_date: date
) -> tuple[ConfiguredResearchModel, Path, set[str], dict[str, object]]:
    store = ParquetMarketStore(config.market_dir)
    model = create_research_model(config, spec)
    stocks = store.read_stock_basics()
    metadata_codes = live_codes(stocks, prediction_date)
    if spec.feature_frequency == "minute5":
        current_codes = minute5_codes_on(store, metadata_codes, prediction_date)
    elif spec.feature_frequency == "minute1_morning":
        current_codes = minute1_codes_on(
            ParquetMarketStore(config.market_dir, source="derived"),
            metadata_codes,
            prediction_date,
        )
    else:
        metadata_codes = research_codes(stocks, prediction_date, prediction_date)
        current_codes = []
        suspended_codes = []
        missing_daily_codes = []
        for code in metadata_codes:
            try:
                daily = store.read_daily_history(code)
                dates = pd.to_datetime(daily["trade_date"], errors="coerce").dt.date
                rows = daily[dates.eq(prediction_date)]
                if rows.empty:
                    missing_daily_codes.append(code)
                    continue
                row = rows.iloc[-1]
                if str(row["tradestatus"]) == "0":
                    suspended_codes.append(code)
                elif (
                    str(row["tradestatus"]) == "1"
                    and float(row["close"]) > 0
                    and float(row["volume"]) > 0
                ):
                    current_codes.append(code)
                else:
                    missing_daily_codes.append(code)
            except (OSError, ValueError, KeyError, TypeError):
                missing_daily_codes.append(code)
    expected_instruments = {normalize_instrument(code) for code in current_codes}
    available_instruments = model.available_instruments(prediction_date)
    if available_instruments is None:
        raise ValueError(
            f"Qlib 未覆盖目标日期：{prediction_date.isoformat()}；"
            "请先执行 stock model-prepare"
        )
    ready_instruments = expected_instruments & available_instruments
    if not expected_instruments:
        raise ValueError(f"目标日期没有有效行情股票：{prediction_date}")
    expected_count = (
        len(metadata_codes) - len(suspended_codes)
        if spec.feature_frequency == "daily"
        else len(expected_instruments)
    )
    quality = {
        "stage": "rank",
        "expectedCodes": expected_count,
        "usableCodes": len(ready_instruments),
        "missingCodes": expected_count - len(ready_instruments),
        "coverageRate": len(ready_instruments) / expected_count,
        "threshold": config.data_quality_min_ratio,
    }
    if quality["missingCodes"]:
        LOGGER.warning(
            "排名数据覆盖不完整：可用=%d；预期=%d",
            len(ready_instruments), expected_count,
        )
    if spec.feature_frequency == "daily":
        quality["suspendedCodes"] = len(suspended_codes)
        quality["missingDailyCodes"] = missing_daily_codes
        quality["missingQlibInstruments"] = sorted(expected_instruments - ready_instruments)
        if missing_daily_codes:
            LOGGER.warning("排名股票缺少有效当日日线：数量=%d", len(missing_daily_codes))
    if not ready_instruments:
        raise ValueError(f"目标日期没有可排名股票：{prediction_date}")
    model_dir = model_directory(config.model_dir, spec)
    if not model_artifacts_valid(model_dir, spec):
        raise ValueError(
            f"模型制品不存在或不完整：{spec.model_id}；请先执行 stock model-train"
        )
    return model, model_dir, ready_instruments, quality


def verify_rank_workflow(
    config: AppConfig, spec: ModelSpec, prediction_date: date
) -> dict[str, object]:
    now = shanghai_now()
    if prediction_date > now.date() or (
        prediction_date == now.date() and now.time() < time.fromisoformat(spec.strategy.rank_ready_time)
    ):
        raise ValueError(f"{spec.data_level} 排名只能在 {spec.strategy.rank_ready_time} 后生成")
    model, model_dir, ready_instruments, quality = _rank_inputs(config, spec, prediction_date)
    model_path = model_dir / "model.pkl"
    with model_path.open("rb") as stream:
        artifact_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    metrics, calendar = _prediction_context(spec, model.qlib_dir, model_dir, prediction_date)
    features = _prediction_features(spec, model.qlib_dir, prediction_date, metrics["segments"], calendar)
    if features.empty:
        raise ValueError(f"目标日期没有可用模型特征：{prediction_date}")
    scored = _prediction_scores(model_dir, features, ready_instruments)
    if scored.empty:
        raise ValueError(f"目标日期没有可排名股票：{prediction_date}")
    with model_path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != artifact_hash:
            raise ValueError("验证排名期间模型制品发生变化")
    ranking = scored.reset_index().sort_values(
        ["datetime", "score", "instrument"], ascending=[True, False, True]
    ).reset_index(drop=True)
    ranking["model_rank"] = range(1, len(ranking) + 1)
    expected_count = int(quality["expectedCodes"])
    quality["usableCodes"] = len(ranking)
    quality["missingCodes"] = max(0, expected_count - len(ranking))
    quality["coverageRate"] = len(ranking) / expected_count
    ranking["generated_at"] = utc_now().isoformat()
    ranking["model_artifact_hash"] = artifact_hash
    output_dir = config.state_db_path.parents[1] / "research" / "model-rank-verification" / spec.model_id / artifact_hash
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"ranking-{prediction_date.isoformat()}-{uuid4().hex}.parquet"
    ranking.to_parquet(output, index=False)
    return {
        "modelId": spec.model_id,
        "modelArtifactHash": artifact_hash,
        "featureDate": prediction_date.isoformat(),
        "generatedAt": ranking["generated_at"].iloc[0],
        "universeRows": len(features),
        "rankingRows": len(ranking),
        "path": str(output),
        "dataQuality": quality,
        "purpose": "VERIFICATION_ONLY",
    }


def rank_workflow(
    config: AppConfig, spec: ModelSpec, prediction_date: date | None
) -> dict[str, object]:
    """按模型信号截止时间生成完整横截面排名。"""
    now = shanghai_now()
    if prediction_date is None:
        prediction_date = (
            now.date()
            if spec.strategy.execution_date_offset == 0
            and now.date() in trade_dates(now.year)
            else latest_completed_trade_date(now)
        )
    rank_ready_time = time.fromisoformat(spec.strategy.rank_ready_time)
    if prediction_date > now.date() or (
        prediction_date == now.date() and now.time() < rank_ready_time
    ):
        raise ValueError(
            f"{spec.data_level} 排名只能在 {spec.strategy.rank_ready_time} 后生成"
        )
    resolved_date = latest_trade_date(prediction_date)
    if resolved_date != prediction_date:
        LOGGER.warning(
            "预测日期 %s 不是交易日，调整为最近交易日 %s", prediction_date, resolved_date
        )
        prediction_date = resolved_date
    execution_date = (
        prediction_date
        if spec.strategy.execution_date_offset == 0
        else shift_trade_date(
            prediction_date, spec.strategy.execution_date_offset
        )
    )
    LOGGER.info("开始生成完整横截面预测：预测日期=%s", prediction_date)
    state_store = StateStore(config.state_db_path)
    model, model_dir, ready_instruments, quality = _rank_inputs(config, spec, prediction_date)
    prediction_path = prediction_artifact_path(model_dir, prediction_date)
    existing = _existing_prediction_summary(
        model_dir,
        prediction_path,
        prediction_date,
        ready_instruments,
    )
    if existing is None:
        prediction = model.rank(
            prediction_date, eligible_instruments=ready_instruments
        )
        state = state_store.import_prediction_artifact(
            model_dir, Path(str(prediction["path"]))
        )
    else:
        prediction = existing
        if state_store.prediction_registered(
            model_dir / "model.pkl", prediction_date.isoformat(), prediction_path
        ):
            state = {
                "status": "SUCCESS",
                "predictionDate": prediction_date.isoformat(),
                "predictions": prediction["rankingRows"],
                "reused": True,
            }
        else:
            state = state_store.import_prediction_artifact(
                model_dir, prediction_path
            )
        LOGGER.info(
            "现有横截面排名检查通过，跳过重复计算：日期=%s；股票数=%d",
            prediction_date,
            prediction["rankingRows"],
        )
    ranked_count = int(prediction["rankingRows"])
    expected_count = int(quality["expectedCodes"])
    quality["usableCodes"] = ranked_count
    quality["missingCodes"] = max(0, expected_count - ranked_count)
    quality["coverageRate"] = ranked_count / expected_count
    LOGGER.info(
        "横截面预测完成：全市场评分数=%s；排名数=%s；文件=%s",
        prediction["universeRows"],
        prediction["rankingRows"],
        prediction["path"],
    )
    return {
        "modelId": spec.model_id,
        "featureDate": prediction_date.isoformat(),
        "executionDate": execution_date.isoformat(),
        "prediction": prediction,
        "state": state,
        "dataQuality": quality,
    }


def review_workflow(
    config: AppConfig, spec: ModelSpec, business_date: date
) -> dict[str, object]:
    """汇总已实现收益并判断模型是否需要重训。"""
    store = StateStore(config.state_db_path)
    _assert_task_success(store, "ORDER", business_date)
    with _record_task(store, "REVIEW", business_date):
        profit = RealizedProfitService(store).summarize(
            spec.model_id, business_date
        )
        review = ModelReviewService(config, store).review(
            spec.model_id, business_date
        )
    return {
        "modelId": spec.model_id,
        "businessDate": business_date.isoformat(),
        "profit": profit,
        "monthlyProfit": review["monthlyProfit"],
        "decision": review["decision"],
    }


def run_training_pipeline(
    config: AppConfig,
    spec: ModelSpec,
    force: bool = False,
    *,
    split: tuple[int, int, int] | None = None,
    date_range: tuple[date, date] | None = None,
) -> dict[str, object]:
    """只训练模型，成功后原子替换当前制品。"""
    if spec.training_objective == "direction":
        raise ValueError("方向排序模型须使用方向研究流程训练")
    model = create_research_model(config, spec)
    calendar_path = model.qlib_dir / "calendars" / "day.txt"
    if not calendar_path.is_file():
        raise ValueError("模型 Qlib 数据不存在，无法训练")
    segments = automatic_model_segments(
        calendar_path, None, spec.label_horizon, split=split, date_range=date_range
    )
    if date_range is None:
        start_date, end_date = model.date_range() or default_training_range(config)
    else:
        calendar = [
            date.fromisoformat(value)
            for value in calendar_path.read_text(encoding="utf-8").splitlines()
            if value.strip()
        ]
        calendar = [day for day in calendar if date_range[0] <= day <= date_range[1]]
        start_date, end_date = calendar[0], calendar[-1]
    codes = default_training_codes(config, start_date, end_date)
    preparation = assert_training_data_ready(
        config, spec, codes, start_date, end_date
    )
    preparation_summary = _preparation_summary(preparation)
    target = model.artifact_dir
    store = StateStore(config.state_db_path)
    reuse = not force and model_artifacts_valid(target, spec)
    if reuse:
        manifest_path = target / "model_manifest.json"
        existing = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
        requested_segments = {
            f"{part}{edge.title()}": str(getattr(segments, f"{part}_{edge}"))
            for part in ("train", "valid", "test") for edge in ("start", "end")
        }
        reuse = existing.get("trainSegments") == requested_segments
        if split is not None:
            reuse = reuse and existing.get("trainSplit") == list(split)
    if reuse:
        state = (
            None
            if store.model_artifacts_registered(target)
            else store.import_model_artifacts(target)
        )
        return {
            "modelId": spec.model_id,
            "preparation": preparation_summary,
            "training": {
                "skipped": True,
                "artifactPath": str(target),
            },
            "state": state,
        }

    staging = staging_model_directory(target)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        training = model.train(staging, segments)
        validate_model_artifacts(staging, spec)
        _write_model_manifest(staging, spec, training, segments, split=split or MODEL_TRAIN_SPLIT)
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_model_directory(staging, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    state = store.import_model_artifacts(target)
    completed_requests = store.complete_training_requests(
        spec.model_id, int(state["modelVersionId"])
    )
    return {
        "modelId": spec.model_id,
        "preparation": preparation_summary,
        "training": training
        | {"skipped": False, "artifactPath": str(target)},
        "state": state,
        "completedTrainingRequests": completed_requests,
    }


def assert_training_data_ready(
    config: AppConfig,
    spec: ModelSpec,
    codes: list[str],
    start_date: date,
    end_date: date,
) -> dict[str, object]:
    store = ParquetMarketStore(config.market_dir)
    stocks = store.read_stock_basics()
    coverage_ranges = research_coverage_ranges(
        stocks, codes, start_date, end_date
    )
    end_dates = {
        code: coverage_ranges[code][1]
        for code in codes
    }
    start_dates = {
        code: coverage_ranges[code][0]
        for code in codes
    }
    audit = (
        audit_research_quality(store, stocks, codes, start_date, end_date)
        if spec.feature_frequency == "minute5"
        else None
    )
    model_codes = ready_research_codes(
        store, spec, stocks, codes, start_date, end_date
    )
    raw_quality = require_data_quality(
        "train-raw",
        len(codes),
        len(model_codes),
        config.data_quality_min_ratio,
        audit,
    )
    expected = {normalize_instrument(code) for code in model_codes}
    model = create_research_model(config, spec)
    qlib_range = model.date_range()
    available = model.available_instruments(end_date)
    if (
        qlib_range is None
        or qlib_range[0] > start_date + timedelta(days=15)
        or qlib_range[1] < end_date
        or available is None
    ):
        raise ValueError(
            f"模型 {spec.model_id} 的 Qlib 数据未覆盖训练范围；请先执行 stock model-prepare"
        )
    ready = expected & available
    qlib_quality = require_data_quality(
        "train-qlib",
        len(expected),
        len(ready),
        config.data_quality_min_ratio,
    )
    return {
        "modelId": spec.model_id,
        "startDate": start_date.isoformat(),
        "endDate": end_date.isoformat(),
        "codes": sorted(ready),
        "marketCodes": model_codes,
        "dataQuality": {"raw": raw_quality, "qlib": qlib_quality},
    }


def default_training_range(config: AppConfig) -> tuple[date, date]:
    end_date = latest_completed_trade_date(shanghai_now())
    return end_date - timedelta(days=config.market_history_days), end_date


def default_training_codes(
    config: AppConfig, start_date: date, end_date: date
) -> list[str]:
    store = ParquetMarketStore(config.market_dir)
    try:
        stocks = store.read_stock_basics()
    except (OSError, ValueError, KeyError) as error:
        raise ValueError(
            "未找到股票基础信息；请先执行 stock data-collect"
        ) from error
    codes = research_codes(stocks, start_date, end_date)
    if not codes:
        raise ValueError("股票基础信息中没有满足当前日期范围的研究股票")
    return codes


def ready_research_codes(
    store: ParquetMarketStore,
    spec: ModelSpec,
    stocks,
    codes: list[str],
    start_date: date,
    end_date: date,
) -> list[str]:
    """按模型字段要求统一筛选可用于准备和训练的股票。"""
    coverage_ranges = research_coverage_ranges(
        stocks, codes, start_date, end_date
    )
    start_dates = {code: values[0] for code, values in coverage_ranges.items()}
    end_dates = {code: values[1] for code, values in coverage_ranges.items()}
    daily_ready = valid_daily_codes(
        store,
        codes,
        start_date,
        end_date,
        start_dates=start_dates,
        end_dates=end_dates,
    )
    if "basic" in spec.required_fields:
        basic_ready = set(
            valid_basic_codes(
                store,
                daily_ready,
                start_date,
                end_date,
                MIN_QLIB_TRADING_DAYS,
                start_dates=start_dates,
                end_dates=end_dates,
            )
        )
        daily_ready = [code for code in daily_ready if code in basic_ready]
    if "factor" in spec.required_fields:
        factor_ready = {
            code
            for code in daily_ready
            if factors_valid(store, code, end_dates[code], start_dates[code])
        }
        daily_ready = [code for code in daily_ready if code in factor_ready]
    return valid_model_codes(
        store,
        daily_ready,
        spec.feature_frequency,
        start_date,
        end_date,
        MIN_QLIB_TRADING_DAYS,
    )


def run_backtest(
    config: AppConfig,
    spec: ModelSpec,
    qlib_dir: Path,
    model_dir: Path,
    backtest_id: str,
    fallback_retain_rank_limit: int = 20,
    rank_grace_days: int = 1,
    slippage_bps: float = 0.0,
    order_fee: float | None = None,
) -> dict[str, object]:
    set_log_context(progress="1/1", target=f"资金={config.backtest_capital}")
    return run_portfolio_backtest(
        config,
        spec,
        model_dir,
        backtest_directory(config.backtest_dir, backtest_id),
        config.backtest_capital,
        qlib_dir=qlib_dir,
        fallback_retain_rank_limit=fallback_retain_rank_limit,
        rank_grace_days=rank_grace_days,
        slippage_bps=slippage_bps,
        order_fee=order_fee,
    )


def run_backtest_pipeline(
    config: AppConfig,
    spec: ModelSpec,
    force: bool = False,
    backtest_id: str | None = None,
    retain_rank_limit: int | None = None,
    fallback_retain_rank_limit: int = 20,
    rank_grace_days: int = 1,
    max_holding_days: int | None = None,
    capital: int | None = None,
    slippage_bps: float = 0.0,
    order_fee: float | None = None,
) -> dict[str, object]:
    """独立执行已训练模型的回测，不触发准备或训练。"""
    if rank_grace_days < 0:
        raise ValueError("rank_grace_days 必须为非负整数")
    if retain_rank_limit is not None and retain_rank_limit <= 0:
        raise ValueError("retain_rank_limit 必须大于 0")
    if fallback_retain_rank_limit <= 0:
        raise ValueError("fallback_retain_rank_limit 必须大于 0")
    if max_holding_days is not None and max_holding_days <= 0:
        raise ValueError("max_holding_days 必须大于 0")
    if capital is not None and capital <= 0:
        raise ValueError("capital 必须大于 0")
    if slippage_bps < 0:
        raise ValueError("slippage_bps 必须为非负数")
    if order_fee is not None and order_fee < 0:
        raise ValueError("order_fee 必须为非负数")
    config = replace(
        config,
        retain_rank_limit=(
            config.retain_rank_limit
            if retain_rank_limit is None
            else retain_rank_limit
        ),
        fallback_retain_rank_limit=fallback_retain_rank_limit,
        rank_grace_days=rank_grace_days,
        trading_max_holding_days=(
            config.trading_max_holding_days
            if max_holding_days is None
            else max_holding_days
        ),
        backtest_capital=config.backtest_capital if capital is None else capital,
    )
    if config.fallback_retain_rank_limit < config.retain_rank_limit:
        raise ValueError(
            "fallback_retain_rank_limit 不能小于 retain_rank_limit"
        )
    model = create_research_model(config, spec)
    model_dir = model.artifact_dir
    if not model_artifacts_valid(model_dir, spec):
        raise ValueError(
            f"模型制品不存在或合同不完整：{spec.model_id}；请先执行 stock model-train"
        )
    resolved_backtest_id = backtest_id or build_backtest_id(
        config,
        spec,
        model_dir,
        fallback_retain_rank_limit=fallback_retain_rank_limit,
        rank_grace_days=rank_grace_days,
        slippage_bps=slippage_bps,
        order_fee=order_fee,
    )
    target = backtest_directory(config.backtest_dir, resolved_backtest_id)
    if backtest_id and (target / "summary.json").is_file():
        previous = read_backtest_summary(target)
        if previous.get("engineContractVersion") != BACKTEST_ENGINE_CONTRACT_VERSION:
            raise ValueError("指定的回测 ID 属于旧合同，请使用新的 backtest_id")
    reused = not force and backtest_artifact_valid(
        target,
        initial_cash=config.backtest_capital,
        retain_rank_limit=config.retain_rank_limit,
        fallback_retain_rank_limit=fallback_retain_rank_limit,
        rank_grace_days=rank_grace_days,
        max_holding_days=config.trading_max_holding_days,
        slippage_bps=slippage_bps,
        order_fee=0.0 if order_fee is None else order_fee,
    )
    if reused:
        result = read_backtest_summary(target)
    else:
        result = run_backtest(
            config,
            spec,
            model.qlib_dir,
            model_dir,
            resolved_backtest_id,
            fallback_retain_rank_limit=fallback_retain_rank_limit,
            rank_grace_days=rank_grace_days,
            slippage_bps=slippage_bps,
            order_fee=order_fee,
        )
    evaluation = evaluate_candidate(
        config, spec, model_dir, result, resolved_backtest_id
    )
    _write_backtest_metadata(
        target,
        resolved_backtest_id,
        spec,
        model_dir,
        result,
        evaluation,
    )
    StateStore(config.state_db_path).record_backtest_run(
        backtest_id=resolved_backtest_id,
        model_id=spec.model_id,
        model_artifact_hash=str(manifest_model_hash(model_dir)),
        dataset_id=spec.dataset_id,
        strategy_contract_hash=strategy_contract_hash(spec),
        backtest_contract_hash=_backtest_contract_hash(result),
        artifact_path=str(target),
        status="SUCCESS",
        summary=result,
        created_at=str(evaluation["createdAt"]),
        finished_at=str(evaluation["createdAt"]),
    )
    return {
        "modelId": spec.model_id,
        "backtestId": resolved_backtest_id,
        "backtest": result,
        "evaluation": evaluation,
        "artifactPath": str(target),
        "reused": reused,
    }


def run_portfolio_backtest_pipeline(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    qlib_dir: Path,
    *,
    force: bool = False,
    backtest_id: str | None = None,
    retain_rank_limit: int | None = None,
    fallback_retain_rank_limit: int = 20,
    rank_grace_days: int = 1,
    max_holding_days: int | None = None,
    capital: int | None = None,
    ranking_column: str = "model_rank",
    position_slots: int = 1,
    max_position_fraction: float = 1.0,
    slippage_bps: float = 0.0,
    order_fee: float | None = None,
) -> dict[str, object]:
    """对已有模型制品执行可复用的持仓数量对照回测。"""
    if ranking_column != "model_rank":
        raise ValueError("ranking_column 仅支持 model_rank")
    if not model_dir.is_dir() or not (model_dir / "model.pkl").is_file():
        raise ValueError(f"模型制品目录不存在或不完整：{model_dir}")
    if not (model_dir / "metrics.json").is_file() or not (
        model_dir / "test_predictions.parquet"
    ).is_file():
        raise ValueError(f"模型制品缺少指标或测试预测：{model_dir}")
    if not (qlib_dir / "calendars" / "day.txt").is_file():
        raise ValueError(f"Qlib 交易日历不存在：{qlib_dir}")
    if position_slots <= 0:
        raise ValueError("position_slots 必须大于 0")
    if not 0 < max_position_fraction <= 1:
        raise ValueError("max_position_fraction 必须在 (0, 1] 范围内")
    if rank_grace_days < 0 or fallback_retain_rank_limit <= 0:
        raise ValueError("排名保留参数无效")
    if capital is not None and capital <= 0:
        raise ValueError("capital 必须大于 0")
    if slippage_bps < 0 or (order_fee is not None and order_fee < 0):
        raise ValueError("滑点和费用必须为非负数")

    config = replace(
        config,
        retain_rank_limit=(
            config.retain_rank_limit
            if retain_rank_limit is None
            else retain_rank_limit
        ),
        fallback_retain_rank_limit=fallback_retain_rank_limit,
        rank_grace_days=rank_grace_days,
        trading_max_holding_days=(
            config.trading_max_holding_days
            if max_holding_days is None
            else max_holding_days
        ),
        backtest_capital=config.backtest_capital if capital is None else capital,
    )
    if config.fallback_retain_rank_limit < config.retain_rank_limit:
        raise ValueError("fallback_retain_rank_limit 不能小于 retain_rank_limit")

    resolved_backtest_id = backtest_id or build_portfolio_backtest_id(
        config,
        spec,
        model_dir,
        ranking_column=ranking_column,
        position_slots=position_slots,
        max_position_fraction=max_position_fraction,
        slippage_bps=slippage_bps,
        order_fee=order_fee,
    )
    target = backtest_directory(config.backtest_dir, resolved_backtest_id)
    if backtest_id and (target / "summary.json").is_file():
        previous = read_backtest_summary(target)
        if previous.get("engineContractVersion") != BACKTEST_ENGINE_CONTRACT_VERSION:
            raise ValueError("指定的回测 ID 属于旧合同，请使用新的 backtest_id")
    effective_order_fee = (
        0.0 if order_fee is None else order_fee
    )
    if not force and backtest_artifact_valid(
        target,
        initial_cash=config.backtest_capital,
        retain_rank_limit=config.retain_rank_limit,
        fallback_retain_rank_limit=config.fallback_retain_rank_limit,
        rank_grace_days=config.rank_grace_days,
        max_holding_days=config.trading_max_holding_days,
        slippage_bps=slippage_bps,
        order_fee=effective_order_fee,
        position_slots=position_slots,
        max_position_fraction=max_position_fraction,
    ):
        result = read_backtest_summary(target)
        evaluation = evaluate_candidate(
            config, spec, model_dir, result, resolved_backtest_id
        )
        _write_backtest_metadata(
            target,
            resolved_backtest_id,
            spec,
            model_dir,
            result,
            evaluation,
        )
        return {
            "modelId": spec.model_id,
            "backtestId": resolved_backtest_id,
            "backtest": result,
            "evaluation": evaluation,
            "artifactPath": str(target),
            "reused": True,
        }

    result = run_optimized_portfolio_backtest(
        config,
        spec,
        model_dir,
        target,
        config.backtest_capital,
        qlib_dir=qlib_dir,
        ranking_column=ranking_column,
        position_slots=position_slots,
        max_position_fraction=max_position_fraction,
        slippage_bps=slippage_bps,
        order_fee=effective_order_fee,
    )
    evaluation = evaluate_candidate(
        config, spec, model_dir, result, resolved_backtest_id
    )
    _write_backtest_metadata(
        target,
        resolved_backtest_id,
        spec,
        model_dir,
        result,
        evaluation,
    )
    StateStore(config.state_db_path).record_backtest_run(
        backtest_id=resolved_backtest_id,
        model_id=spec.model_id,
        model_artifact_hash=manifest_model_hash(model_dir),
        dataset_id=spec.dataset_id,
        strategy_contract_hash=strategy_contract_hash(spec),
        backtest_contract_hash=_backtest_contract_hash(result),
        artifact_path=str(target),
        status="SUCCESS",
        summary=result,
        created_at=str(evaluation["createdAt"]),
        finished_at=str(evaluation["createdAt"]),
    )
    return {
        "modelId": spec.model_id,
        "backtestId": resolved_backtest_id,
        "backtest": result,
        "evaluation": evaluation,
        "artifactPath": str(target),
        "reused": False,
    }


def evaluate_candidate(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    backtest: dict[str, object],
    backtest_id: str,
) -> dict[str, object]:
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    model_metrics = dict(metrics["metrics"])
    model_metrics.pop("topTailAbsoluteReturnGate", None)
    if not backtest_artifact_valid(
        backtest_directory(config.backtest_dir, backtest_id),
        initial_cash=config.backtest_capital,
        retain_rank_limit=config.retain_rank_limit,
        fallback_retain_rank_limit=config.fallback_retain_rank_limit,
        rank_grace_days=config.rank_grace_days,
        max_holding_days=config.trading_max_holding_days,
        slippage_bps=float(backtest["config"]["slippage_bps"]),
        order_fee=float(backtest["config"]["order_fee"]),
    ):
        raise ValueError("模型回测制品不完整")
    robustness = _backtest_robustness(
        backtest_directory(config.backtest_dir, backtest_id), backtest
    )
    candidate_checks = {
        "rankIcPositive": float(model_metrics.get("rankIcMean", 0.0)) > 0,
        "grossReturnPositive": float(backtest["grossReturnBeforeFees"]) > 0,
        "maxDrawdownWithin20Pct": abs(float(backtest["maxDrawdown"])) <= 0.20,
    }
    candidate_passed = all(candidate_checks.values())
    return {
        "createdAt": utc_now().isoformat(),
        "modelId": spec.model_id,
        "modelMetrics": model_metrics,
        "candidateGate": {
            "version": "candidate-execution-aware-v2",
            "rankingDiagnostics": {
                "quantileReturnMeans": model_metrics.get("quantileReturnMeans", {}),
            },
            "checks": candidate_checks,
            "passed": candidate_passed,
        },
        "decision": "PASS" if candidate_passed else "FAIL",
        "backtest": {
            "capital": config.backtest_capital,
            "grossProfit": backtest["grossProfitBeforeFees"],
            "grossReturn": backtest["grossReturnBeforeFees"],
            "maxDrawdown": float(backtest["maxDrawdown"]),
            "closedTrades": backtest["closedTrades"],
            "maxHoldingDays": config.trading_max_holding_days,
            "averageHoldingDays": backtest["averageHoldingDays"],
            "winRate": backtest["winRate"],
            "turnover": backtest["turnover"],
            "retainedDays": backtest["retainedDays"],
            "monthlyPerformance": backtest["monthlyPerformance"],
            "monthlyReturnStability": backtest["monthlyReturnStability"],
        },
        "robustness": robustness,
        "stressResults": {
            "status": "REQUIRES_SCENARIO_RUNS",
            "requiredSlippageMultipliers": [1, 2, 3],
            "feeMultipliers": [1, 1, 2],
        },
    }


def run_stability_evaluation(
    config: AppConfig,
    spec: ModelSpec,
    *,
    force: bool = False,
) -> dict[str, object]:
    """以 24/6/6 月、每 3 月滚动的窗口评估模型稳定性。"""
    gate_version = "wf-8-execution-aware-20pct-v3"
    model = create_research_model(config, spec)
    calendar_path = model.qlib_dir / "calendars" / "day.txt"
    windows = walk_forward_model_segments(
        calendar_path, label_horizon=spec.label_horizon
    )
    root = config.backtest_dir / "stability" / spec.model_id
    report_path = root / "stability-report.json"
    if report_path.is_file() and not force:
        existing = json.loads(report_path.read_text(encoding="utf-8"))
        if (existing.get("stabilityGate") or {}).get("version") == gate_version:
            return existing
    root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, object]] = []
    for index, segments in enumerate(windows, start=1):
        window_id = (
            f"wf_{index:02d}_{segments.test_start.isoformat()}_"
            f"{segments.test_end.isoformat()}"
        )
        window_root = root / window_id
        model_target = window_root / "model"
        backtest_target = window_root / "backtest"
        if force:
            shutil.rmtree(window_root, ignore_errors=True)
        if not model_artifacts_valid(model_target, spec):
            model.train(model_target, segments)
        backtest = run_portfolio_backtest(
            config,
            spec,
            model_target,
            backtest_target,
            config.backtest_capital,
            qlib_dir=model.qlib_dir,
            fallback_retain_rank_limit=config.fallback_retain_rank_limit,
        )
        metrics = json.loads(
            (model_target / "metrics.json").read_text(encoding="utf-8")
        )["metrics"]
        robustness = _backtest_robustness(
            backtest_target,
            backtest,
            period_start=segments.test_start,
            period_end=segments.test_end,
        )
        window_checks = {
            "rankIcPositive": float(metrics.get("rankIcMean", 0.0)) > 0,
            "grossReturnPositive": float(backtest["grossReturnBeforeFees"]) > 0,
            "maxDrawdownWithin20Pct": (
                abs(float(backtest["maxDrawdown"])) <= 0.20
            ),
        }
        passed = all(window_checks.values())
        results.append(
            {
                "windowId": window_id,
                "segments": {
                    key: value.isoformat()
                    for key, value in asdict(segments).items()
                },
                "metrics": metrics,
                "rankingDiagnostics": {
                    "quantileReturnMeans": metrics.get("quantileReturnMeans", {}),
                },
                "backtest": {
                    "grossReturn": backtest["grossReturnBeforeFees"],
                    "netReturn": backtest["netReturn"],
                    "maxDrawdown": backtest["maxDrawdown"],
                    "closedTrades": backtest["closedTrades"],
                },
                "robustness": robustness,
                "windowChecks": window_checks,
                "passed": passed,
            }
        )
    joint_passed_windows = sum(bool(item["passed"]) for item in results)
    required_window_count = 8
    required_joint_passed_windows = 6
    report = {
        "modelId": spec.model_id,
        "windowContract": {
            "trainMonths": 24,
            "validMonths": 6,
            "testMonths": 6,
            "stepMonths": 3,
        },
        "windows": results,
        "windowCount": len(results),
        "jointPassedWindows": joint_passed_windows,
        "stabilityGate": {
            "version": gate_version,
            "requiredWindowCount": required_window_count,
            "requiredJointPassedWindows": required_joint_passed_windows,
            "maxDrawdownLimit": 0.20,
            "checks": {
                "windowCount": len(results) >= required_window_count,
                "jointPassedWindows": (
                    joint_passed_windows >= required_joint_passed_windows
                ),
            },
        },
        "decision": (
            "PASS"
            if len(results) >= required_window_count
            and joint_passed_windows >= required_joint_passed_windows
            else "FAIL"
        ),
    }
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def _backtest_robustness(
    directory: Path,
    backtest: dict[str, object],
    *,
    period_start: date | None = None,
    period_end: date | None = None,
) -> dict[str, object]:
    trades = pd.read_parquet(directory / "trades.parquet")
    rejects = pd.read_parquet(directory / "rejects.parquet")
    monthly = list(backtest.get("monthlyPerformance") or [])
    if period_start is not None and period_end is not None:
        first_month = pd.Period(period_start, freq="M")
        last_month = pd.Period(period_end, freq="M")
        monthly = [
            row
            for row in monthly
            if first_month <= pd.Period(str(row["month"]), freq="M") <= last_month
        ]
    if trades.empty:
        return {
            "closedTrades": 0,
            "sampleStatus": "WARMUP",
            "eligibleForCapitalExpansion": False,
        }
    gross = pd.to_numeric(trades["grossPnl"], errors="coerce").fillna(0.0)
    total = float(gross.sum())
    instrument_profit = gross.groupby(trades["instrument"].astype(str)).sum()
    positive_month_profit = [
        float(row["grossProfit"])
        for row in monthly
        if float(row["grossProfit"]) > 0
    ]
    largest_trade_share = float(gross.max() / total) if total > 0 else None
    largest_instrument_share = (
        float(instrument_profit.max() / total) if total > 0 else None
    )
    largest_month_share = (
        max(positive_month_profit) / total
        if total > 0 and positive_month_profit
        else None
    )
    without_largest_three = float(total - gross.nlargest(3).sum())
    closed_trades = len(trades)
    positive_months = sum(
        float(row.get("grossProfit") or 0.0) > 0 for row in monthly
    )
    recent_three_all_negative = (
        len(monthly) >= 3
        and all(float(row.get("grossProfit") or 0.0) < 0 for row in monthly[-3:])
    )
    model_ranks = pd.to_numeric(trades.get("modelRank"), errors="coerce")
    executable_ranks = pd.to_numeric(
        trades.get("entryExecutableRank"), errors="coerce"
    )
    rank_displacement = (model_ranks - executable_ranks).dropna()
    selected_model_ranks = model_ranks.dropna().astype(int)
    selected_executable_ranks = executable_ranks.dropna().astype(int)
    trade_gross_returns = pd.to_numeric(
        trades.get("grossReturn"), errors="coerce"
    ).dropna()
    rejection_counts = (
        rejects["reason"].astype(str).value_counts().to_dict()
        if not rejects.empty and "reason" in rejects
        else {}
    )
    confidence_intervals = _bootstrap_profit_intervals(
        trades, float(backtest["initialCash"])
    )
    concentration_passed = (
        total > 0
        and (largest_trade_share or 0.0) <= 0.30
        and (largest_instrument_share or 0.0) <= 0.30
        and (largest_month_share or 0.0) <= 0.50
        and without_largest_three > 0
    )
    drawdown = abs(float(backtest["maxDrawdown"]))
    sample_status = (
        "READY"
        if closed_trades >= 100
        and len(monthly) >= 12
        and positive_months >= 6
        and not recent_three_all_negative
        else "WARMUP"
    )
    return {
        "closedTrades": closed_trades,
        "observedMonths": len(monthly),
        "positiveMonths": positive_months,
        "recentThreeMonthsAllNegative": recent_three_all_negative,
        "sampleStatus": sample_status,
        "sampleThresholds": {
            "minimumClosedTrades": 100,
            "minimumObservedMonths": 12,
            "minimumPositiveMonths": 6,
            "recentThreeMonthsCannotAllBeNegative": True,
        },
        "largestTradeProfitShare": largest_trade_share,
        "largestInstrumentProfitShare": largest_instrument_share,
        "largestMonthProfitShare": largest_month_share,
        "profitWithoutLargestThreeTrades": without_largest_three,
        "concentrationPassed": concentration_passed,
        "averageModelToExecutableRankDisplacement": (
            float(rank_displacement.mean()) if not rank_displacement.empty else 0.0
        ),
        "maxModelToExecutableRankDisplacement": (
            int(rank_displacement.max()) if not rank_displacement.empty else 0
        ),
        "selectedCandidateDiagnostics": {
            "modelRankCounts": {
                str(rank): int(count)
                for rank, count in selected_model_ranks.value_counts()
                .sort_index()
                .items()
            },
            "entryExecutableRankCounts": {
                str(rank): int(count)
                for rank, count in selected_executable_ranks.value_counts()
                .sort_index()
                .items()
            },
            "modelRank1SelectionRate": (
                float(selected_model_ranks.eq(1).mean())
                if not selected_model_ranks.empty
                else 0.0
            ),
            "averageModelRank": (
                float(selected_model_ranks.mean())
                if not selected_model_ranks.empty
                else 0.0
            ),
            "averageTradeGrossReturn": (
                float(trade_gross_returns.mean())
                if not trade_gross_returns.empty
                else 0.0
            ),
            "modelRankStrata": _model_rank_strata_diagnostics(trades),
        },
        "rejectionCounts": rejection_counts,
        "confidenceIntervals": confidence_intervals,
        "riskBand": (
            "NORMAL" if drawdown <= 0.20 else "REVIEW" if drawdown <= 0.30 else "RETRAIN"
        ),
        "eligibleForCapitalExpansion": (
            sample_status == "READY"
            and concentration_passed
            and drawdown <= 0.20
        ),
    }


def _model_rank_strata_diagnostics(trades: pd.DataFrame) -> dict[str, object]:
    """按模型排名区间汇总实际成交收益，识别过滤后的排名偏差。"""
    if trades.empty or not {"modelRank", "grossPnl"}.issubset(trades.columns):
        return {}
    frame = trades.copy()
    frame["modelRank"] = pd.to_numeric(frame["modelRank"], errors="coerce")
    frame["grossPnl"] = pd.to_numeric(frame["grossPnl"], errors="coerce")
    frame["grossReturn"] = pd.to_numeric(
        frame.get("grossReturn", pd.Series(index=frame.index, dtype="float64")),
        errors="coerce",
    )
    frame = frame.dropna(subset=["modelRank", "grossPnl"])
    if frame.empty:
        return {}

    strata = {
        "rank1": frame["modelRank"].eq(1),
        "rank2": frame["modelRank"].eq(2),
        "rank3To5": frame["modelRank"].between(3, 5),
        "rank6Plus": frame["modelRank"].ge(6),
    }
    result: dict[str, object] = {}
    for name, mask in strata.items():
        subset = frame.loc[mask]
        gross = subset["grossPnl"]
        returns = subset["grossReturn"].dropna()
        result[name] = {
            "closedTrades": int(len(subset)),
            "grossProfit": float(gross.sum()),
            "averageGrossReturn": float(returns.mean()) if not returns.empty else 0.0,
            "medianGrossReturn": float(returns.median()) if not returns.empty else 0.0,
            "winRate": float((gross > 0).mean()) if not gross.empty else 0.0,
            "worstTradeGrossPnl": float(gross.min()) if not gross.empty else 0.0,
        }
    return result


def _bootstrap_profit_intervals(
    trades: pd.DataFrame, initial_cash: float, samples: int = 1000
) -> dict[str, object]:
    gross = pd.to_numeric(trades["grossPnl"], errors="coerce").dropna().to_numpy()
    if len(gross) == 0 or initial_cash <= 0:
        return {"samples": 0, "tradeReturn95Pct": None, "monthlyBlockReturn95Pct": None}
    rng = np.random.default_rng(20261117)
    trade_totals = rng.choice(gross, size=(samples, len(gross)), replace=True).sum(axis=1)
    months = pd.to_datetime(trades["sellDate"]).dt.to_period("M")
    monthly = (
        pd.Series(gross, index=months).groupby(level=0).sum().to_numpy(dtype="float64")
    )
    monthly_totals = rng.choice(
        monthly, size=(samples, len(monthly)), replace=True
    ).sum(axis=1)
    return {
        "samples": samples,
        "randomSeed": 20261117,
        "tradeReturn95Pct": [
            float(value / initial_cash)
            for value in np.quantile(trade_totals, [0.025, 0.975])
        ],
        "monthlyBlockReturn95Pct": [
            float(value / initial_cash)
            for value in np.quantile(monthly_totals, [0.025, 0.975])
        ],
    }


def complete_model_artifacts_valid(
    config: AppConfig, spec: ModelSpec, model_dir: Path
) -> bool:
    if not model_artifacts_valid(model_dir, spec):
        return False
    backtest_id = build_backtest_id(config, spec, model_dir)
    return backtest_artifact_valid(
        backtest_directory(config.backtest_dir, backtest_id),
        initial_cash=config.backtest_capital,
        retain_rank_limit=config.retain_rank_limit,
        fallback_retain_rank_limit=config.fallback_retain_rank_limit,
        rank_grace_days=config.rank_grace_days,
        max_holding_days=config.trading_max_holding_days,
        slippage_bps=0.0,
        order_fee=0.0,
    )


def backtest_directory(backtest_root: Path, backtest_id: str) -> Path:
    """返回唯一回测实验目录；模型制品不复制到该目录。"""
    return backtest_root / backtest_id


def build_backtest_id(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    *,
    fallback_retain_rank_limit: int = 20,
    rank_grace_days: int = 1,
    slippage_bps: float = 0.0,
    order_fee: float | None = None,
) -> str:
    """根据模型制品和完整回测参数生成稳定、可复用的实验 ID。"""
    artifact_hash = hashlib.sha256((model_dir / "model.pkl").read_bytes()).hexdigest()
    contract = {
        "modelId": spec.model_id,
        "modelArtifactHash": artifact_hash,
        "rankingColumn": "model_rank",
        "retainRankLimit": config.retain_rank_limit,
        "fallbackRetainRankLimit": fallback_retain_rank_limit,
        "rankGraceDays": rank_grace_days,
        "maxHoldingDays": config.trading_max_holding_days,
        "initialCash": config.backtest_capital,
        "orderFee": 0.0,
        "effectiveOrderFee": (
            0.0 if order_fee is None else order_fee
        ),
        "slippageBps": slippage_bps,
        "allowedPrefixes": config.trading_allowed_prefixes,
        "timeContract": TRADING_TIME_CONTRACT,
        "engineContractVersion": BACKTEST_ENGINE_CONTRACT_VERSION,
    }
    digest = hashlib.sha256(
        json.dumps(contract, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    stamp = shanghai_now().strftime("%Y%m%d")
    model_slug = spec.model_id.lower().replace("_", "-")
    return f"bt_{stamp}_{model_slug}_{digest}"


def build_portfolio_backtest_id(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    *,
    ranking_column: str,
    position_slots: int,
    max_position_fraction: float,
    slippage_bps: float,
    order_fee: float | None,
) -> str:
    """为持股数量对照生成包含全部关键参数的稳定回测 ID。"""
    contract = {
        "modelId": spec.model_id,
        "modelArtifactHash": manifest_model_hash(model_dir),
        "rankingColumn": ranking_column,
        "positionSlots": position_slots,
        "maxPositionFraction": max_position_fraction,
        "retainRankLimit": config.retain_rank_limit,
        "fallbackRetainRankLimit": config.fallback_retain_rank_limit,
        "rankGraceDays": config.rank_grace_days,
        "maxHoldingDays": config.trading_max_holding_days,
        "initialCash": config.backtest_capital,
        "effectiveOrderFee": (
            0.0 if order_fee is None else order_fee
        ),
        "slippageBps": slippage_bps,
        "allowedPrefixes": config.trading_allowed_prefixes,
        "timeContract": TRADING_TIME_CONTRACT,
        "engineContractVersion": BACKTEST_ENGINE_CONTRACT_VERSION,
    }
    digest = hashlib.sha256(
        json.dumps(contract, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    stamp = shanghai_now().strftime("%Y%m%d")
    model_slug = spec.model_id.lower().replace("_", "-")
    return f"bt_{stamp}_{model_slug}_p{position_slots}_{digest}"


def _write_backtest_metadata(
    target: Path,
    backtest_id: str,
    spec: ModelSpec,
    model_dir: Path,
    result: dict[str, object],
    evaluation: dict[str, object],
) -> None:
    target.mkdir(parents=True, exist_ok=True)
    artifact_hash = hashlib.sha256((model_dir / "model.pkl").read_bytes()).hexdigest()
    manifest = {
        "backtestId": backtest_id,
        "modelId": spec.model_id,
        "modelArtifactPath": str(model_dir),
        "modelArtifactHash": artifact_hash,
        "datasetId": spec.dataset_id,
        "strategy": {
            "retainRankLimit": result["config"]["retain_rank_limit"],
            "fallbackRetainRankLimit": result["config"].get(
                "fallback_retain_rank_limit", 20
            ),
            "rankGraceDays": result["config"].get("rank_grace_days", 1),
            "maxHoldingDays": result["config"]["max_holding_days"],
        },
        "execution": {
            "initialCash": result["initialCash"],
            "orderFee": result["config"]["order_fee"],
            "slippageBps": result["config"]["slippage_bps"],
            "priceBenchmark": result["simulationType"],
        },
        "optimization": result.get("optimizationConfig"),
        "status": "EVALUATED",
    }
    (target / "backtest_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    (target / "evaluation.json").write_text(
        json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (target / "report.md").write_text(
        "# 回测报告\n\n"
        f"- 回测 ID：`{backtest_id}`\n"
        f"- 模型：`{spec.model_id}`\n"
        f"- 毛收益率：{float(result['grossReturnBeforeFees']):.4%}\n"
        f"- 最大回撤：{float(result['maxDrawdown']):.4%}\n"
        f"- 成交笔数：{result['closedTrades']}\n",
        encoding="utf-8",
    )


def manifest_model_hash(model_dir: Path) -> str:
    return hashlib.sha256((model_dir / "model.pkl").read_bytes()).hexdigest()


def _backtest_contract_hash(result: dict[str, object]) -> str:
    payload = json.dumps(result["config"], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _preparation_summary(preparation: dict[str, object]) -> dict[str, object]:
    return {
        "modelId": preparation["modelId"],
        "startDate": preparation["startDate"],
        "endDate": preparation["endDate"],
        "researchCodes": len(preparation["codes"]),
        "qlibReady": True,
        "dataQuality": preparation["dataQuality"],
    }


def _write_model_manifest(
    model_dir: Path,
    spec: ModelSpec,
    training: dict[str, object],
    segments: object,
    *,
    split: tuple[int, int, int] | None = None,
) -> None:
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    manifest = {
        "modelId": spec.model_id,
        "datasetId": spec.dataset_id,
        "algorithm": spec.algorithm,
        "algorithmParameters": spec.algorithm_parameters,
        "trainingObjective": spec.training_objective,
        "labelContract": spec.label_description,
        "trainSegments": {
            "trainStart": str(segments.train_start),
            "trainEnd": str(segments.train_end),
            "validStart": str(segments.valid_start),
            "validEnd": str(segments.valid_end),
            "testStart": str(segments.test_start),
            "testEnd": str(segments.test_end),
        },
        "modelArtifactHash": hashlib.sha256(
            (model_dir / "model.pkl").read_bytes()
        ).hexdigest(),
        "training": training,
        "metrics": metrics.get("metrics", {}),
        "status": "READY",
    }
    if split is not None:
        manifest["trainSplit"] = list(split)
    (model_dir / "model_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _existing_prediction_summary(
    model_dir: Path,
    path: Path,
    prediction_date: date,
    expected_instruments: set[str],
) -> dict[str, object] | None:
    frame = load_valid_prediction_artifact(model_dir, prediction_date)
    if frame is None:
        return None
    actual_instruments = {
        normalize_instrument(value) for value in frame["instrument"]
    }
    if actual_instruments != expected_instruments:
        return None
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    return {
        "modelId": metrics["modelId"],
        "model": metrics["model"],
        "featureSet": metrics["featureSet"],
        "predictionDate": prediction_date.isoformat(),
        "executionDate": str(frame.iloc[0]["execution_date"]),
        "rankingContractVersion": str(
            frame.iloc[0]["ranking_contract_version"]
        ),
        "universeRows": len(expected_instruments),
        "eligibleRows": len(frame),
        "rankingRows": len(frame),
        "path": str(path),
        "leadingRanks": [
            {
                "instrument": str(row.instrument),
                "modelRank": int(row.model_rank),
                "score": float(row.score),
            }
            for row in frame.head(5).itertuples(index=False)
        ],
    }


def _assert_task_success(
    store: StateStore, task_type: str, business_date: date
) -> None:
    task = store.task_status(task_type, business_date)
    if task is not None and task["status"] == "SUCCESS":
        return
    status = "MISSING" if task is None else str(task["status"])
    reason = "" if task is None else str(task.get("error_message") or "")
    detail = f"；原因={reason}" if reason else ""
    raise ValueError(
        f"前置任务未成功：{task_type}:{business_date.isoformat()}；"
        f"状态={status}{detail}"
    )


# AI_GENERATE_END-----10-- -------------
