# AI_GENERATE_START--

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import tempfile
import zipfile
from importlib.metadata import version
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO
from uuid import uuid4

from stock_trading.config import AppConfig, TRADING_TIME_CONTRACT

MAX_PACKAGE_BYTES = 512 * 1024 * 1024


def _digest(stream: BinaryIO) -> str:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _safe_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if not name or "\\" in name or ":" in name or path.is_absolute() or ".." in path.parts or path.as_posix() != name:
        raise ValueError("模型包包含非法路径")
    return path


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
        if not isinstance(manifest, dict) or manifest.get("version") != "model-deployment-v1":
            raise ValueError("不支持的模型包格式")
        spec = resolve_model_spec(manifest.get("modelId", ""))
        model_prefix = f"models/trained/{spec.model_id}/"
        prepared_prefix = f"models/prepared/{spec.dataset_id}/"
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
            allowed = allowed or (name.startswith(prepared_prefix) and
                                  (name.endswith((".bin", ".txt")) or relative.name == ".contract-version"))
            allowed = allowed or (name.startswith(("market/raw/", "market/derived/")) and name.endswith(".parquet"))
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


def import_package(config: AppConfig, package_id: str) -> dict[str, Any]:
    from stock_trading.performance import RESEARCH_STANDARD_VERSION
    from stock_trading.research.artifacts import validate_model_artifacts
    from stock_trading.research.config import expected_qlib_contract, resolve_model_spec, strategy_contract_hash
    from stock_trading.runtime.jobs import JobStore, now
    from stock_trading.state.store import StateStore

    if not re.fullmatch(r"[0-9a-f]{64}", package_id):
        raise ValueError("模型包 ID 无效")
    home = config.state_db_path.parents[2]
    archive_path = home / "data/packages" / f"{package_id}.zip"
    with archive_path.open("rb") as source:
        if _digest(source) != package_id:
            raise ValueError("模型包已变化，请重新上传")
    manifest = inspect_package(archive_path)
    spec = resolve_model_spec(manifest["modelId"])
    if (manifest.get("timeContractVersion") != TRADING_TIME_CONTRACT
            or manifest.get("strategyContractHash") != strategy_contract_hash(spec)
            or manifest.get("qlibContract") != expected_qlib_contract(spec)
            or manifest.get("researchStandardVersion") != RESEARCH_STANDARD_VERSION):
        raise ValueError("模型包与线上特征、交易或研究合同不兼容")
    for name, expected in manifest.get("dependencies", {}).items():
        if version(name) != expected:
            raise ValueError(f"模型运行依赖版本不匹配：{name}")
    core_root = Path(__file__).resolve().parents[3]
    for name, expected in manifest.get("sourceFiles", {}).items():
        relative = _safe_name(name)
        if name != "pyproject.toml" and not name.startswith("src/stock_trading/"):
            raise ValueError("模型源码清单无效")
        with core_root.joinpath(*relative.parts).open("rb") as source:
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
    model_path = model_dir / "model.pkl"
    with model_path.open("rb") as stream:
        if _digest(stream) != manifest["modelArtifactHash"]:
            raise ValueError("模型版本内容已变化")
    # 线上已有行情保持权威，交付上下文只补齐缺失文件.
    for path in (release / "market").rglob("*.parquet"):
        target = config.market_dir / path.relative_to(release / "market")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    state = StateStore(config.state_db_path)
    imported = state.import_model_artifacts(model_dir)
    jobs = JobStore(home)
    with jobs.connect() as connection:
        connection.execute("""INSERT INTO runtime_model(singleton, model_id, release_root, artifact_hash, activated_at)
            VALUES(1,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET model_id=excluded.model_id,
            release_root=excluded.release_root, artifact_hash=excluded.artifact_hash, activated_at=excluded.activated_at""",
            (spec.model_id, str(release), manifest["modelArtifactHash"], now()))
    completed = state.complete_training_requests(spec.model_id, int(imported["modelVersionId"]))
    return {"modelId": spec.model_id, "modelVersionId": imported["modelVersionId"],
            "modelArtifactHash": manifest["modelArtifactHash"], "packageId": package_id,
            "completedTrainingRequests": completed, "requiresFreshRanking": True}

# AI_GENERATE_END--
