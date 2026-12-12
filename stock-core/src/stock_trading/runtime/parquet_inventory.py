# AI_GENERATE_START------

from __future__ import annotations

import os
import re
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from stock_trading.runtime.jobs import JobStore, redact


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_SYNC_DIRECTORY = re.compile(r"^\..+\.sync-[0-9a-f]{32}$", re.IGNORECASE)
_INDEX_BATCH_SIZE = 128


def _frequency(source: Any) -> int | None:
    metadata = source.metadata
    names = metadata.schema.names
    if "bar_start" not in names or "bar_end" not in names:
        return None
    intervals = set()
    start_index = names.index("bar_start")
    end_index = names.index("bar_end")
    for index in range(metadata.num_row_groups):
        group = metadata.row_group(index)
        start = group.column(start_index).statistics
        end = group.column(end_index).statistics
        if not start or not end or not start.has_min_max or not end.has_min_max:
            return None
        for boundary in ("min", "max"):
            try:
                left = datetime.fromisoformat(str(getattr(start, boundary)))
                right = datetime.fromisoformat(str(getattr(end, boundary)))
                intervals.add((right - left).total_seconds())
                if len(intervals) > 1:
                    return None
            except (TypeError, ValueError, OverflowError):
                return None
    return {60: 1, 300: 5}.get(next(iter(intervals))) if len(intervals) == 1 else None


def _category(source: Any, verify_frequency: bool = False) -> tuple[str, str]:
    fields = set(source.schema_arrow.names)
    if {"snapshot_date", "ipo_date", "security_type"} <= fields:
        return "stock", "股票清单"
    if {"operate_date", "cumulative_factor"} <= fields:
        return "factor", "复权因子"
    if {"buy_vwap", "sell_vwap", "window_contract"} <= fields:
        return "window5", "5 分钟窗口摘要"
    if {"full_day_return", "feature_contract"} <= fields:
        return "minute1-full", "全日 1 分钟摘要"
    if {"morning_return_1m", "feature_contract"} <= fields:
        return "minute1-morning", "上午 1 分钟摘要"
    if {"bar_end", "open", "close"} <= fields:
        frequency = _frequency(source) if verify_frequency else None
        return (f"minute{frequency}", f"{frequency} 分钟行情") if frequency else ("minute", "分钟行情（频率未核实）")
    if {"trade_date", "open", "high", "low", "close"} <= fields:
        return "daily", "日线行情"
    if {"trade_date", "turnover_rate", "volume_ratio"} <= fields:
        return "basic", "日线基础特征"
    if {"score", "label"} <= fields:
        return "prediction", "模型预测与标签"
    if {"buyDate", "sellDate", "grossPnl"} <= fields:
        return "trades", "回测闭环交易"
    if "realizedGrossEquity" in fields:
        return "equity", "回测毛权益记录"
    if {"instrument", "reason"} <= fields:
        return "rejects", "回测未成交记录"
    return "unknown", "其他 Parquet（类型未识别）"


