# AI_GENERATE_START---2 -------

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import tempfile
import zipfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO
from uuid import uuid4

from stock_trading.config import AppConfig, TRADING_TIME_CONTRACT

MAX_PACKAGE_BYTES = 512 * 1024 * 1024

# 已交付 v3 包可能包含修复前的导入器源码哈希。
_V3_LEGACY_IMPORTER_HASHES = {
    "da8208f2d970701da2ae593212bb51fa18ed45b631cee85a32a3b3980e7f5984",
    "f6d36c0143687fd0bc4c1bbc2617e407b538ac636c261a0587dc8a2e8c413b54",
}


def _digest(stream: BinaryIO) -> str:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _safe_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if not name or "\\" in name or ":" in name or path.is_absolute() or ".." in path.parts or path.as_posix() != name:
        raise ValueError("模型包包含非法路径")
    return path


def _inspect_prediction_package(
    archive: zipfile.ZipFile, names: list[str], manifest_name: str, manifest: dict[str, Any]
) -> dict[str, Any]:
    from stock_trading.research.config import L1_TUSHARE_DIRECTION_PREDICTION
    from stock_trading.state.deployment import _PREDICTION_DEPENDENCIES, _PREDICTION_FILES

    spec = L1_TUSHARE_DIRECTION_PREDICTION
    if set(manifest) != {
        "version", "modelId", "datasetId", "featureContract", "targetContract",
        "modelArtifactHash", "dependencies", "files",
    }:
        raise ValueError("预测模型包清单字段无效")
    if (manifest["modelId"] != spec.model_id or manifest["datasetId"] != spec.dataset_id
            or manifest["featureContract"] != spec.feature_contract
            or manifest["targetContract"] != spec.target_contract):
        raise ValueError("预测模型包合同不匹配")
    prefix = f"models/trained/{spec.model_id}/"
    if manifest_name != prefix + "deployment_manifest.json":
        raise ValueError("模型包目录与模型配置不一致")
    files = manifest["files"]
    dependencies = manifest["dependencies"]
    if not isinstance(files, dict) or set(files) != {prefix + name for name in _PREDICTION_FILES}:
        raise ValueError("预测模型包文件清单不完整")
    if set(names) != set(files) | {manifest_name}:
        raise ValueError("模型包文件与交付清单不一致")
    if (not isinstance(dependencies, dict) or set(dependencies) != set(_PREDICTION_DEPENDENCIES)
            or any(not isinstance(value, str) or not value for value in dependencies.values())):
        raise ValueError("预测模型运行依赖清单不完整")
    if (not isinstance(manifest["modelArtifactHash"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", manifest["modelArtifactHash"])):
        raise ValueError("预测模型制品哈希无效")
    for name, expected in files.items():
        _safe_name(name)
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("预测模型包文件哈希无效")
        with archive.open(name) as source:
            if _digest(source) != expected:
                raise ValueError("模型包文件哈希不一致")
    if files[prefix + "model.pkl"] != manifest["modelArtifactHash"]:
        raise ValueError("模型制品哈希与文件清单不一致")
    return manifest


def inspect_package(path: Path) -> dict[str, Any]:
    from stock_trading.research.config import resolve_model_spec

    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = [item.filename for item in entries]
        if len(names) != len(set(names)) or len(names) > 100_000:
            raise ValueError("模型包文件重复或数量过多")
        if sum(item.file_size for item in entries) > MAX_PACKAGE_BYTES:
            raise ValueError("模型包解压后不能超过 512 MiB")
        for item in entries:
            _safe_name(item.filename)
            if item.is_dir() or stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1:
                raise ValueError("模型包只允许未加密的普通文件")
        manifests = [name for name in names if name.endswith("/deployment_manifest.json")]
        if len(manifests) != 1 or archive.getinfo(manifests[0]).file_size > 2 * 1024 * 1024:
            raise ValueError("模型包必须包含唯一交付清单")
        manifest = json.loads(archive.read(manifests[0]))
        if isinstance(manifest, dict) and manifest.get("version") == "model-deployment-v4":
            return _inspect_prediction_package(archive, names, manifests[0], manifest)
        if not isinstance(manifest, dict) or manifest.get("version") not in {"model-deployment-v2", "model-deployment-v3"}:
            raise ValueError("不支持的模型包格式")
        spec = resolve_model_spec(manifest.get("modelId", ""))
        model_prefix = f"models/trained/{spec.model_id}/"
        if manifests[0] != model_prefix + "deployment_manifest.json":
            raise ValueError("模型包目录与模型配置不一致")
        hashes = manifest.get("files")
        if not isinstance(manifest.get("sourceFiles"), dict) or not manifest["sourceFiles"]:
            raise ValueError("模型包缺少源码版本清单")
        if not isinstance(manifest.get("dependencies"), dict) or not manifest["dependencies"]:
            raise ValueError("模型包缺少运行依赖清单")
        if not isinstance(hashes, dict) or set(names) != set(hashes) | {manifests[0]}:
            raise ValueError("模型包文件与交付清单不一致")
        model_files = {"model.pkl", "metrics.json", "model_manifest.json", "research_evaluation.json", "test_predictions.parquet"}
        for name, expected in hashes.items():
            relative = _safe_name(name)
            allowed = (name.startswith(model_prefix) and relative.name in model_files
                       and len(relative.parts) == 4)
            if not allowed or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise ValueError("交付清单包含非模型数据或无效哈希")
            with archive.open(name) as source:
                if _digest(source) != expected:
                    raise ValueError("模型包文件哈希不一致")
        return manifest


def _publish(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".publish-", dir=destination.parent) as temporary:
        pending = Path(temporary) / destination.name
        if source.is_dir():
            shutil.copytree(source, pending)
        else:
            shutil.copyfile(source, pending)
        pending.replace(destination)


def receive_package(home: Path, source: BinaryIO, length: int) -> dict[str, Any]:
    if length < 1 or length > MAX_PACKAGE_BYTES:
        raise ValueError("模型包必须介于 1 字节和 512 MiB 之间")
    staging_root = home / ".tmp"
    staging_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="package-upload-", dir=staging_root) as temporary:
        uploaded = Path(temporary) / "model.zip"
        remaining = length
        with uploaded.open("wb") as target:
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("模型包上传未完成")
                target.write(chunk)
                remaining -= len(chunk)
        manifest = inspect_package(uploaded)
        with uploaded.open("rb") as stream:
            package_id = _digest(stream)
        packages = home / "data/packages"
        packages.mkdir(parents=True, exist_ok=True)
        destination = packages / f"{package_id}.zip"
        if not destination.exists():
            _publish(uploaded, destination)
    return {"packageId": package_id, "modelId": manifest["modelId"],
            "modelArtifactHash": manifest["modelArtifactHash"]}


def export_package(config: AppConfig) -> dict[str, Any]:
    from stock_trading.state.deployment import build_deployment_package

    home = config.state_db_path.parents[2]
    temporary_root = home / ".tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    export_root = home / "data/exports"
    export_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="model-export-", dir=temporary_root) as temporary:
        data = Path(temporary) / "data"
        package = build_deployment_package(config, data)
        archive_path = export_root / f"{config.active_model_id}-{uuid4().hex}.zip"
        try:
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(data.rglob("*")):
                    if path.is_file():
                        archive.write(path, path.relative_to(data).as_posix())
            inspect_package(archive_path)
        except BaseException:
            archive_path.unlink(missing_ok=True)
            raise
    return {"artifactPath": str(archive_path), "modelId": config.active_model_id,
            "modelArtifactHash": package["manifest"]["modelArtifactHash"]}


def _import_prediction_package(config: AppConfig, archive_path: Path, package_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
    from stock_trading.research.config import L1_TUSHARE_DIRECTION_PREDICTION
    from stock_trading.state.deployment import _validate_prediction_contents
    from stock_trading.state.store import StateStore

    spec = L1_TUSHARE_DIRECTION_PREDICTION
    for name, expected in manifest["dependencies"].items():
        try:
            actual = version(name)
        except PackageNotFoundError:
            raise ValueError(f"缺少模型运行依赖：{name}") from None
        if actual != expected:
            raise ValueError(f"模型运行依赖版本不匹配：{name}")
    home = config.state_db_path.parents[2]
    release = home / "data/releases" / package_id
    temporary_root = home / ".tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    if not release.exists():
        with tempfile.TemporaryDirectory(prefix="model-import-", dir=temporary_root) as temporary:
            staging = Path(temporary) / "release"
            staging.mkdir()
            with zipfile.ZipFile(archive_path) as archive:
                for item in archive.infolist():
                    destination = staging.joinpath(*_safe_name(item.filename).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item) as source, destination.open("wb") as target:
                        shutil.copyfileobj(source, target)
            metrics = _validate_prediction_contents(staging / "models/trained" / spec.model_id, spec)
            if metrics["modelArtifactHash"] != manifest["modelArtifactHash"]:
                raise ValueError("预测模型制品哈希与清单不一致")
            _publish(staging, release)
    for name, expected in manifest["files"].items():
        with release.joinpath(*_safe_name(name).parts).open("rb") as stream:
            if _digest(stream) != expected:
                raise ValueError("已发布模型包文件哈希不一致")
    model_dir = release / "models/trained" / spec.model_id
    metrics = _validate_prediction_contents(model_dir, spec)
    if metrics["modelArtifactHash"] != manifest["modelArtifactHash"]:
        raise ValueError("预测模型制品哈希与清单不一致")
    state = StateStore(config.state_db_path)
    state.initialize()
    with state._connect() as connection:
        existing = connection.execute(
            "SELECT id, model_id, status, artifact_path FROM model_version WHERE artifact_hash = ?",
            (manifest["modelArtifactHash"],),
        ).fetchone()
        if existing is not None:
            if existing["model_id"] != spec.model_id:
                raise ValueError("相同模型哈希已登记为其他模型 ID")
            existing_path = Path(existing["artifact_path"]).resolve()
            if not existing_path.is_relative_to((home / "data").resolve()) or not existing_path.is_file():
                raise ValueError("已登记模型制品路径不可用，不能确认重复导入状态")
            with existing_path.open("rb") as source:
                if _digest(source) != manifest["modelArtifactHash"]:
                    raise ValueError("已登记模型制品哈希不匹配，不能确认重复导入状态")
            model_version_id = int(existing["id"])
            status = existing["status"]
        else:
            model_version_id = state._upsert_model(
                connection, model_dir, metrics, "READY", artifact_hash=manifest["modelArtifactHash"]
            )
            status = "READY"
    return {"modelId": spec.model_id, "modelVersionId": model_version_id,
            "modelArtifactHash": manifest["modelArtifactHash"], "packageId": package_id, "status": status}


def import_package(config: AppConfig, package_id: str) -> dict[str, Any]:
    from stock_trading.research.artifacts import validate_model_artifacts
    from stock_trading.research.config import expected_qlib_contract, resolve_model_spec, strategy_contract_hash
    from stock_trading.state.deployment import model_runtime_dependencies
    from stock_trading.state.store import StateStore

    if not re.fullmatch(r"[0-9a-f]{64}", package_id):
        raise ValueError("模型包 ID 无效")
    home = config.state_db_path.parents[2]
    archive_path = home / "data/packages" / f"{package_id}.zip"
    with archive_path.open("rb") as source:
        if _digest(source) != package_id:
            raise ValueError("模型包已变化，请重新上传")
    manifest = inspect_package(archive_path)
    if manifest["version"] == "model-deployment-v4":
        return _import_prediction_package(config, archive_path, package_id, manifest)
    spec = resolve_model_spec(manifest["modelId"])
    if (manifest.get("timeContractVersion") != TRADING_TIME_CONTRACT
            or manifest.get("strategyContractHash") != strategy_contract_hash(spec)
            or manifest.get("qlibContract") != expected_qlib_contract(spec)):
        raise ValueError("模型包与线上特征或交易合同不兼容")
    core_root = Path(__file__).resolve().parents[3]
    if manifest["version"] == "model-deployment-v3":
        if set(manifest["dependencies"]) != set(model_runtime_dependencies(spec)):
            raise ValueError("模型包运行依赖清单不完整或不匹配")
        source_paths = {"pyproject.toml"} | {
            path.relative_to(core_root).as_posix()
            for path in (core_root / "src/stock_trading").rglob("*.py")
        }
        if set(manifest["sourceFiles"]) != source_paths:
            raise ValueError("模型源码清单不完整或不匹配")
    for name, expected in manifest["dependencies"].items():
        try:
            actual = version("xgboost-cpu" if name == "xgboost" else name)
        except PackageNotFoundError:
            actual = "MISSING"
        if actual != expected or (manifest["version"] == "model-deployment-v3" and actual == "MISSING"):
            raise ValueError(f"模型运行依赖版本不匹配：{name}")
    for name, expected in manifest["sourceFiles"].items():
        relative = _safe_name(name)
        if name != "pyproject.toml" and not name.startswith("src/stock_trading/"):
            raise ValueError("模型源码清单无效")
        source_path = core_root.joinpath(*relative.parts)
        if manifest["version"] == "model-deployment-v3":
            content = source_path.read_bytes().replace(b"\r\n", b"\n")
            valid_hashes = {
                hashlib.sha256(content).hexdigest(),
                hashlib.sha256(content.replace(b"\n", b"\r\n")).hexdigest(),
            }
            if name == "src/stock_trading/runtime/packages.py":
                valid_hashes.update(_V3_LEGACY_IMPORTER_HASHES)
            if expected not in valid_hashes:
                raise ValueError("模型包与服务器核心版本不一致，请先更新对应核心镜像")
        else:
            with source_path.open("rb") as source:
                if _digest(source) != expected:
                    raise ValueError("模型包与服务器核心版本不一致，请先更新对应核心镜像")
    release = home / "data/releases" / package_id
    temporary_root = home / ".tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    if not release.exists():
        with tempfile.TemporaryDirectory(prefix="model-import-", dir=temporary_root) as temporary:
            staging = Path(temporary) / "release"
            staging.mkdir()
            with zipfile.ZipFile(archive_path) as archive:
                for item in archive.infolist():
                    destination = staging.joinpath(*_safe_name(item.filename).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item) as source, destination.open("wb") as target:
                        shutil.copyfileobj(source, target)
            validate_model_artifacts(staging / "models/trained" / spec.model_id, spec)
            _publish(staging, release)
    model_dir = release / "models/trained" / spec.model_id
    for name, expected in manifest["files"].items():
        with release.joinpath(*_safe_name(name).parts).open("rb") as stream:
            if _digest(stream) != expected:
                raise ValueError("已发布模型包文件哈希不一致")
    validate_model_artifacts(model_dir, spec)
    model_path = model_dir / "model.pkl"
    with model_path.open("rb") as stream:
        if _digest(stream) != manifest["modelArtifactHash"]:
            raise ValueError("模型版本内容已变化")
    metrics = json.loads((model_dir / "metrics.json").read_text(encoding="utf-8"))
    metrics["researchEvidenceStatus"] = manifest.get("researchEvidenceStatus", "UNKNOWN")
    state = StateStore(config.state_db_path)
    state.initialize()
    with state._connect() as connection:
        existing = connection.execute(
            "SELECT id, model_id, status FROM model_version WHERE artifact_hash = ?",
            (manifest["modelArtifactHash"],),
        ).fetchone()
        if existing is not None:
            if existing["model_id"] != spec.model_id:
                raise ValueError("相同模型哈希已登记为其他模型 ID")
            model_version_id = int(existing["id"])
            status = existing["status"]
        else:
            model_version_id = state._upsert_model(connection, model_dir, metrics, "READY", artifact_hash=manifest["modelArtifactHash"])
            status = "READY"
    return {"modelId": spec.model_id, "modelVersionId": model_version_id,
            "modelArtifactHash": manifest["modelArtifactHash"], "packageId": package_id,
            "status": status}

# AI_GENERATE_END---2 -------
