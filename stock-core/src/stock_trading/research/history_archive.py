# AI_GENERATE_START--

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

from stock_trading.config import AppConfig
from stock_trading.runtime.jobs import redact


_MAX_SOURCE_BYTES = 32 * 1024 * 1024
_METRIC_FIELDS = (
    "initialCash", "grossProfitBeforeFees", "grossReturnBeforeFees", "maxDrawdown",
    "closedTrades", "winRate", "rankIcMean", "predictionRows", "predictionCoverage",
    "evaluatedRows", "accuracy", "balancedAccuracy", "dailyAuc", "brier", "logLoss",
    "baselineBrier", "baselineLogLoss", "dailyMeanAccuracy",
)
_CONTRACT_FIELDS = (
    "label", "labelContract", "signalTiming", "rankReadyTime", "executionDateOffset",
    "executionWindow", "priceBenchmark", "holdingPolicy", "buyWindow", "sellWindow",
    "positionSlots", "orderFee", "slippageBps", "fees", "assumedSlippageBps",
    "capital", "sameDayRebuyAllowed",
)
_PERIOD_FIELDS = (
    "start", "end", "signalStart", "signalEnd", "test_start", "test_end",
    "train_start", "train_end", "valid_start", "valid_end", "settlementEnd", "actualEnd",
)
_REPORT_FIELDS = (
    "modelId", "capital", "grossReturn", "grossReturnBeforeFees", "grossProfitBeforeFees",
    "maxDrawdown", "closedTrades", "winRate", "rankIcMean", "averageHoldingDays",
    "averageCapitalUtilization", "concentrationPassed",
)
_DOCUMENT_NAMES = (
    "model-combination-backtest-report.md",
    "model-candidate-validation-report-20261212.md",
    "model-l1-admission-verdict-20261213.md",
    "model-strategy-research-design.md",
)


def _safe_scalar(value: Any) -> str | int | float | bool | None:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str) and len(value) <= 512:
        if redact(value) == value and not re.search(r"(?:[A-Za-z]:[\\/]|^/)", value):
            return value
    return None


def _selected(payload: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    result: dict[str, Any] = {}
    for key in fields:
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, list) and len(value) <= 8:
            items = [_safe_scalar(item) for item in value]
            if all(item is not None for item in items):
                result[key] = items
        else:
            safe = _safe_scalar(value)
            if safe is not None:
                result[key] = safe
    return result


def _source_record(path: Path, root: Path, kind: str, group: str) -> dict[str, Any]:
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root) or path.is_symlink():
        raise ValueError("文件不在指定目录内")
    relative = resolved_path.relative_to(resolved_root).as_posix()
    if path.stat().st_size > _MAX_SOURCE_BYTES:
        raise ValueError("文件超过读取限制")
    raw = path.read_bytes()
    if len(raw) > _MAX_SOURCE_BYTES:
        raise ValueError("文件超过读取限制")
    source_hash = hashlib.sha256(raw).hexdigest()
    identity = hashlib.sha256(f"{kind}:{relative}".encode("utf-8")).hexdigest()
    source = {"kind": kind, "group": group, "path": relative}
    record: dict[str, Any] = {
        "researchId": f"history-{identity[:32]}",
        "topic": group,
        "hypothesis": None,
        "changedVariable": None,
        "modelId": None,
        "label": None,
        "timeContract": None,
        "data": None,
        "code": None,
        "evidenceLevel": "UNKNOWN",
        "summary": {},
        "conclusion": None,
        "artifacts": [source],
        "source": source,
        "sourceHash": source_hash,
    }
    if kind == "document":
        text = raw.decode("utf-8-sig")
        title = re.search(r"(?m)^title:\s*(.+?)\s*$", text)
        if title:
            record["topic"] = _safe_scalar(title.group(1)) or group
        record["evidenceLevel"] = "历史文档，未重新验证"
        status = re.search(r"(?m)^status:\s*(.+?)\s*$", text)
        verified = re.search(r"(?m)^last_verified:\s*(.+?)\s*$", text)
        record["summary"] = {
            "documentStatus": _safe_scalar(status.group(1)) if status else None,
            "evidenceDate": _safe_scalar(verified.group(1)) if verified else None,
        }
        for line in text.splitlines():
            if line.startswith(">") and "结论" in line:
                record["conclusion"] = _safe_scalar(line.lstrip("> ").replace("**", ""))
                if record["conclusion"]:
                    break
        return record

    payload = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("JSON 根节点不是对象")
    manifest = payload.get("manifest") if isinstance(payload.get("manifest"), dict) else {}
    contract = payload.get("researchContract")
    if not isinstance(contract, dict):
        contract = payload.get("timeContract")
    if not isinstance(contract, dict):
        contract = manifest
    selected_contract = _selected(contract, _CONTRACT_FIELDS)
    record["hypothesis"] = _safe_scalar(payload.get("hypothesis") or contract.get("hypothesis"))
    record["changedVariable"] = _safe_scalar(payload.get("changedVariable") or contract.get("changedVariable"))
    record["evidenceLevel"] = "历史研究制品，未重新验证"
    record["conclusion"] = _safe_scalar(payload.get("conclusion") or payload.get("decision"))
    record["modelId"] = _safe_scalar(payload.get("modelId"))
    hashes = manifest.get("sourceSha256")
    if isinstance(hashes, dict):
        safe_hashes = {
            name: digest for name, digest in hashes.items()
            if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name)
            and isinstance(digest, str) and re.fullmatch(r"[a-fA-F0-9]{64}", digest)
        }
        if safe_hashes:
            record["code"] = {"sourceSha256": safe_hashes}
    record["label"] = selected_contract.get("label") or selected_contract.get("labelContract")
    record["timeContract"] = selected_contract or None
    data = _selected(payload.get("simulationPeriod"), _PERIOD_FIELDS)
    data.update(_selected(payload.get("oosSegments"), _PERIOD_FIELDS))
    if not data:
        data = _selected(manifest, _PERIOD_FIELDS)
    splits = payload.get("splits")
    if isinstance(splits, dict):
        safe_splits = {
            name: _selected(splits[name], _PERIOD_FIELDS)
            for name in ("train", "valid", "early", "calibration", "test")
            if isinstance(splits.get(name), dict)
        }
        if safe_splits:
            data["splits"] = safe_splits
    record["data"] = data or None
    summary = _selected(payload, _METRIC_FIELDS)
    initial = payload.get("initial")
    rolling = payload.get("rolling")
    phases = {
        "initial": initial.get("results") if isinstance(initial, dict) else None,
        "rolling": rolling,
    }
    for phase, candidates in phases.items():
        if isinstance(candidates, dict):
            selected = {}
            for name, candidate in list(candidates.items())[:30]:
                if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name) and isinstance(candidate, dict):
                    metrics = _selected(candidate.get("summary"), _METRIC_FIELDS)
                    if metrics:
                        selected[name] = metrics
            if selected:
                summary[phase] = selected
    oos = payload.get("oos")
    if isinstance(oos, list):
        summary["reportedOos"] = [
            _selected(item, _REPORT_FIELDS) for item in oos[:100] if isinstance(item, dict)
        ]
        if len(oos) > 100:
            summary["reportedOosTruncated"] = True
    record["summary"] = summary
    return record