def _parquet_path(root: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("文件请求缺少相对路径")
    relative = Path(value)
    path = root / relative
    if relative.is_absolute() or relative.drive or path.suffix.lower() != ".parquet" or not path.resolve().is_relative_to(root):
        raise ValueError("只能读取所选目录内的普通 Parquet 文件")
    try:
        metadata = path.stat(follow_symlinks=False)
    except OSError:
        return path
    if not stat.S_ISREG(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & _REPARSE_POINT:
        raise ValueError("只能读取所选目录内的普通 Parquet 文件")
    return path


def inspect_parquet(root: Path, value: Any) -> dict[str, Any]:
    import pyarrow.parquet as pq

    if not isinstance(value, dict) or not isinstance(value.get("paths"), list) or not 1 <= len(value["paths"]) <= 256:
        raise ValueError("元数据请求必须包含 1 至 256 个文件相对路径")
    verify_frequency = value.get("verifyFrequency", False)
    if not isinstance(verify_frequency, bool):
        raise ValueError("verifyFrequency 必须为布尔值")
    root = root.resolve()
    paths = [(name, _parquet_path(root, name)) for name in value["paths"]]

    def inspect(item: tuple[str, Path]) -> dict[str, Any]:
        name, path = item
        try:
            with path.open("rb") as stream:
                if os.fstat(stream.fileno()).st_size == 0:
                    raise ValueError("文件为空（0 字节），未包含有效 Parquet 数据")
                with pq.ParquetFile(stream) as source:
                    rows = source.metadata.num_rows
                    key, label = _category(source, verify_frequency)
                    columns = [{"name": field.name, "type": str(field.type)} for field in source.schema_arrow]
            error = None
        except FileNotFoundError:
            rows = None
            columns = []
            key, label = "unreadable", "无法读取的 Parquet"
            error = "文件已不存在或已移动，请重新扫描数据目录"
        except Exception as failure:
            rows = None
            columns = []
            key, label = "unreadable", "无法读取的 Parquet"
            error = str(redact(str(failure)))
        return {"path": name, "rowCount": rows, "categoryKey": key, "categoryLabel": label, "error": error, "columns": columns}

    with ThreadPoolExecutor(max_workers=4) as executor:
        return {"files": list(executor.map(inspect, paths))}


def preview_parquet(root: Path, value: Any) -> dict[str, Any]:
    import pyarrow.parquet as pq

    if not isinstance(value, dict) or not isinstance(value.get("path"), str):
        raise ValueError("预览请求缺少文件路径")
    requested_columns = value.get("columns")
    if "columns" in value and (
        not isinstance(requested_columns, list)
        or len(requested_columns) > 4
        or any(not isinstance(name, str) for name in requested_columns)
        or len(set(requested_columns)) != len(requested_columns)
    ):
        raise ValueError("预览字段必须是最多 4 个互不重复的字段名称，请刷新文件信息后重试")
    root = root.resolve()
    path = _parquet_path(root, value["path"])
    try:
        with path.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size == 0:
                raise ValueError("文件为空（0 字节），未包含有效 Parquet 数据")
            with pq.ParquetFile(stream) as source:
                schema = source.schema_arrow
                columns = schema.names[:4] if requested_columns is None else requested_columns
                if any(name not in schema.names for name in columns):
                    raise ValueError("请求字段已不存在，请刷新文件信息后重试")
                key, label = _category(source)
                batch = next(source.iter_batches(batch_size=100, columns=columns), None)
                rows = batch.to_pylist() if batch is not None else []
                result = {"path": path.relative_to(root).as_posix(), "rowCount": source.metadata.num_rows, "categoryKey": key, "categoryLabel": label, "columns": [{"name": field.name, "type": str(field.type)} for field in schema], "rows": rows}
        return redact(result)
    except FileNotFoundError:
        raise ValueError("文件已不存在或已移动，请重新扫描数据目录") from None
    except Exception as error:
        raise ValueError(f"无法预览此 Parquet 文件：{redact(str(error))}") from None


def _root_path(root: Path) -> tuple[Path, str]:
    resolved = root.resolve()
    return resolved, str(resolved)


def _now_millis() -> int:
    return time.time_ns() // 1_000_000


def _is_excluded_directory(name: str) -> bool:
    return name in {".tmp", ".sync-cache", ".previous"} or name.endswith(".previous") or _SYNC_DIRECTORY.fullmatch(name) is not None or ".previous-" in name


def _is_reparse(metadata: os.stat_result) -> bool:
    return bool(getattr(metadata, "st_file_attributes", 0) & _REPARSE_POINT)


def _directory_request(root: Path, value: Any) -> str:
    if not isinstance(value, dict) or set(value) != {"directory"} or not isinstance(value["directory"], str):
        raise ValueError("目录请求必须仅包含相对 directory")
    relative = Path(value["directory"])
    if relative.is_absolute() or relative.drive or any(part == ".." for part in relative.parts):
        raise ValueError("只能读取所选根目录内的普通目录")
    parts = tuple(part for part in relative.parts if part not in {"", "."})
    if any(_is_excluded_directory(part) for part in parts):
        raise ValueError("不能读取内部临时目录")
    current = root
    for part in parts:
        current = current / part
        try:
            metadata = current.stat(follow_symlinks=False)
        except FileNotFoundError:
            break
        except OSError:
            raise ValueError("无法读取所选目录") from None
        if not stat.S_ISDIR(metadata.st_mode) or _is_reparse(metadata):
            raise ValueError("只能读取所选根目录内的普通目录")
    return "/".join(parts)


def _index_status(root: Path, root_path: str, store: JobStore) -> dict[str, Any]:
    with store.connect() as connection:
        row = connection.execute("""SELECT status, file_count, indexed_count, finished_at, error
            FROM parquet_index_root WHERE root_path = ?""", (root_path,)).fetchone()
        if row is None:
            return {"root": str(root), "status": "MISSING", "fileCount": 0, "indexedCount": 0,
                    "finishedAt": None, "error": None, "categories": []}
        categories = connection.execute("""SELECT category_key, category_label, COUNT(*) AS count
            FROM parquet_index_file WHERE root_path = ?
            GROUP BY category_key, category_label ORDER BY category_label, category_key""", (root_path,)).fetchall()
    return {"root": str(root), "status": row["status"], "fileCount": row["file_count"],
            "indexedCount": row["indexed_count"], "finishedAt": row["finished_at"], "error": row["error"],
            "categories": [{"key": item["category_key"], "label": item["category_label"], "count": item["count"]} for item in categories]}


def parquet_index_status(root: Path) -> dict[str, Any]:
    resolved, root_path = _root_path(root)
    return redact(_index_status(resolved, root_path, JobStore(resolved)))


def indexed_parquet_directory(root: Path, value: Any) -> dict[str, Any]:
    resolved, root_path = _root_path(root)
    directory = _directory_request(resolved, value)
    store = JobStore(resolved)
    status = _index_status(resolved, root_path, store)
    prefix = f"{directory}/" if directory else ""
    with store.connect() as connection:
        rows = connection.execute("""SELECT relative_path, size, modified, modified_ns, row_count,
            category_key, category_label, error FROM parquet_index_file
            WHERE root_path = ? AND relative_path LIKE ? ORDER BY relative_path""", (root_path, f"{prefix}%")).fetchall()
    directories: set[str] = set()
    files: list[dict[str, Any]] = []
    for row in rows:
        relative_path = row["relative_path"]
        if not relative_path.startswith(prefix):
            continue
        remaining = relative_path[len(prefix):]
        if not remaining:
            continue
        if "/" in remaining:
            child = remaining.split("/", 1)[0]
            child_path = f"{prefix}{child}" if prefix else child
            directories.add(child_path)
            continue
        files.append({"path": relative_path, "size": row["size"], "modified": row["modified"],
                      "modifiedNs": row["modified_ns"], "rowCount": row["row_count"],
                      "categoryKey": row["category_key"], "categoryLabel": row["category_label"], "error": row["error"]})
    generated_at = _now_millis()
    result = {"root": str(resolved), "directory": directory, "recursive": False,
              "complete": status["status"] == "READY", "generatedAt": generated_at,
              "directories": [{"path": path} for path in sorted(directories)], "files": files,
              "warnings": [], "categories": status["categories"], "indexStatus": status}
    return redact(result)


def _scan_entries(root: Path) -> list[tuple[str, Path, int, int, str, str | None]]:
    pending = [(root, "")]
    entries: list[tuple[str, Path, int, int, str, str | None]] = []
    while pending:
        directory, relative_directory = pending.pop()
        with os.scandir(directory) as children:
            for child in children:
                relative = f"{relative_directory}/{child.name}" if relative_directory else child.name
                path = Path(child.path)
                if child.is_symlink():
                    continue
                try:
                    metadata = child.stat(follow_symlinks=False)
                except OSError:
                    if path.suffix.lower() == ".parquet":
                        entries.append((relative, path, 0, 0, "0", "无法读取文件信息"))
                    continue
                if _is_reparse(metadata):
                    continue
                if stat.S_ISDIR(metadata.st_mode):
                    if not _is_excluded_directory(child.name):
                        pending.append((path, relative))
                    continue
                if stat.S_ISREG(metadata.st_mode) and path.suffix.lower() == ".parquet":
                    modified_ns = str(metadata.st_mtime_ns)
                    entries.append((relative, path, metadata.st_size, metadata.st_mtime_ns // 1_000_000, modified_ns, None))
    return entries


def _unreadable_metadata(item: tuple[str, Path, int, int, str, str | None], error: str) -> tuple[str, int, int, str, int | None, str, str, str | None]:
    relative, _, size, modified, modified_ns, _ = item
    return relative, size, modified, modified_ns, None, "unreadable", "无法读取的 Parquet", str(redact(error))


def _read_index_metadata(item: tuple[str, Path, int, int, str, str | None]) -> tuple[str, int, int, str, int | None, str, str, str | None]:
    import pyarrow.parquet as pq

    relative, path, size, modified, modified_ns, listing_error = item
    if listing_error:
        return _unreadable_metadata(item, listing_error)
    try:
        with path.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size == 0:
                raise ValueError("文件为空（0 字节），未包含有效 Parquet 数据")
            with pq.ParquetFile(stream) as source:
                row_count = source.metadata.num_rows
                category_key, category_label = _category(source)
        return relative, size, modified, modified_ns, row_count, category_key, category_label, None
    except FileNotFoundError:
        return _unreadable_metadata(item, "文件已不存在或已移动，请重新扫描数据目录")
    except Exception as error:
        return _unreadable_metadata(item, str(error))


def _write_index_batch(store: JobStore, root_path: str, scan_token: str,
                       unchanged: list[tuple[str, bool]],
                       indexed: list[tuple[str, int, int, str, int | None, str, str, str | None]],
                       indexed_at: int) -> None:
    with store.connect() as connection:
        if unchanged:
            connection.executemany("""UPDATE parquet_index_file SET scan_token = ?, indexed_at = ?
                WHERE root_path = ? AND relative_path = ?""",
                [(scan_token, indexed_at, root_path, relative) for relative, _ in unchanged])
        if indexed:
            connection.executemany("""INSERT INTO parquet_index_file
                (root_path, relative_path, size, modified, modified_ns, row_count, category_key,
                 category_label, error, indexed_at, scan_token)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(root_path, relative_path) DO UPDATE SET
                    size = excluded.size, modified = excluded.modified, modified_ns = excluded.modified_ns,
                    row_count = excluded.row_count, category_key = excluded.category_key,
                    category_label = excluded.category_label, error = excluded.error,
                    indexed_at = excluded.indexed_at, scan_token = excluded.scan_token""",
                [(root_path, *record, indexed_at, scan_token) for record in indexed])


def build_parquet_index(root: Path) -> dict[str, Any]:
    resolved, root_path = _root_path(root)
    store = JobStore(resolved)
    scan_token = uuid4().hex
    started_at = _now_millis()
    scanned_files = 0
    indexed_files = 0
    try:
        with store.connect() as connection:
            connection.execute("""INSERT INTO parquet_index_root
                (root_path, status, scan_token, started_at, finished_at, file_count, indexed_count, error, updated_at)
                VALUES (?, 'INDEXING', ?, ?, NULL, 0, 0, NULL, ?)
                ON CONFLICT(root_path) DO UPDATE SET status = 'INDEXING', scan_token = excluded.scan_token,
                    started_at = excluded.started_at, finished_at = NULL, error = NULL, updated_at = excluded.updated_at""",
                (root_path, scan_token, started_at, started_at))
        entries = _scan_entries(resolved)
        scanned_files = len(entries)
        with store.connect() as connection:
            connection.execute("""UPDATE parquet_index_root SET file_count = ?, indexed_count = 0,
                updated_at = ? WHERE root_path = ? AND scan_token = ?""",
                (scanned_files, _now_millis(), root_path, scan_token))
        for offset in range(0, len(entries), _INDEX_BATCH_SIZE):
            batch = entries[offset:offset + _INDEX_BATCH_SIZE]
            with store.connect() as connection:
                existing = {item["relative_path"]: item for item in connection.execute("""SELECT relative_path,
                    size, modified_ns, error FROM parquet_index_file WHERE root_path = ?
                    AND relative_path IN ({})""".format(",".join("?" for _ in batch)),
                    (root_path, *(item[0] for item in batch))).fetchall()} if batch else {}
            unchanged: list[tuple[str, bool]] = []
            changed: list[tuple[str, Path, int, int, str, str | None]] = []
            for item in batch:
                previous = existing.get(item[0])
                if item[5] is None and previous is not None and previous["size"] == item[2] and previous["modified_ns"] == item[4]:
                    unchanged.append((item[0], previous["error"] is None))
                else:
                    changed.append(item)
            with ThreadPoolExecutor(max_workers=4) as executor:
                indexed = list(executor.map(_read_index_metadata, changed))
            indexed_at = _now_millis()
            _write_index_batch(store, root_path, scan_token, unchanged, indexed, indexed_at)
            indexed_files += sum(1 for _, readable in unchanged if readable)
            indexed_files += sum(1 for record in indexed if record[-1] is None)
            with store.connect() as connection:
                connection.execute("""UPDATE parquet_index_root SET indexed_count = ?, updated_at = ?
                    WHERE root_path = ? AND scan_token = ?""",
                    (indexed_files, _now_millis(), root_path, scan_token))
        finished_at = _now_millis()
        with store.connect() as connection:
            connection.execute("DELETE FROM parquet_index_file WHERE root_path = ? AND scan_token != ?", (root_path, scan_token))
            connection.execute("""UPDATE parquet_index_root SET status = 'READY', finished_at = ?,
                file_count = ?, indexed_count = ?, error = NULL, updated_at = ? WHERE root_path = ?""",
                (finished_at, scanned_files, indexed_files, finished_at, root_path))
        return redact(_index_status(resolved, root_path, store))
    except BaseException as error:
        failed_at = _now_millis()
        message = str(redact(str(error)))
        try:
            with store.connect() as connection:
                connection.execute("""UPDATE parquet_index_root SET status = 'FAILED', finished_at = ?,
                    error = ?, updated_at = ? WHERE root_path = ? AND scan_token = ?""",
                    (failed_at, message, failed_at, root_path, scan_token))
        except Exception:
            pass
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        return redact(_index_status(resolved, root_path, store))

# AI_GENERATE_END------
