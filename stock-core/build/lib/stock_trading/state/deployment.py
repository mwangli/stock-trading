# AI_GENERATE_START---1 ---

from __future__ import annotations

import hashlib
import json
import shutil
from bisect import bisect_left
from datetime import date, timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import numpy as np
import pandas as pd

from stock_trading.config import AppConfig, TRADING_TIME_CONTRACT
from stock_trading.market.domain import normalize_instrument, to_market_code
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.performance import RESEARCH_STANDARD_VERSION
from stock_trading.research.artifacts import model_artifacts_valid
from stock_trading.research.config import (
    MIN_QLIB_TRADING_DAYS,
    expected_qlib_contract,
    resolve_model_spec,
    strategy_contract_hash,
)
from stock_trading.research.dataset import QlibBinaryStore
from stock_trading.research.model import PREDICTION_LOOKBACK_DAYS

ALPHA158_WARMUP_TRADING_DAYS = 60
_MODEL_FILES = (
    "model.pkl", "metrics.json", "model_manifest.json", "research_evaluation.json",
    "test_predictions.parquet",
)
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _json_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(
        value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False,
    ) + "\n", encoding="utf-8")


def _copy_frame(
    source: Path,
    target: Path,
    start: date,
    end: date,
    *,
    factor: bool = False,
) -> None:
    with source.open("rb") as stream:
        frame = pd.read_parquet(stream)
    column = "operate_date" if factor else "trade_date"
    frame[column] = pd.to_datetime(frame[column], errors="raise")
    frame = frame.sort_values(column)
    dates = frame[column].dt.date
    selected = frame[dates.between(start, end)]
    if factor:
        selected = pd.concat([frame[dates < start].tail(1), selected])
    if selected.empty:
        raise ValueError(f"推理上下文没有必要行情：{source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    selected.to_parquet(target, index=False)


def build_deployment_package(config: AppConfig, destination: Path) -> dict[str, object]:
    """在空目录构建激活模型及其最小推理上下文，不读取生产状态。"""
    spec = resolve_model_spec(config.active_model_id)
    model_dir = spec.model_dir(config.model_dir)
    qlib_dir = spec.prepared_dir(config.prepared_dir)
    if not model_artifacts_valid(model_dir, spec):
        raise ValueError("激活模型研究制品无效；请先完成对应模型研究")
    evidence = json.loads((model_dir / "research_evaluation.json").read_text(encoding="utf-8"))
    model_hash = _digest(model_dir / "model.pkl")
    evaluation = evidence.get("evaluation", {})
    if (
        evidence.get("modelArtifactHash") != model_hash
        or evaluation.get("version") != RESEARCH_STANDARD_VERSION
        or evaluation.get("decision") != "PASS"
        or evaluation.get("passed") is not True
        or not evidence.get("researchId")
        or not evidence.get("inputFingerprint", {}).get("hash")
    ):
        raise ValueError("缺少绑定当前模型和当前研究标准的正式 PASS 证据")
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    if metrics.get("strategyContractHash") != strategy_contract_hash(spec):
        raise ValueError("激活模型策略合同不一致")
    if (qlib_dir / ".contract-version").read_text(encoding="ascii").strip() != expected_qlib_contract(spec):
        raise ValueError("激活模型的 Qlib 合同已过期")
    calendar = [date.fromisoformat(line) for line in
                (qlib_dir / "calendars/day.txt").read_text(encoding="utf-8").splitlines()
                if line.strip()]
    if len(calendar) < MIN_QLIB_TRADING_DAYS or calendar != sorted(set(calendar)):
        raise ValueError("激活模型的 Qlib 交易日历不足或顺序无效")
    inference_index = bisect_left(calendar, calendar[-1] - timedelta(days=PREDICTION_LOOKBACK_DAYS))
    first = max(0, inference_index - ALPHA158_WARMUP_TRADING_DAYS)
    context_calendar = calendar[first:]
    start, end = context_calendar[0], context_calendar[-1]
    intervals: dict[str, tuple[date, date]] = {}
    for line in (qlib_dir / "instruments/all.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        instrument, begin, finish = line.split("\t")
        begin_date, finish_date = max(start, date.fromisoformat(begin)), min(end, date.fromisoformat(finish))
        if begin_date <= finish_date:
            intervals[normalize_instrument(instrument)] = (begin_date, finish_date)
    if not intervals:
        raise ValueError("激活模型的推理上下文没有股票")
    local_root = config.market_dir.parent
    model_relative = model_dir.relative_to(local_root)
    qlib_relative = qlib_dir.relative_to(local_root)
    market_relative = config.market_dir.relative_to(local_root)
    for relative in (model_relative, qlib_relative, market_relative):
        if ".." in relative.parts:
            raise ValueError("交付目录必须位于 data 根目录内")
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise ValueError("交付暂存目录必须为空")
    target_model = destination / model_relative
    target_model.mkdir(parents=True)
    for name in _MODEL_FILES:
        source = model_dir / name
        if source.is_file():
            shutil.copy2(source, target_model / name)
    if _digest(target_model / "model.pkl") != model_hash:
        raise ValueError("打包期间模型制品发生变化")
    copied_evidence = json.loads((target_model / "research_evaluation.json").read_text(encoding="utf-8"))
    if copied_evidence != evidence:
        raise ValueError("打包期间研究证据发生变化")
    target_qlib = destination / qlib_relative
    (target_qlib / "calendars").mkdir(parents=True)
    (target_qlib / "instruments").mkdir()
    (target_qlib / "calendars/day.txt").write_text(
        "".join(f"{value.isoformat()}\n" for value in context_calendar), encoding="utf-8",
    )
    (target_qlib / "instruments/all.txt").write_text(
        "".join(f"{instrument}\t{begin}\t{finish}\n" for instrument, (begin, finish) in sorted(intervals.items())),
        encoding="utf-8",
    )
    shutil.copy2(qlib_dir / ".contract-version", target_qlib / ".contract-version")
    store = QlibBinaryStore(ParquetMarketStore(config.market_dir, source="derived"), qlib_dir, spec)
    for instrument in sorted(intervals):
        for field in store._qlib_fields:
            relative = Path("features") / instrument.lower() / f"{field}.day.bin"
            payload = np.fromfile(qlib_dir / relative, dtype="<f4")
            if len(payload) < 2 or not np.isfinite(payload[0]) or payload[0] != int(payload[0]):
                raise ValueError(f"Qlib 字段头无效：{instrument}/{field}")
            offset = int(payload[0])
            stop = offset + len(payload) - 1
            if offset < 0 or stop > len(calendar):
                raise ValueError(f"Qlib 字段范围无效：{instrument}/{field}")
            left, right = max(first, offset), min(len(calendar), stop)
            if left >= right:
                raise ValueError(f"Qlib 字段缺少推理上下文：{instrument}/{field}")
            selected = np.concatenate((np.array([left - first], dtype="<f4"), payload[1 + left - offset:1 + right - offset]))
            target = target_qlib / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            selected.astype("<f4").tofile(target)
    codes = {to_market_code(instrument) for instrument in intervals}
    stocks = pd.read_parquet(config.market_dir / "raw/stock/stocks.parquet")
    stocks = stocks[stocks["code"].isin(codes)]
    if set(stocks["code"]) != codes:
        raise ValueError("股票基础信息缺少推理上下文中的股票")
    stock_relative = market_relative / "raw/stock"
    stock_target = destination / stock_relative
    stock_target.mkdir(parents=True)
    stocks.to_parquet(stock_target / "stocks.parquet", index=False)
    directories = [model_relative.as_posix(), qlib_relative.as_posix(), stock_relative.as_posix()]
    for code in sorted(codes):
        facts = [
            (f"raw/daily/code={code}/bars.parquet", False),
            (f"derived/basic/code={code}/indicators.parquet", False),
            (f"derived/factor/code={code}/factors.parquet", True),
        ]
        if spec.data_level in {"L2", "L3"}:
            facts.append((f"derived/minute5_summary/code={code}/windows.parquet", False))
        if spec.data_level == "L3":
            facts.extend([
                (f"derived/minute1_morning_summary/code={code}/features.parquet", False),
                (f"derived/minute1_full_summary/code={code}/features.parquet", False),
            ])
        for name, factor in facts:
            relative = market_relative / name
            _copy_frame(config.market_dir / name, destination / relative, start, end, factor=factor)
            directories.append(relative.parent.as_posix())
    source_files = [_PROJECT_ROOT / "pyproject.toml"] + sorted((_PROJECT_ROOT / "src/stock_trading").rglob("*.py"))
    sources = {path.relative_to(_PROJECT_ROOT).as_posix(): _digest(path) for path in source_files}
    dependencies: dict[str, str] = {}
    for name in ("numpy", "pandas", "pyarrow", "pyqlib", "lightgbm", "xgboost"):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = "MISSING"
    file_hashes = {path.relative_to(destination).as_posix(): _digest(path)
                   for path in sorted(destination.rglob("*")) if path.is_file()}
    manifest = {
        "version": "model-deployment-v1",
        "modelId": spec.model_id,
        "datasetId": spec.dataset_id,
        "modelArtifactHash": model_hash,
        "researchId": evidence["researchId"],
        "researchStandardVersion": RESEARCH_STANDARD_VERSION,
        "researchInputFingerprint": evidence["inputFingerprint"]["hash"],
        "researchEvidenceHash": _digest(target_model / "research_evaluation.json"),
        "timeContractVersion": TRADING_TIME_CONTRACT,
        "strategyContractHash": strategy_contract_hash(spec),
        "qlibContract": expected_qlib_contract(spec),
        "sourceHash": _json_hash(sources),
        "sourceFiles": sources,
        "dependencies": dependencies,
        "context": {"startDate": start.isoformat(), "endDate": end.isoformat(),
                    "inferenceStartDate": calendar[inference_index].isoformat(),
                    "lookbackCalendarDays": PREDICTION_LOOKBACK_DAYS,
                    "warmupTradingDays": inference_index - first,
                    "instruments": len(intervals)},
        "directories": directories,
        "files": file_hashes,
    }
    _write_json(target_model / "deployment_manifest.json", manifest)
    return {"directories": directories, "manifest": manifest}

# AI_GENERATE_END---1 ---
