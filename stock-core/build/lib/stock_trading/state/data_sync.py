# AI_GENERATE_START-------------- -------------------------

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from time import sleep
from typing import Iterator
from uuid import uuid4

from stock_trading.config import AppConfig
from stock_trading.state.deployment import build_deployment_package
from stock_trading.utils.logging_utils import set_log_context, should_log_progress

LOGGER = logging.getLogger(__name__)
REMOTE_DATA_ROOT = "stock-trading/data"
SERVER_ENV_NAMES = ("SERVER_IP", "SERVER_USER", "SERVER_PASS")
ARCHIVE_CACHE_DIRECTORY = ".sync-cache"
ARCHIVE_CACHE_KEEP = 2
SYNC_SCOPES = ("deployment", "market", "research", "prepared", "model", "backtest", "state")
DEFAULT_PULL_SCOPES = ("market", "prepared", "model", "backtest", "state")
DEFAULT_PUSH_SCOPES = ("deployment",)
DIRECTORY_SCOPES = {
    "market": ("market",),
    "research": (
        "market/raw/daily",
        "market/derived/basic",
        "market/derived/factor",
        "market/derived/minute5_summary",
    ),
    "prepared": ("models/prepared",),
    "model": ("models/trained",),
    "backtest": ("models/backtests",),
}


def _local_manifest(root: Path, scope: str) -> dict[str, int]:
    if scope == "state":
        path = root / "state" / "trading.db"
        return {"trading.db": path.stat().st_size} if path.is_file() else {}
    result: dict[str, int] = {}
    for directory in DIRECTORY_SCOPES[scope]:
        base = root / directory
        if not base.is_dir():
            continue
        result.update(
            {
                f"{directory}/{path.relative_to(base).as_posix()}": path.stat().st_size
                for path in base.rglob("*")
                if path.is_file()
            }
        )
    return result


def _remote_manifest(
    server: str, password: str, scope: str
) -> dict[str, int]:
    if scope == "state":
        directories = ("state",)
        file_filter = "-name 'trading.db'"
    else:
        directories = DIRECTORY_SCOPES[scope]
        file_filter = ""
    result: dict[str, int] = {}
    for directory in directories:
        remote = f"{REMOTE_DATA_ROOT}/{directory}"
        completed = _run_command(
            "ssh",
            *_ssh_options(),
            server,
            (
                f"if [ -d '{remote}' ]; then "
                f"find '{remote}' -type f {file_filter} -printf '%P\\t%s\\n'; "
                "fi"
            ),
            password=password,
        )
        for line in completed.stdout.splitlines():
            relative, size = line.rsplit("\t", maxsplit=1)
            key = relative if scope == "state" else f"{directory}/{relative}"
            result[key] = int(size)
    return result


