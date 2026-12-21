# AI_GENERATE_START----------

from __future__ import annotations

import argparse
import contextlib
import json
import logging
from logging.handlers import TimedRotatingFileHandler
import os
import sys
from pathlib import Path

from stock_trading.config import AppConfig, load_project_environment
from stock_trading.runtime.catalog import catalog
from stock_trading.runtime.jobs import BusyError, JobStore, execution_lock, now, redact


class _TaskOutput:
    def __init__(self, handler: logging.Handler, run_id: str) -> None:
        self.handler = handler
        self.run_id = run_id
        self.console = sys.stdout if os.getenv("STOCK_CORE_CONSOLE_LOG") == "1" else None
        self.pending = ""

    def write(self, content: str) -> int:
        self.pending += content
        while "\n" in self.pending:
            line, self.pending = self.pending.split("\n", 1)
            line = redact(line)
            self.handler.handle(logging.LogRecord("", logging.INFO, "", 0, f"{self.run_id} {line}", (), None))
            if self.console is not None:
                try:
                    self.console.write(line + "\n")
                    self.console.flush()
                except OSError:
                    self.console = None
        return len(content)

    def flush(self) -> None:
        if self.pending:
            line = redact(self.pending)
            self.handler.handle(logging.LogRecord("", logging.INFO, "", 0, f"{self.run_id} {line}", (), None))
            if self.console is not None:
                try:
                    self.console.write(line)
                    self.console.flush()
                except OSError:
                    self.console = None
            self.pending = ""
        self.handler.flush()

    def isatty(self) -> bool:
        return False


def run_worker(store: JobStore, run_id: str) -> None:
    try:
        with contextlib.ExitStack() as locks:
            with execution_lock(store.home / "data/state/command-admission.lock", wait=True):
                locks.enter_context(execution_lock(store.home / "data/state/scheduler.lock"))
            run = store.get(run_id)
            if run["status"] != "PENDING":
                return
            with store.connect() as connection:
                connection.execute("UPDATE command_run SET status='RUNNING', started_at=? WHERE run_id=?", (now(), run_id))
            path = store.home / "data/logs/commands.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.closing(TimedRotatingFileHandler(
                path, when="midnight", interval=1, backupCount=30, encoding="utf-8", delay=True
            )) as command_handler:
                from stock_trading.utils.logging_utils import LogContextFilter, _ColorFormatter, configure_logging
                configure_logging(store.home)
                output = _TaskOutput(command_handler, run_id)
                handler = logging.StreamHandler(output)
                handler.addFilter(LogContextFilter())
                handler.setFormatter(_ColorFormatter(use_color=False))
                logger = logging.getLogger("stock_trading")
                logger.setLevel(logging.INFO)
                logger.addHandler(handler)
                try:
                    if output.console is not None:
                        output.write(f"Task started: {run['action']}\n")
                    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                        from stock_trading.runtime.catalog import validate
                        from stock_trading.runtime.operations import execute
                        config = AppConfig.from_env(project_dir=store.home)
                        parameters = validate(run["action"], run["parameters"], run["environment"])
                        result = execute(config, run["action"], parameters)
                    status = "PARTIAL" if result.get("status") == "PARTIAL" else "SUCCEEDED"
                    store.finish(run_id, status, result, None)
                    if output.console is not None:
                        output.write(f"Task finished: {status}\n")
                except BaseException as error:
                    output.write(f"{type(error).__name__}：{redact(str(error))}\n")
                    store.finish(run_id, "INTERRUPTED" if isinstance(error, (KeyboardInterrupt, SystemExit)) else "FAILED",
                                 None, f"{type(error).__name__}：{redact(str(error))}")
                finally:
                    logger.removeHandler(handler)
                    output.flush()
    except BusyError:
        message = "另一执行入口占用运行锁，请核对任务与券商事实后再操作"
        store.finish(run_id, "FAILED", None, message)
        if os.getenv("STOCK_CORE_CONSOLE_LOG") == "1":
            print(f"ERROR | task={store.get(run_id)['action']} | {message}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="研究与线上运行共用的结构化任务入口")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--environment", choices=("local", "server"), default=os.getenv("STOCK_CORE_MODE", "local"))
    parser.add_argument("verb", choices=("catalog", "research-snapshot", "research-file-metadata", "research-preview", "research-index-status", "research-index-directory", "research-index-build", "submit", "list", "get", "logs", "worker", "by-request"))
    parser.add_argument("--run-id")
    parser.add_argument("--request-id")
    args = parser.parse_args()
    if args.home is not None:
        os.environ["STOCK_TRADING_HOME"] = str(args.home.resolve())
    home = load_project_environment()
    os.environ["STOCK_CORE_MODE"] = args.environment
    try:
        if args.verb == "catalog":
            result = catalog(args.environment)
        elif args.verb == "research-snapshot":
            if args.environment != "local":
                raise ValueError("研究快照仅限本地研究环境")
            from stock_trading.runtime.research_snapshot import snapshot
            result = snapshot(AppConfig.from_env(project_dir=home))
        elif args.verb.startswith("research-index-"):
            if args.environment != "local":
                raise ValueError("文件索引仅限本地研究环境")
            from stock_trading.runtime.parquet_inventory import build_parquet_index, indexed_parquet_directory, parquet_index_status
            if args.verb == "research-index-status":
                result = parquet_index_status(home)
            elif args.verb == "research-index-build":
                result = build_parquet_index(home)
            else:
                content = sys.stdin.read(1_048_577)
                if len(content.encode("utf-8")) > 1_048_576:
                    raise ValueError("文件请求过大")
                result = indexed_parquet_directory(home, json.loads(content))
        elif args.verb in {"research-file-metadata", "research-preview"}:
            if args.environment != "local":
                raise ValueError("文件扫描与预览仅限本地研究环境")
            from stock_trading.runtime.parquet_inventory import inspect_parquet, preview_parquet
            content = sys.stdin.read(1_048_577)
            if len(content.encode("utf-8")) > 1_048_576:
                raise ValueError("文件请求过大")
            request = json.loads(content)
            result = inspect_parquet(home, request) if args.verb == "research-file-metadata" else preview_parquet(home, request)
        else:
            store = JobStore(home)
            if args.verb == "worker":
                if not args.run_id:
                    raise ValueError("缺少 run-id")
                run_worker(store, args.run_id)
                return
            if args.verb == "submit":
                content = sys.stdin.read(1_048_577)
                if len(content.encode("utf-8")) > 1_048_576:
                    raise ValueError("请求内容过大")
                request = json.loads(content)
                if not isinstance(request, dict):
                    raise ValueError("任务请求必须是对象")
                request["source"] = "CLI"
                request["requestedBy"] = "local" if args.environment == "local" else "scheduler"
                result = store.submit(request, args.environment)
            elif args.verb == "list":
                try:
                    store.recover()
                except BusyError:
                    pass
                result = store.list()
            elif args.verb == "by-request":
                result = store.by_request(args.request_id or "")
            else:
                result = store.get(args.run_id or "") if args.verb == "get" else store.logs(args.run_id or "")
        print(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False))
    except (ValueError, KeyError, BusyError, OSError, RuntimeError) as error:
        print(json.dumps({"message": redact(str(error))}, ensure_ascii=False))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

# AI_GENERATE_END----------
