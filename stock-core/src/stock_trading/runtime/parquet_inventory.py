# AI_GENERATE_START---

from __future__ import annotations

import json
import os
import re
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from stock_trading.runtime.jobs import redact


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


def _category(source: Any) -> tuple[str, str]:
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
        frequency = _frequency(source)
        return (f"minute{frequency}", f"{frequency} 分钟行情") if frequency else ("minute", "分钟行情（频率待核实）")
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


def scan_parquet(root: Path, progress: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    root = root.resolve()
    pending = [root]
    files: list[dict[str, Any]] = []
    warnings: list[str] = []
    errors = 0
    last_report = 0.0

    def warn(subject: str, error: object) -> None:
        nonlocal errors
        errors += 1
        if len(warnings) < 20:
            warnings.append(str(redact(f"{subject}：{error}")))

    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if not entry.is_dir(follow_symlinks=False) and not entry.name.lower().endswith(".parquet"):
                            continue
                        metadata = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        if stat.S_ISDIR(metadata.st_mode):
                            if entry.name in {".tmp", ".sync-cache"} or re.fullmatch(r"\..+\.(?:sync|previous)-[0-9a-f]{32}", entry.name):
                                continue
                            pending.append(Path(entry.path))
                        elif stat.S_ISREG(metadata.st_mode):
                            files.append({
                                "path": Path(entry.path).relative_to(root).as_posix(),
                                "size": metadata.st_size,
                                "modified": datetime.fromtimestamp(metadata.st_mtime, timezone.utc).isoformat(),
                                "rowCount": None,
                                "categoryKey": "pending",
                                "categoryLabel": "待识别",
                                "error": None,
                            })
                    except OSError as error:
                        warn(entry.path, error)
            if time.monotonic() - last_report >= 0.25:
                progress({"label": f"发现 Parquet 文件：{len(files)} 个", "completed": len(files), "total": None})
                last_report = time.monotonic()
        except OSError as error:
            warn(str(current), error)

    files.sort(key=lambda file: file["path"].lower())
    progress({"label": "Parquet 文件发现完成", "completed": len(files), "total": len(files)})
    if errors > len(warnings):
        warnings.append(f"另有 {errors - len(warnings)} 项目录读取错误")
    return {"root": str(root), "generatedAt": datetime.now(timezone.utc).isoformat(), "files": files, "warnings": warnings}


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
    if not stat.S_ISREG(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("只能读取所选目录内的普通 Parquet 文件")
    return path


def inspect_parquet(root: Path, value: Any) -> dict[str, Any]:
    import pyarrow.parquet as pq

    if not isinstance(value, dict) or not isinstance(value.get("paths"), list) or not 1 <= len(value["paths"]) <= 256:
        raise ValueError("元数据请求必须包含 1 至 256 个文件相对路径")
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
                    key, label = _category(source)
            error = None
        except FileNotFoundError:
            rows = None
            key, label = "unreadable", "无法读取的 Parquet"
            error = "文件已不存在或已移动，请重新扫描数据目录"
        except Exception as failure:
            rows = None
            key, label = "unreadable", "无法读取的 Parquet"
            error = str(redact(str(failure)))
        return {"path": name, "rowCount": rows, "categoryKey": key, "categoryLabel": label, "error": error}

    with ThreadPoolExecutor(max_workers=4) as executor:
        return {"files": list(executor.map(inspect, paths))}


def preview_parquet(root: Path, value: Any) -> dict[str, Any]:
    import pyarrow.parquet as pq

    if not isinstance(value, dict) or not isinstance(value.get("path"), str):
        raise ValueError("预览请求缺少文件路径")
    root = root.resolve()
    path = _parquet_path(root, value["path"])
    try:
        with path.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size == 0:
                raise ValueError("文件为空（0 字节），未包含有效 Parquet 数据")
            with pq.ParquetFile(stream) as source:
                key, label = _category(source)
                batch = next(source.iter_batches(batch_size=100), None)
                rows = batch.to_pylist() if batch is not None else []
                result = {"path": path.relative_to(root).as_posix(), "rowCount": source.metadata.num_rows, "categoryKey": key, "categoryLabel": label, "columns": [{"name": field.name, "type": str(field.type)} for field in source.schema_arrow], "rows": rows}
        return redact(result)
    except FileNotFoundError:
        raise ValueError("文件已不存在或已移动，请重新扫描数据目录") from None
    except Exception as error:
        raise ValueError(f"无法预览此 Parquet 文件：{redact(str(error))}") from None


def report_progress(value: dict[str, Any]) -> None:
    import sys

    print("CORE_PROGRESS " + json.dumps(value, ensure_ascii=False), file=sys.stderr, flush=True)

# AI_GENERATE_END---