def sync_data(
    config: AppConfig,
    pull: bool,
    push: bool,
    force: bool = False,
    scope: str | None = None,
) -> dict[str, object]:
    """按固定顺序同步数据；单个范围失败不阻断后续范围。"""
    if pull == push:
        raise ValueError("必须且只能指定拉取或推送")
    if force and not push:
        raise ValueError("--force 仅用于推送")
    if scope is not None and scope not in SYNC_SCOPES:
        raise ValueError(f"不支持的同步范围：{scope}")
    if push and scope == "state" and not force:
        raise ValueError("推送 state 必须显式指定 --force")
    if force and scope != "state":
        raise ValueError("覆盖 state 必须同时显式指定 --scope state 和 --force")
    if pull and scope == "deployment":
        raise ValueError("deployment 仅用于推送激活模型")
    server, password = _server_credentials()
    local_data_root = config.market_dir.parent
    direction = "pull" if pull else "push"
    scopes = (scope,) if scope is not None else (
        DEFAULT_PULL_SCOPES
        if pull
        else DEFAULT_PUSH_SCOPES
    )
    operations: list[dict[str, object]] = []
    errors: dict[str, str] = {}
    total_scopes = len(scopes)
    scope_names = {
        "deployment": "deployment",
        "market": "market",
        "research": "research",
        "prepared": "prepared",
        "model": "model",
        "backtest": "backtest",
        "state": "state",
    }
    for index, scope in enumerate(scopes, start=1):
        set_log_context(step=f"{index}/{total_scopes} {scope_names[scope]}")
        try:
            LOGGER.info("%s 数据同步检查开始：范围=%s", direction, scope)
            if scope == "deployment":
                detail = _push_deployment(config, server, password)
                operations.append(
                    {"direction": direction, "scope": scope, "status": "SUCCESS"} | detail
                )
                continue
            local = _local_manifest(local_data_root, scope)
            remote = _remote_manifest(server, password, scope)
            # Size-only manifests cannot prove equal content for directory uploads.
            if local == remote and not (push and scope != "state"):
                operations.append(
                    {"direction": direction, "scope": scope, "status": "SKIPPED"}
                )
                LOGGER.info("%s 数据无变化，已跳过：范围=%s", direction, scope)
                continue
            if pull:
                detail = _pull_scope(config, scope, server, password)
            else:
                detail = _push_scope(config, scope, server, password, force)
            operations.append(
                {"direction": direction, "scope": scope, "status": "SUCCESS"}
                | detail
            )
        except Exception as error:
            errors[scope] = str(error)
            operations.append(
                {
                    "direction": direction,
                    "scope": scope,
                    "status": "FAILED",
                    "error": str(error),
                }
            )
            LOGGER.error("%s 数据同步失败：范围=%s；原因=%s", direction, scope, error)
    return {
        "status": "PARTIAL" if errors else "SUCCESS",
        "operations": operations,
        "errors": errors,
    }


def _pull_scope(
    config: AppConfig,
    scope: str,
    server: str,
    password: str,
) -> dict[str, object]:
    if scope == "state":
        return _pull_state(config, server, password)
    local_data_root = config.market_dir.parent
    files = 0
    reused_archives = 0
    reused_downloads = 0
    for directory in DIRECTORY_SCOPES[scope]:
        LOGGER.info("%s 数据正在拉取：目录=%s", scope, directory)
        detail = _pull_directory_atomic(
            local_data_root, directory, server, password
        )
        files += int(detail["files"])
        reused_archives += int(bool(detail["remoteArchiveReused"]))
        reused_downloads += int(bool(detail["localArchiveReused"]))
        LOGGER.info("%s 数据拉取完成：目录=%s", scope, directory)
    return {
        "files": files,
        "reusedArchives": reused_archives,
        "reusedDownloads": reused_downloads,
    }


def _push_deployment(
    config: AppConfig, server: str, password: str,
) -> dict[str, object]:
    temporary_root = config.market_dir.parent.parent / ".tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="model-deployment-", dir=temporary_root) as temporary:
        staging = Path(temporary) / "data"
        package = build_deployment_package(config, staging)
        files = 0
        backups: list[str] = []
        reused_archives = 0
        reused_transfers = 0
        directories = package["directories"]
        # 模型最后发布，避免上传上下文中途失败时提前启用新模型。
        for directory in directories[1:] + directories[:1]:
            detail = _push_directory_archive(staging, directory, server, password)
            files += int(detail["files"])
            reused_archives += int(bool(detail["localArchiveReused"]))
            reused_transfers += int(bool(detail["remoteArchiveReused"]))
            if detail["backup"]:
                backups.append(str(detail["backup"]))
        return {
            "files": files,
            "backups": backups,
            "reusedArchives": reused_archives,
            "reusedTransfers": reused_transfers,
            "deployment": package["manifest"],
        }


def _push_scope(
    config: AppConfig,
    scope: str,
    server: str,
    password: str,
    force: bool,
) -> dict[str, object]:
    if scope == "state":
        if not force:
            raise ValueError("推送 state 必须显式指定 --force")
        LOGGER.warning(
            "警告：正在强制推送 state，服务器 SQLite 状态库将被本地一致快照覆盖"
        )
        return _push_state(config, server, password)
    local_data_root = config.market_dir.parent
    files = 0
    backups: list[str] = []
    reused_archives = 0
    reused_transfers = 0
    for directory in DIRECTORY_SCOPES[scope]:
        source = local_data_root / directory
        if not source.is_dir():
            raise ValueError(f"本地同步目录不存在：{source}")
        LOGGER.info("%s 数据正在推送：目录=%s", scope, directory)
        detail = _push_directory_archive(local_data_root, directory, server, password)
        files += int(detail["files"])
        reused_archives += int(bool(detail["localArchiveReused"]))
        reused_transfers += int(bool(detail["remoteArchiveReused"]))
        if detail["backup"]:
            backups.append(str(detail["backup"]))
        LOGGER.info("%s 数据推送完成：目录=%s；文件数=%d", scope, directory, files)
    return {
        "files": files,
        "backups": backups,
        "reusedArchives": reused_archives,
        "reusedTransfers": reused_transfers,
    }