def collect_history_archives(config: AppConfig) -> dict[str, Any]:
    runtime_root = config.backtest_dir.resolve().parents[2]
    backtests = config.backtest_dir.resolve()
    models = backtests.parent
    project_root = Path(__file__).resolve().parents[4]
    records: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    def collect(path: Path, root: Path, kind: str, group: str) -> None:
        try:
            records.append(_source_record(path, root, kind, group))
        except (OSError, ValueError, UnicodeError, json.JSONDecodeError):
            try:
                relative = path.relative_to(root).as_posix()
            except ValueError:
                relative = path.name
            errors.append({"source": kind, "path": relative, "message": "文件无法读取或解析"})

    if backtests.is_dir():
        for name in ("report.json", "summary.json", "stability-report.json"):
            for path in sorted(backtests.rglob(name)):
                relative = path.relative_to(backtests)
                group = relative.parts[0] if len(relative.parts) > 1 else "backtests"
                collect(path, runtime_root, "backtest", group)
    if models.is_dir():
        for path in sorted(models.glob("direction-study-*/metrics.json")):
            collect(path, runtime_root, "direction-study", path.parent.name)
    documents = project_root / "documents" / "02-business"
    for name in _DOCUMENT_NAMES:
        path = documents / name
        if path.is_file():
            collect(path, project_root, "document", path.stem)
    if config.state_db_path.is_file():
        allowed = {
            "topic", "hypothesis", "changedVariable", "modelId", "label", "timeContract",
            "data", "code", "evidenceLevel", "summary", "conclusion", "artifacts",
            "baselineResearchId", "parentResearchId", "researchDate", "decision", "method", "source",
        }
        uri = config.state_db_path.resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True) as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'model_research'"
            ).fetchone()
            rows = connection.execute(
                "SELECT research_id, config_json, artifact_hash FROM model_research "
                "WHERE status = 'ARCHIVED' AND research_id LIKE 'archive-%' ORDER BY created_at, research_id"
            ).fetchall() if exists else []
        for research_id, config_json, artifact_hash in rows:
            try:
                payload = json.loads(config_json)
                item = {key: value for key, value in payload.items() if key in allowed}
                item.update(researchId=research_id, sourceHash=artifact_hash)
                if redact(item) != item:
                    raise ValueError("研究档案包含敏感内容")
                records.append(item)
            except (TypeError, ValueError, json.JSONDecodeError):
                errors.append({"source": "local-archive", "path": research_id, "message": "档案无法安全导出"})
    return {"records": records, "errors": errors}


def export_history_archives(config: AppConfig, destination: Path) -> dict[str, Any]:
    result = collect_history_archives(config)
    with destination.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, indent=2, allow_nan=False)
    return {"path": str(destination.resolve()), "count": len(result["records"]), "errors": result["errors"]}


# AI_GENERATE_END--
