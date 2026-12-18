# AI_GENERATE_START---3 -----

from __future__ import annotations

import hashlib
import json
import shutil
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from stock_trading.config import AppConfig, TRADING_TIME_CONTRACT
from stock_trading.research.artifacts import validate_model_artifacts
from stock_trading.research.config import (
    ModelSpec,
    expected_qlib_contract,
    resolve_model_spec,
    strategy_contract_hash,
)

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


def model_runtime_dependencies(spec: ModelSpec) -> tuple[str, ...]:
    names = ("numpy", "pandas", "pyarrow", "pyqlib", "lightgbm", "scikit-learn")
    if spec.algorithm in {"XGBoost", "Ensemble"}:
        return (*names, "xgboost")
    if spec.algorithm not in {"LightGBM", "LogisticRegression"}:
        raise ValueError(f"不支持的模型算法：{spec.algorithm}")
    return names


def build_deployment_package(config: AppConfig, destination: Path) -> dict[str, object]:
    """在空目录构建激活模型及其交付清单。"""
    spec = resolve_model_spec(config.active_model_id)
    model_dir = spec.model_dir(config.model_dir)
    validate_model_artifacts(model_dir, spec)
    model_hash = _digest(model_dir / "model.pkl")
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    evidence_path = model_dir / "research_evaluation.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8")) if evidence_path.is_file() else None
    if evidence is not None and evidence.get("modelArtifactHash") != model_hash:
        raise ValueError("研究证据与模型哈希不一致")
    evaluation = evidence.get("evaluation", {}) if evidence is not None else {}
    research_status = metrics.get("researchEvidenceStatus") or evaluation.get("decision") or "UNKNOWN"
    if metrics.get("strategyContractHash") != strategy_contract_hash(spec):
        raise ValueError("激活模型策略合同不一致")
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise ValueError("交付暂存目录必须为空")
    target_model = destination / "models" / "trained" / spec.model_id
    target_model.mkdir(parents=True)
    for name in _MODEL_FILES:
        source = model_dir / name
        if source.is_file():
            shutil.copy2(source, target_model / name)
    if _digest(target_model / "model.pkl") != model_hash:
        raise ValueError("打包期间模型制品发生变化")
    if evidence is not None:
        copied_evidence = json.loads((target_model / "research_evaluation.json").read_text(encoding="utf-8"))
        if copied_evidence != evidence:
            raise ValueError("打包期间研究证据发生变化")
    source_files = [_PROJECT_ROOT / "pyproject.toml"] + sorted((_PROJECT_ROOT / "src/stock_trading").rglob("*.py"))
    sources = {path.relative_to(_PROJECT_ROOT).as_posix(): _digest(path) for path in source_files}
    dependencies: dict[str, str] = {}
    for name in model_runtime_dependencies(spec):
        try:
            dependencies[name] = version("xgboost-cpu" if name == "xgboost" else name)
        except PackageNotFoundError as error:
            raise ValueError(f"缺少模型运行依赖：{name}") from error
    file_hashes = {path.relative_to(destination).as_posix(): _digest(path)
                   for path in sorted(destination.rglob("*")) if path.is_file()}
    manifest = {
        "version": "model-deployment-v3",
        "modelId": spec.model_id,
        "datasetId": spec.dataset_id,
        "modelArtifactHash": model_hash,
        "researchEvidenceStatus": research_status,
        "timeContractVersion": TRADING_TIME_CONTRACT,
        "strategyContractHash": strategy_contract_hash(spec),
        "qlibContract": expected_qlib_contract(spec),
        "sourceHash": _json_hash(sources),
        "sourceFiles": sources,
        "dependencies": dependencies,
        "files": file_hashes,
    }
    _write_json(target_model / "deployment_manifest.json", manifest)
    return {"manifest": manifest}

# AI_GENERATE_END---3 -----