def _pull_directory_atomic(
    local_data_root: Path,
    directory: str,
    server: str,
    password: str,
) -> dict[str, object]:
    transfer_id = uuid4().hex
    directory_key = directory.replace("/", "-")
    temporary_root = local_data_root / f".{directory_key}.sync-{transfer_id}"
    downloaded = temporary_root / Path(directory).name
    target = local_data_root / directory
    backup = local_data_root / f".{directory_key}.previous-{transfer_id}"
    remote_parent = Path(REMOTE_DATA_ROOT, directory).parent.as_posix()
    directory_name = Path(directory).name
    local_data_root.mkdir(parents=True, exist_ok=True)
    temporary_root.mkdir()
    try:
        remote = _run_command(
            "ssh",
            *_ssh_options(),
            server,
            (
                "set -e; "
                f"test -d '{REMOTE_DATA_ROOT}/{directory}'; "
                f"cache_dir='{REMOTE_DATA_ROOT}/{ARCHIVE_CACHE_DIRECTORY}/{directory_key}'; "
                "mkdir -p \"$cache_dir\"; "
                f"version=$(find '{REMOTE_DATA_ROOT}/{directory}' -type f "
                "-printf '%P\\t%s\\t%T@\\n' | LC_ALL=C sort | sha256sum | cut -d' ' -f1); "
                "archive=\"$cache_dir/$version.tar.gz\"; reused=1; "
                "if [ ! -s \"$archive\" ] || ! gzip -t \"$archive\"; then "
                f"temporary=\"$cache_dir/.$version.{transfer_id}.tmp\"; "
                "trap 'rm -f \"$temporary\"' EXIT; "
                f"tar -cf - -C '{remote_parent}' '{directory_name}' "
                "| gzip -1 > \"$temporary\"; "
                "mv \"$temporary\" \"$archive\"; trap - EXIT; reused=0; fi; "
                f"count=$(find '{REMOTE_DATA_ROOT}/{directory}' -type f | wc -l); "
                "size=$(stat -c %s \"$archive\"); "
                "digest=$(sha256sum \"$archive\" | cut -d' ' -f1); "
                "touch \"$archive\"; "
                "ls -1t \"$cache_dir\"/*.tar.gz 2>/dev/null | "
                f"tail -n +{ARCHIVE_CACHE_KEEP + 1} | xargs -r rm -f; "
                "printf '%s\\t%s\\t%s\\t%s\\t%s\\n' "
                "\"$count\" \"$size\" \"$version\" \"$digest\" \"$reused\""
            ),
            password=password,
        )
        remote_count_text, remote_size_text, version, remote_digest, remote_reused_text = (
            remote.stdout.strip().split("\t", maxsplit=4)
        )
        remote_count = int(remote_count_text)
        remote_size = int(remote_size_text)
        if not re.fullmatch(r"[0-9a-f]{64}", version):
            raise RuntimeError(f"服务器同步归档版本无效：目录={directory}")
        if not re.fullmatch(r"[0-9a-f]{64}", remote_digest):
            raise RuntimeError(f"服务器同步归档摘要无效：目录={directory}")
        remote_archive = (
            f"{REMOTE_DATA_ROOT}/{ARCHIVE_CACHE_DIRECTORY}/"
            f"{directory_key}/{version}.tar.gz"
        )
        cache_dir = _local_archive_cache_dir(local_data_root, directory)
        cache_dir.mkdir(parents=True, exist_ok=True)
        local_archive = cache_dir / f"{version}.tar.gz"
        local_reused = (
            local_archive.is_file()
            and local_archive.stat().st_size == remote_size
            and _file_digest(local_archive) == remote_digest
        )
        if not local_reused:
            temporary_archive = cache_dir / f".{version}.{transfer_id}.tmp"
            try:
                _run_command(
                    "scp",
                    *_ssh_options(),
                    f"{server}:{remote_archive}",
                    str(temporary_archive),
                    password=password,
                    show_progress=True,
                )
                if (
                    not temporary_archive.is_file()
                    or temporary_archive.stat().st_size != remote_size
                    or _file_digest(temporary_archive) != remote_digest
                ):
                    raise RuntimeError(
                        f"服务器同步归档大小不一致：目录={directory}"
                    )
                temporary_archive.replace(local_archive)
            finally:
                temporary_archive.unlink(missing_ok=True)
        os.utime(local_archive, None)
        _prune_local_archive_cache(cache_dir)
        if not local_archive.is_file() or local_archive.stat().st_size != remote_size:
            raise RuntimeError(
                f"服务器同步归档大小不一致：目录={directory}"
            )
        with tarfile.open(local_archive, "r:gz") as stream:
            extraction_root = temporary_root.resolve()
            for member in stream.getmembers():
                if not (member.isdir() or member.isfile()):
                    raise RuntimeError(
                        f"服务器同步归档包含不支持的成员：{member.name}"
                    )
                member_path = (temporary_root / member.name).resolve()
                if (
                    not member_path.is_relative_to(extraction_root)
                    or Path(member.name).parts[:1] != (directory_name,)
                ):
                    raise RuntimeError(
                        f"服务器同步归档包含非法路径：{member.name}"
                    )
            stream.extractall(temporary_root)
        if not downloaded.is_dir():
            raise RuntimeError(f"服务器同步目录无效：{directory}")
        file_count = sum(path.is_file() for path in downloaded.rglob("*"))
        if file_count != remote_count:
            raise RuntimeError(
                f"服务器同步文件数不一致：目录={directory}；"
                f"服务器={remote_count}；本地={file_count}"
            )
        if target.exists():
            target.replace(backup)
        try:
            downloaded.replace(target)
        except Exception:
            if backup.exists() and not target.exists():
                backup.replace(target)
            raise
        shutil.rmtree(backup, ignore_errors=True)
        return {
            "files": file_count,
            "archiveVersion": version,
            "remoteArchiveReused": remote_reused_text == "1",
            "localArchiveReused": local_reused,
        }
    finally:
        shutil.rmtree(temporary_root, ignore_errors=True)


