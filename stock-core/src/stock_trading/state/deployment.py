# AI_GENERATE_START---2 ---

from __future__ import annotations

import hashlib
import json
import shutil
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from stock_trading.config import AppConfig, TRADING_TIME_CONTRACT
from stock_trading.performance import RESEARCH_STANDARD_VERSION
from stock_trading.research.artifacts import model_artifacts_valid
from stock_trading.research.config import (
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


def build_deployment_package(config: AppConfig, destination: Path) -> dict[str, object]:
    """在空目录构建激活模型及其交付清单。"""
    spec = resolve_model_spec(config.active_model_id)
    model_dir = spec.model_dir(config.model_dir)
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
    copied_evidence = json.loads((target_model / "research_evaluation.json").read_text(encoding="utf-8"))
    if copied_evidence != evidence:
        raise ValueError("打包期间研究证据发生变化")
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
        "version": "model-deployment-v2",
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
        "files": file_hashes,
    }
    _write_json(target_model / "deployment_manifest.json", manifest)
    return {"manifest": manifest}

# AI_GENERATE_END---2 ---
