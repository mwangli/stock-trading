# AI_GENERATE_START--

from __future__ import annotations

import json
import math
import os
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from stock_trading.config import AppConfig
from stock_trading.research.config import all_model_specs
from stock_trading.runtime.jobs import redact


_DATASETS = (
    ("raw-daily", "原始日线行情", "raw/daily"),
    ("raw-minute5", "原始 5 分钟行情", "raw/minute5"),
    ("raw-minute1", "原始 1 分钟行情", "raw/minute1"),
    ("derived-basic", "日线基础特征", "derived/basic"),
    ("derived-factor", "复权因子", "derived/factor"),
    ("derived-minute5", "5 分钟窗口摘要", "derived/minute5_summary"),
    ("derived-minute1-morning", "上午 1 分钟摘要", "derived/minute1_morning_summary"),
    ("derived-minute1-full", "全日 1 分钟摘要", "derived/minute1_full_summary"),
)


def _warn(warnings: list[str], subject: str, error: object) -> None:
    warnings.append(str(redact(f"{subject}：{error}")))


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def _read_object(path: Path, root: Path, warnings: list[str]) -> dict[str, Any]:
    try:
        if not _inside(path, root):
            raise ValueError("制品路径超出研究目录")
        if not path.exists():
            return {}
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError("JSON 制品必须为对象")
        return result
    except (OSError, ValueError) as error:
        _warn(warnings, str(path), error)
        return {}