def _pull_state(config: AppConfig, server: str, password: str) -> dict[str, str]:
    target = config.state_db_path
    target.parent.mkdir(parents=True, exist_ok=True)
    _ensure_file_not_in_use(target)
    temporary = target.with_name(f".{target.name}.sync-{uuid4().hex}")
    backup = target.with_name(f".{target.name}.previous-{uuid4().hex}")
    LOGGER.info("state 数据正在拉取：数据库=trading.db")
    try:
        _run_command(
            "scp",
            *_ssh_options(),
            f"{server}:{REMOTE_DATA_ROOT}/state/trading.db",
            str(temporary),
            password=password,
            show_progress=True,
        )
        if not temporary.is_file() or temporary.stat().st_size <= 0:
            raise RuntimeError("服务器 state 数据库为空或不存在")
        if target.exists():
            target.replace(backup)
        try:
            temporary.replace(target)
        except Exception:
            if backup.exists() and not target.exists():
                backup.replace(target)
            raise
        backup.unlink(missing_ok=True)
    finally:
        temporary.unlink(missing_ok=True)
    LOGGER.info("state 数据拉取完成：数据库=%s", target)
    return {
        "direction": "pull",
        "scope": "state",
        "database": str(target),
    }


def _push_state(
    config: AppConfig,
    server: str,
    password: str,
) -> dict[str, str]:
    source = config.state_db_path
    if not source.is_file():
        raise ValueError(f"本地状态库不存在：{source}")
    transfer_id = uuid4().hex
    remote_temporary = f"/tmp/stock-sync-state-{transfer_id}.db"
    target = f"{REMOTE_DATA_ROOT}/state/trading.db"
    backup = f"{REMOTE_DATA_ROOT}/state/.trading.db.previous-{transfer_id}"
    descriptor, snapshot_name = tempfile.mkstemp(
        prefix="stock-sync-state-",
        suffix=".db",
    )
    os.close(descriptor)
    snapshot = Path(snapshot_name)
    try:
        _create_sqlite_snapshot(source, snapshot)
        snapshot_size = snapshot.stat().st_size
        LOGGER.info(
            "state 一致快照生成完成：数据库=trading.db；大小=%d",
            snapshot_size,
        )
        _run_command(
            "scp",
            *_ssh_options(),
            str(snapshot),
            f"{server}:{remote_temporary}",
            password=password,
            show_progress=True,
        )
        LOGGER.info("state 快照上传完成：服务器正在校验并切换数据库")
        try:
            remote = _run_command(
                "ssh",
                *_ssh_options(),
                server,
                (
                    "set -e; "
                    f"mkdir -p '{REMOTE_DATA_ROOT}/state'; "
                    f"test -s '{remote_temporary}'; "
                    f"test \"$(stat -c %s '{remote_temporary}')\" -eq '{snapshot_size}'; "
                    f"rm -f '{backup}'; "
                    f"if [ -f '{target}' ]; then mv '{target}' '{backup}'; fi; "
                    f"if mv '{remote_temporary}' '{target}'; then "
                    f"chmod 600 '{target}'; rm -f '{backup}'; "
                    "else status=$?; "
                    f"if [ -f '{backup}' ]; then mv '{backup}' '{target}'; fi; "
                    "exit $status; fi; "
                    f"stat -c %s '{target}'"
                ),
                password=password,
            )
        except Exception:
            _run_command(
                "ssh",
                *_ssh_options(),
                server,
                f"rm -f '{remote_temporary}'",
                check=False,
                password=password,
            )
            raise
    finally:
        _remove_temporary_file(snapshot)
    remote_size = int(remote.stdout.strip())
    if remote_size != snapshot_size:
        raise RuntimeError(
            "远端 state 数据库大小不一致："
            f"本地快照={snapshot_size}；远端={remote_size}"
        )
    LOGGER.info(
        "服务器 state 数据库校验与切换完成：大小=%d",
        remote_size,
    )
    return {
        "direction": "push",
        "scope": "state",
        "database": "trading.db",
        "bytes": str(remote_size),
    }


