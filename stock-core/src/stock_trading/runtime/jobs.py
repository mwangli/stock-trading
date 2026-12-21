# AI_GENERATE_START-------

from __future__ import annotations

import errno
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from stock_trading.runtime.catalog import validate
from stock_trading.state.database import SCHEMA, SCHEMA_MIGRATIONS, SCHEMA_VERSION, SQLiteStateDatabase


class BusyError(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def execution_lock(path: Path, *, wait: bool = False) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                raise BusyError("已有任务正在执行") from error
        else:
            import fcntl
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError as error:
                raise BusyError("已有任务正在执行") from error
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        hidden = ("password", "token", "secret", "account", "cookie", "signkey", "orderid", "order_id", "mobile")
        return {str(key): "***" if any(word in str(key).lower() for word in hidden)
                else redact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if not isinstance(value, str):
        return value
    text = value
    for name, secret in os.environ.items():
        if any(word in name.upper() for word in ("TOKEN", "PASSWORD", "SECRET", "ACCOUNT", "SIGN_KEY", "API_KEY", "SERVER_PASS", "MOBILE_CODE")) and len(secret) >= 4:
            text = text.replace(secret, "***")
    return re.sub(r"(?i)((?:clientOrderId|brokerOrderId|account|token|password)\s*[=:]\s*)[^\s,;；]+", r"\1***", text)


class JobStore:
    def __init__(self, home: Path) -> None:
        self.home = home.resolve()
        self.path = self.home / "data/state/trading.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        SQLiteStateDatabase(self.path).initialize_schema(SCHEMA, SCHEMA_VERSION, SCHEMA_MIGRATIONS)
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS command_run (
                    run_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                    action TEXT NOT NULL, parameters_json TEXT NOT NULL,
                    environment TEXT NOT NULL, source TEXT NOT NULL, requested_by TEXT NOT NULL,
                    business_date TEXT NOT NULL, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                    result_json TEXT, error TEXT
                );
                CREATE TABLE IF NOT EXISTS runtime_model (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    model_id TEXT NOT NULL, release_root TEXT NOT NULL,
                    artifact_hash TEXT NOT NULL, activated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS parquet_index_root (
                    root_path TEXT PRIMARY KEY,
                    status TEXT NOT NULL CHECK(status IN ('INDEXING', 'READY', 'FAILED')),
                    scan_token TEXT NOT NULL,
                    started_at INTEGER,
                    finished_at INTEGER,
                    file_count INTEGER NOT NULL DEFAULT 0,
                    indexed_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS parquet_index_file (
                    root_path TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    modified INTEGER NOT NULL,
                    modified_ns TEXT NOT NULL,
                    row_count INTEGER,
                    category_key TEXT NOT NULL,
                    category_label TEXT NOT NULL,
                    error TEXT,
                    indexed_at INTEGER NOT NULL,
                    scan_token TEXT NOT NULL,
                    PRIMARY KEY (root_path, relative_path)
                );
                CREATE INDEX IF NOT EXISTS idx_parquet_index_file_root_category
                    ON parquet_index_file(root_path, category_key);
            """)
            from stock_trading.state.stock_info import install_model_triggers
            install_model_triggers(connection)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _row(self, row: sqlite3.Row) -> dict[str, Any]:
        return {"runId": row["run_id"], "requestId": row["request_id"], "action": row["action"],
                "parameters": json.loads(row["parameters_json"]), "environment": row["environment"],
                "source": row["source"], "requestedBy": row["requested_by"], "businessDate": row["business_date"],
                "status": row["status"], "createdAt": row["created_at"], "startedAt": row["started_at"],
                "finishedAt": row["finished_at"], "result": json.loads(row["result_json"]) if row["result_json"] else None,
                "error": row["error"]}

    def get(self, run_id: str) -> dict[str, Any]:
        UUID(run_id)
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM command_run WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("任务不存在")
        return self._row(row)

    def by_request(self, request_id: str) -> dict[str, Any] | None:
        UUID(request_id)
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM command_run WHERE request_id = ?", (request_id,)).fetchone()
        return self._row(row) if row else None

    def list(self, limit: int = 50) -> dict[str, Any]:
        with self.connect() as connection:
            rows = connection.execute("SELECT * FROM command_run ORDER BY created_at DESC LIMIT ?", (max(1, min(limit, 200)),)).fetchall()
        summaries = [self._row(row) for row in rows]
        for summary in summaries:
            summary["result"] = None
        return {"runs": summaries}

    def recover(self) -> None:
        with execution_lock(self.home / "data/state/command-admission.lock"):
            self._recover()

    def _recover(self) -> None:
        with self.connect() as connection:
            active = connection.execute("SELECT 1 FROM command_run WHERE status IN ('PENDING','RUNNING')").fetchone()
        if active is None:
            return
        with execution_lock(self.home / "data/state/scheduler.lock"):
            cutoff = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            with self.connect() as connection:
                connection.execute("""UPDATE command_run SET status = 'INTERRUPTED', finished_at = ?,
                    error = '执行进程已中断；交易任务需先核对券商事实，不自动重放'
                    WHERE status = 'RUNNING' OR (status = 'PENDING' AND created_at < ?)""", (now(), cutoff))

    def submit(self, request: dict[str, Any], environment: str) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise ValueError("请求必须是对象")
        request_id = str(UUID(str(request.get("requestId", ""))))
        action = request.get("action")
        if not isinstance(action, str):
            raise ValueError("缺少命令 action")
        parameters = validate(action, request.get("parameters", {}), environment)
        with execution_lock(self.home / "data/state/command-admission.lock"):
            existing = self.by_request(request_id)
            if existing:
                if existing["action"] != action or existing["parameters"] != parameters or existing["environment"] != environment:
                    raise BusyError("同一 requestId 不得用于不同任务")
                return existing
            try:
                self._recover()
            except BusyError:
                raise BusyError("已有任务执行中，请查询任务后再操作") from None
            with self.connect() as connection:
                if connection.execute("SELECT 1 FROM command_run WHERE status IN ('PENDING','RUNNING')").fetchone():
                    raise BusyError("已有任务等待启动，请稍后查询")
                run_id = str(uuid4())
                connection.execute("""INSERT INTO command_run
                    (run_id, request_id, action, parameters_json, environment, source, requested_by,
                     business_date, status, created_at) VALUES(?,?,?,?,?,?,?,?,'PENDING',?)""",
                    (run_id, request_id, action, json.dumps(parameters, ensure_ascii=False), environment,
                     str(request.get("source", "CLI"))[:32], str(request.get("requestedBy", "local"))[:128],
                     datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(), now()))
            command = [sys.executable, "-P", "-m", "stock_trading.runtime.cli", "--home", str(self.home),
                       "--environment", environment, "worker", "--run-id", run_id]
            console_output = None if os.getenv("STOCK_CORE_CONSOLE_LOG") == "1" else subprocess.DEVNULL
            options: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": console_output,
                                       "stderr": subprocess.DEVNULL, "close_fds": True, "cwd": self.home}
            if os.name == "nt":
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            else:
                options["start_new_session"] = True
            try:
                subprocess.Popen(command, **options)
            except OSError:
                self.finish(run_id, "FAILED", None, "无法启动 Python 执行进程")
                raise RuntimeError("无法启动 Python 执行进程") from None
        return self.get(run_id)

    def finish(self, run_id: str, status: str, result: Any, error: str | None) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE command_run SET status=?, result_json=?, error=?, finished_at=? WHERE run_id=?",
                               (status, json.dumps(redact(result), ensure_ascii=False, default=str, allow_nan=False),
                                redact(error), now(), run_id))

    def logs(self, run_id: str) -> dict[str, Any]:
        self.get(run_id)
        legacy_path = self.home / "data/logs/commands" / f"{run_id}.log"
        if legacy_path.exists():
            with legacy_path.open("rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - 128_000))
                text = stream.read().decode("utf-8", errors="replace")
            return {"lines": redact(text.splitlines()[-500:])}

        log_dir = self.home / "data/logs"
        paths = [log_dir / "commands.log", *sorted(log_dir.glob("commands.log.????-??-??"), reverse=True)]
        prefix = f"{run_id} "
        lines: deque[str] = deque(maxlen=500)
        for path in paths:
            try:
                with path.open(encoding="utf-8", errors="replace") as stream:
                    matched = deque((line[len(prefix):].rstrip("\n") for line in stream if line.startswith(prefix)), maxlen=500)
            except FileNotFoundError:
                continue
            lines.extendleft(reversed(list(matched)[-(500 - len(lines)):]))
            if len(lines) == 500:
                break
        return {"lines": redact(list(lines))}

# AI_GENERATE_END-------