def _prepared_range(path: Path, root: Path, warnings: list[str]) -> dict[str, str] | None:
    try:
        if not _inside(path, root):
            raise ValueError("交易日历路径超出研究目录")
        if not path.exists():
            return None
        days = [date.fromisoformat(line.strip()) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return {"start": min(days).isoformat(), "end": max(days).isoformat()} if days else None
    except (OSError, ValueError) as error:
        _warn(warnings, str(path), error)
        return None


def _models(config: AppConfig, warnings: list[str]) -> list[dict[str, Any]]:
    models = []
    for spec in all_model_specs():
        directory = spec.model_dir(config.model_dir)
        manifest = _read_object(directory / "model_manifest.json", config.model_dir, warnings)
        prepared = spec.prepared_dir(config.prepared_dir) / "calendars/day.txt"
        artifact = directory / "model.pkl"
        try:
            trained = _inside(artifact, config.model_dir) and artifact.is_file()
            if not _inside(artifact, config.model_dir):
                _warn(warnings, spec.model_id, "模型制品路径超出研究目录")
        except OSError as error:
            _warn(warnings, spec.model_id, error)
            trained = False
        models.append({
            "modelId": spec.model_id,
            "dataLevel": spec.data_level,
            "algorithm": spec.algorithm,
            "trainingObjective": spec.training_objective,
            "featureSet": spec.feature_set,
            "signalTiming": spec.strategy.signal_timing,
            "rankReadyTime": spec.strategy.rank_ready_time,
            "buyWindow": list(spec.strategy.buy_window),
            "sellWindow": list(spec.strategy.sell_window),
            "holdingPolicy": spec.strategy.holding_policy,
            "labelContract": spec.label_description,
            "requiredFields": list(spec.required_fields),
            "algorithmParameters": spec.algorithm_parameters,
            "trained": trained,
            "artifactHash": manifest.get("modelArtifactHash"),
            "trainSegments": manifest.get("trainSegments") or {},
            "trainSplit": manifest.get("trainSplit"),
            "preparedRange": _prepared_range(prepared, config.prepared_dir, warnings),
        })
    return models


def _dataset(root: Path, key: str, label: str, relative: str, warnings: list[str]) -> dict[str, Any]:
    directory = root / relative
    count = 0
    latest: float | None = None
    try:
        if not _inside(directory, root):
            raise ValueError("行情目录超出配置的 market 根目录")
        if directory.exists() and not directory.is_dir():
            raise ValueError("行情路径不是目录")
        if directory.is_dir():
            def on_error(error: OSError) -> None:
                _warn(warnings, str(directory), error)

            for current, directories, files in os.walk(directory, followlinks=False, onerror=on_error):
                current_path = Path(current)
                allowed = []
                for name in directories:
                    child = current_path / name
                    if child.is_symlink() or not _inside(child, root):
                        _warn(warnings, str(child), "跳过链接或研究目录外路径")
                    else:
                        allowed.append(name)
                directories[:] = allowed
                for name in files:
                    if not name.endswith(".parquet"):
                        continue
                    file = current_path / name
                    if not _inside(file, root):
                        _warn(warnings, str(file), "跳过研究目录外文件")
                        continue
                    try:
                        modified = file.stat().st_mtime
                    except OSError as error:
                        _warn(warnings, str(file), error)
                        continue
                    count += 1
                    latest = modified if latest is None else max(latest, modified)
    except (OSError, ValueError) as error:
        _warn(warnings, str(directory), error)
    return {
        "key": key,
        "label": label,
        "path": str(directory),
        "fileCount": count,
        "latestModified": datetime.fromtimestamp(latest, timezone.utc).isoformat() if latest is not None else None,
    }


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _backtest(row: sqlite3.Row) -> dict[str, Any]:
    summary = json.loads(row["summary_json"])
    if not isinstance(summary, dict):
        raise ValueError("回测摘要必须为 JSON 对象")
    initial_cash = _number(summary.get("initialCash"))
    period = summary.get("simulationPeriod") or {}
    config = summary.get("config") or {}
    monthly = summary.get("monthlyPerformance") or []
    if not isinstance(period, dict) or not isinstance(config, dict) or not isinstance(monthly, list):
        raise ValueError("回测摘要的区间、配置或月收益字段格式无效")
    curve = []
    monthly_returns = []
    for item in monthly:
        if not isinstance(item, dict):
            raise ValueError("月收益记录必须为对象")
        end_equity = _number(item.get("endGrossEquity"))
        if item.get("month") and initial_cash is not None and initial_cash > 0 and end_equity is not None:
            curve.append({"date": str(item["month"]), "return": end_equity / initial_cash - 1})
        monthly_returns.append(_number(item.get("realizedGrossMonthlyReturn", item.get("grossReturn"))))
    closed_trades = _number(summary.get("closedTrades"))
    return {
        "backtestId": row["backtest_id"],
        "modelId": row["model_id"],
        "modelArtifactHash": row["model_artifact_hash"],
        "datasetId": row["dataset_id"],
        "strategyContractHash": row["strategy_contract_hash"],
        "backtestContractHash": row["backtest_contract_hash"],
        "status": row["status"],
        "createdAt": row["created_at"],
        "finishedAt": row["finished_at"],
        "initialCash": initial_cash,
        "testStart": period.get("signalStart") or row["test_start"],
        "testEnd": period.get("signalEnd") or row["test_end"],
        "grossReturn": _number(summary.get("grossReturnBeforeFees")),
        "maxDrawdown": _number(summary.get("maxDrawdown")),
        "closedTrades": int(closed_trades) if closed_trades is not None else None,
        "grossProfit": _number(summary.get("grossProfitBeforeFees")),
        "orderFee": _number(config.get("order_fee")),
        "slippageBps": _number(config.get("slippage_bps")),
        "artifactPath": row["artifact_path"],
        "grossCurve": curve,
        "positiveMonths": sum(value > 0 for value in monthly_returns) if all(value is not None for value in monthly_returns) else None,
        "monthCount": len(monthly),
    }


def _backtests(config: AppConfig, warnings: list[str]) -> list[dict[str, Any]]:
    path = config.state_db_path
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            table = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='backtest_run'").fetchone()
            if table is None:
                return []
            rows = connection.execute("SELECT * FROM backtest_run ORDER BY created_at DESC, backtest_id DESC LIMIT 100").fetchall()
        results = []
        for row in rows:
            try:
                results.append(_backtest(row))
            except (TypeError, ValueError) as error:
                _warn(warnings, str(row["backtest_id"]), error)
        return results
    except (OSError, sqlite3.Error) as error:
        _warn(warnings, "读取研究回测摘要失败", error)
        return []


def snapshot(config: AppConfig) -> dict[str, Any]:
    warnings: list[str] = []
    home = config.state_db_path.parents[2]
    result = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "activeModelId": config.active_model_id,
        "exportsPath": str(home / "data/exports"),
        "models": _models(config, warnings),
        "datasets": [_dataset(config.market_dir, key, label, relative, warnings) for key, label, relative in _DATASETS],
        "backtests": _backtests(config, warnings),
        "warnings": warnings,
    }
    return redact(result)

# AI_GENERATE_END--