def _remove_temporary_file(path: Path) -> None:
    for attempt in range(3):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError:
            if attempt == 2:
                LOGGER.warning("本地临时快照清理失败：%s", path)
                return
            sleep(0.2)


def _create_sqlite_snapshot(source: Path, target: Path) -> None:
    LOGGER.info("state 一致快照开始：数据库=trading.db")
    last_progress = -1

    def report_progress(status: int, remaining: int, total: int) -> None:
        nonlocal last_progress
        if total <= 0:
            return
        progress = int((total - remaining) * 100 / total)
        bucket = progress // 10
        if bucket > last_progress:
            last_progress = bucket
            LOGGER.info("state 一致快照进度：%d%%", min(progress, 100))

    source_uri = source.resolve().as_uri() + "?mode=ro"
    with closing(
        sqlite3.connect(source_uri, uri=True, timeout=30)
    ) as source_db:
        with closing(sqlite3.connect(target)) as target_db:
            source_db.backup(
                target_db,
                pages=2048,
                progress=report_progress,
                sleep=0.05,
            )
            check = target_db.execute("PRAGMA quick_check").fetchone()
    if check is None or check[0] != "ok":
        raise RuntimeError(
            f"本地 state 一致快照校验失败：{check[0] if check else '无结果'}"
        )


def _directory_publish_command(
    directory: str,
    transfer_id: str,
    file_count: int,
    digest: str,
    archive_version: str,
) -> str:
    """Verify the uploaded archive and replace under the shared lock; retain rollback data."""
    if directory not in {
        "market",
        "prepared",
        "models",
        "models/trained",
        "backtests",
        "models/prepared",
        "models/backtests",
        "market/raw/daily",
        "market/derived/basic",
        "market/derived/factor",
        "market/derived/minute5_summary",
    }:
        raise ValueError("无效的推送目录")
    if not re.fullmatch(r"[0-9a-f]{32}", transfer_id):
        raise ValueError("无效的传输标识")
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or file_count < 1:
        raise ValueError("无效的归档校验信息")
    if not re.fullmatch(r"[0-9a-f]{64}", archive_version):
        raise ValueError("无效的归档版本")
    directory_name = Path(directory).name
    directory_key = directory.replace("/", "-")
    archive = (
        f"{REMOTE_DATA_ROOT}/{ARCHIVE_CACHE_DIRECTORY}/"
        f"{directory_key}/{archive_version}.tar.gz"
    )
    directory_parent = Path(directory).parent.as_posix()
    staging = f"{REMOTE_DATA_ROOT}/.{directory_name}.sync-{transfer_id}"
    backup = f"{REMOTE_DATA_ROOT}/.{directory_name}.previous-{transfer_id}"
    target = f"{REMOTE_DATA_ROOT}/{directory}"
    target_parent = REMOTE_DATA_ROOT if directory_parent == "." else f"{REMOTE_DATA_ROOT}/{directory_parent}"
    return (
        "set -e; "
        f"test -d '{REMOTE_DATA_ROOT}/state'; "
        f"exec 9>'{REMOTE_DATA_ROOT}/state/scheduler.lock'; "
        "flock -n 9 || { echo '调度任务正在运行，未切换数据' >&2; exit 75; }; "
        f"printf '%s  %s\n' '{digest}' '{archive}' | sha256sum -c - >&2; "
        f"test ! -e '{staging}'; test ! -e '{backup}'; "
        f"mkdir -p '{staging}'; tar -xzf '{archive}' -C '{staging}'; "
        f"test -d '{staging}/{directory_name}'; "
        f"count=$(find '{staging}/{directory_name}' -type f | wc -l); "
        f"test \"$count\" -eq '{file_count}'; "
        "restore_on_exit() { status=$?; "
        f"if [ -d '{backup}' ] && [ ! -e '{target}' ]; then mv '{backup}' '{target}'; fi; "
        "exit \"$status\"; }; trap restore_on_exit EXIT; "
        "saved=''; "
        f"mkdir -p '{target_parent}'; "
        f"if [ -d '{target}' ]; then mv '{target}' '{backup}'; saved='{backup}'; fi; "
        f"if mv '{staging}/{directory_name}' '{target}'; then "
        "printf '%s\t%s\n' \"$count\" \"$saved\"; "
        "else status=$?; "
        f"if [ -d '{backup}' ] && [ ! -e '{target}' ]; then mv '{backup}' '{target}'; fi; "
        "exit $status; fi; trap - EXIT"
    )


def _push_directory_archive(
    local_data_root: Path,
    directory: str,
    server: str,
    password: str,
) -> dict[str, object]:
    transfer_id = uuid4().hex
    archive, file_count, version, digest, local_reused = _cached_push_archive(
        local_data_root, directory
    )
    directory_key = directory.replace("/", "-")
    remote_cache_dir = (
        f"{REMOTE_DATA_ROOT}/{ARCHIVE_CACHE_DIRECTORY}/{directory_key}"
    )
    remote_archive = f"{remote_cache_dir}/{version}.tar.gz"
    remote_temporary = f"/tmp/stock-sync-{transfer_id}.tar.gz"
    remote_cache = _run_command(
        "ssh",
        *_ssh_options(),
        server,
        (
            f"if [ -s '{remote_archive}' ] && "
            f"printf '%s  %s\\n' '{digest}' '{remote_archive}' | "
            "sha256sum -c - >/dev/null 2>&1; then printf '1\\n'; "
            "else printf '0\\n'; fi"
        ),
        password=password,
    )
    remote_reused = remote_cache.stdout.strip() == "1"
    if not remote_reused:
        try:
            _run_command(
                "scp",
                *_ssh_options(),
                str(archive),
                f"{server}:{remote_temporary}",
                password=password,
                show_progress=True,
            )
            _run_command(
                "ssh",
                *_ssh_options(),
                server,
                (
                    "set -e; "
                    f"mkdir -p '{remote_cache_dir}'; "
                    f"printf '%s  %s\\n' '{digest}' '{remote_temporary}' | "
                    "sha256sum -c - >&2; "
                    f"mv '{remote_temporary}' '{remote_archive}'; "
                    f"touch '{remote_archive}'; "
                    f"ls -1t '{remote_cache_dir}'/*.tar.gz 2>/dev/null | "
                    f"tail -n +{ARCHIVE_CACHE_KEEP + 1} | xargs -r rm -f"
                ),
                password=password,
            )
        except Exception:
            _run_command(
                "ssh",
                *_ssh_options(),
                server,
                f"rm -f '{remote_temporary}'",
                check=False,
                password=password,
            )
            raise
    # An uncertain publish result must not trigger a second replacement.
    remote = _run_command(
        "ssh",
        *_ssh_options(),
        server,
        _directory_publish_command(
            directory, transfer_id, file_count, digest, version
        ),
        password=password,
    )
    fields = remote.stdout.strip().split("\t", maxsplit=1)
    remote_count = int(fields[0])
    backup = fields[1] if len(fields) == 2 else ""
    if remote_count != file_count:
        raise RuntimeError(f"远端同步文件数不一致：目录={directory}；本地={file_count}；远端={remote_count}")
    LOGGER.info(
        "服务器目录校验与切换完成：目录=%s；保留备份=%s；归档版本=%s；"
        "本地复用=%s；远端复用=%s",
        directory,
        backup or "无原目录",
        version,
        local_reused,
        remote_reused,
    )
    return {
        "files": file_count,
        "backup": backup,
        "archiveVersion": version,
        "localArchiveReused": local_reused,
        "remoteArchiveReused": remote_reused,
    }


def _create_push_archive(
    source: Path, archive: Path, files: list[Path]
) -> None:
    total = len(files)
    LOGGER.info("同步归档开始：目录=%s；文件数=%d", source.name, total)
    with tarfile.open(archive, "w:gz", compresslevel=1) as stream:
        for index, path in enumerate(files, start=1):
            stream.add(path, arcname=(Path(source.name) / path.relative_to(source)))
            if should_log_progress(index, total):
                LOGGER.info(
                    "同步归档进度：目录=%s；文件=%d/%d；进度=%.1f%%",
                    source.name,
                    index,
                    total,
                    index / total * 100,
                )


def _cached_push_archive(
    local_data_root: Path, directory: str
) -> tuple[Path, int, str, str, bool]:
    source = local_data_root / directory
    files = _push_files(source)
    if not files:
        raise ValueError(f"本地同步目录没有文件：{source}")
    version = _directory_version(source, files)
    cache_dir = _local_archive_cache_dir(local_data_root, directory)
    cache_dir.mkdir(parents=True, exist_ok=True)
    archive = cache_dir / f"{version}.tar.gz"
    digest_path = cache_dir / f"{version}.sha256"
    try:
        cached_digest = digest_path.read_text(encoding="ascii").strip()
    except OSError:
        cached_digest = ""
    reused = (
        archive.is_file()
        and archive.stat().st_size > 0
        and re.fullmatch(r"[0-9a-f]{64}", cached_digest) is not None
        and _file_digest(archive) == cached_digest
    )
    if not reused:
        archive.unlink(missing_ok=True)
        digest_path.unlink(missing_ok=True)
        temporary = cache_dir / f".{version}.{uuid4().hex}.tmp"
        try:
            _create_push_archive(source, temporary, files)
            if _directory_version(source, files) != version:
                raise RuntimeError(
                    f"同步归档期间目录发生变化：{directory}"
                )
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
    digest = cached_digest if reused else _file_digest(archive)
    if not reused:
        digest_path.write_text(digest, encoding="ascii")
    os.utime(archive, None)
    os.utime(digest_path, None)
    _prune_local_archive_cache(cache_dir)
    LOGGER.info(
        "同步归档就绪：目录=%s；文件数=%d；大小=%d；版本=%s；复用=%s",
        directory,
        len(files),
        archive.stat().st_size,
        version,
        reused,
    )
    return archive, len(files), version, digest, reused


def _directory_version(source: Path, files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in files:
        stat = path.stat()
        record = (
            f"{path.relative_to(source).as_posix()}\t"
            f"{stat.st_size}\t{stat.st_mtime_ns}\n"
        )
        digest.update(record.encode("utf-8"))
    return digest.hexdigest()


def _file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _local_archive_cache_dir(local_data_root: Path, directory: str) -> Path:
    return (
        local_data_root
        / ARCHIVE_CACHE_DIRECTORY
        / directory.replace("/", "-")
    )


def _prune_local_archive_cache(cache_dir: Path) -> None:
    archives = sorted(
        cache_dir.glob("*.tar.gz"),
        key=lambda path: path.stat().st_mtime_ns,
        reverse=True,
    )
    for archive in archives[ARCHIVE_CACHE_KEEP:]:
        archive.unlink(missing_ok=True)
        archive.with_suffix("").with_suffix(".sha256").unlink(missing_ok=True)


def _push_files(source: Path) -> list[Path]:
    files: list[Path] = []
    LOGGER.info("同步文件扫描开始：目录=%s", source.name)
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        files.append(path)
        if len(files) % 20_000 == 0:
            LOGGER.info(
                "同步文件扫描进度：目录=%s；已发现文件=%d",
                source.name,
                len(files),
            )
    LOGGER.info(
        "同步文件扫描完成：目录=%s；文件数=%d",
        source.name,
        len(files),
    )
    return sorted(files)


def _ensure_file_not_in_use(path: Path) -> None:
    if os.name != "nt" or not path.is_file():
        return

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    handle = create_file(str(path), 0xC0000000, 0, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        error_code = ctypes.get_last_error()
        if error_code in {32, 33}:
            raise ValueError(
                f"本地文件被占用，请关闭相关资源后重试：{path}"
            )
        raise ctypes.WinError(error_code)
    close_handle(handle)


def _server_credentials() -> tuple[str, str]:
    values = {name: os.getenv(name, "").strip() for name in SERVER_ENV_NAMES}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ValueError(f"缺少服务器环境变量：{','.join(missing)}")
    server_ip = values["SERVER_IP"]
    server_user = values["SERVER_USER"]
    if not re.fullmatch(r"[A-Za-z0-9._:-]+", server_ip):
        raise ValueError("SERVER_IP 格式无效")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", server_user):
        raise ValueError("SERVER_USER 格式无效")
    return f"{server_user}@{server_ip}", values["SERVER_PASS"]


def _ssh_options() -> tuple[str, ...]:
    return (
        "-o",
        "BatchMode=no",
        "-o",
        "StrictHostKeyChecking=accept-new",
    )


@contextmanager
def _askpass_environment(password: str) -> Iterator[dict[str, str]]:
    with tempfile.TemporaryDirectory(prefix="stock-sync-") as directory:
        helper = Path(directory) / (
            "askpass.cmd" if os.name == "nt" else "askpass.sh"
        )
        python = str(Path(sys.executable).resolve())
        if os.name == "nt":
            helper.write_text(
                f'@echo off\r\n"{python}" -c "import os; print(os.environ['
                "'SERVER_PASS'])\"\r\n",
                encoding="utf-8",
            )
        else:
            helper.write_text(
                "#!/bin/sh\n"
                f'exec "{python}" -c \'import os; print(os.environ["SERVER_PASS"])\'\n',
                encoding="utf-8",
            )
            helper.chmod(0o700)
        environment = os.environ.copy()
        environment.update(
            {
                "DISPLAY": "stock-trading",
                "SSH_ASKPASS": str(helper),
                "SSH_ASKPASS_REQUIRE": "force",
                "SERVER_PASS": password,
            }
        )
        yield environment


def _run_command(
    *command: str,
    check: bool = True,
    password: str,
    show_progress: bool = False,
) -> subprocess.CompletedProcess[str]:
    try:
        with _askpass_environment(password) as environment:
            return subprocess.run(
                command,
                check=check,
                capture_output=not show_progress,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                env=environment,
            )
    except FileNotFoundError as error:
        raise ValueError(f"系统未安装命令：{command[0]}") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "远程命令执行失败").strip()
        raise RuntimeError(detail) from error


# AI_GENERATE_END------------- -------------------------
