# AI_GENERATE_START-------

from __future__ import annotations

import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
from zipfile import BadZipFile

from stock_trading.config import AppConfig, load_project_environment
from stock_trading.research.registry import ResearchConflict, import_shared_research, list_model_research, show_model_research
from stock_trading.runtime.catalog import catalog
from stock_trading.runtime.jobs import BusyError, JobStore, redact
from stock_trading.runtime.packages import MAX_PACKAGE_BYTES, receive_package


class CoreServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], home: Path, token: str) -> None:
        self.home = home
        self.token = token
        self.local_mode = os.getenv("STOCK_CORE_MODE", "server") == "local"
        self.store = JobStore(home)
        try:
            self.store.recover()
        except BusyError:
            pass
        super().__init__(address, CoreHandler)
        from stock_trading.state.stock_info import refresh_stock_info
        threading.Thread(
            target=refresh_stock_info,
            args=(self.home / "data/market", self.home / "data/state/trading.db"),
            kwargs={"initialize_only": True},
            name="stock-info-initialize",
            daemon=True,
        ).start()


class CoreHandler(BaseHTTPRequestHandler):
    server: CoreServer

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(120)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, status: int, payload: Any) -> None:
        content = json.dumps(redact(payload), ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)
        if os.getenv("STOCK_CORE_CONSOLE_LOG") == "1":
            path = self.path.partition("?")[0]
            if path in {
                "/health", "/internal/command/catalog", "/internal/command/submit",
                "/internal/commandRun/list", "/internal/research/list",
                "/internal/research/import", "/internal/modelPackage/upload",
            }:
                route = path
            elif path.startswith("/internal/commandRun/byRequestId/"):
                route = "/internal/commandRun/byRequestId/{requestId}"
            elif path.startswith("/internal/commandRun/"):
                route = "/internal/commandRun/{runId}/logs" if path.endswith("/logs") else "/internal/commandRun/{runId}"
            elif path.startswith("/internal/research/"):
                route = "/internal/research/{researchId}"
            else:
                route = "/<unmatched>"
            elapsed_ms = (time.monotonic() - self.request_started) * 1000
            print(f"HTTP {self.command} {route} status={status} duration_ms={elapsed_ms:.1f} client={self.client_address[0]}", flush=True)

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def _handle(self, method: str) -> None:
        self.request_started = time.monotonic()
        try:
            path = urlsplit(self.path)
            if method == "GET" and path.path == "/health":
                self._send(200, {"status": "UP"})
                return
            if self.server.token:
                expected = "Bearer " + self.server.token
                supplied = self.headers.get("Authorization", "")
                if not hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8")):
                    self._send(401, {"message": "核心调用认证失败"})
                    return
            if path.path.startswith("/internal/research/") and not self.server.token:
                self._send(401, {"message": "研究接口必须配置核心调用凭据"})
                return
            store = self.server.store
            if method == "GET":
                try:
                    store.recover()
                except BusyError:
                    pass
                if path.path == "/internal/model/artifact-status":
                    from stock_trading.runtime.operations import model_artifact_statuses
                    result = model_artifact_statuses(AppConfig.from_env(project_dir=self.server.home))
                elif path.path == "/internal/command/catalog":
                    result = catalog("server")
                    if self.server.local_mode:
                        result["commands"] += [item for item in catalog("local")["commands"] if item["action"] == "model-export"]
                elif path.path == "/internal/research/list":
                    params = parse_qs(path.query)
                    limit = int(params.get("limit", ["50"])[0])
                    offset = int(params.get("offset", ["0"])[0])
                    keyword = params.get("keyword", [""])[0].strip()
                    if not 1 <= limit <= 200 or offset < 0 or len(keyword) > 256:
                        raise ValueError("研究查询参数无效")
                    config = AppConfig.from_env(project_dir=self.server.home)
                    if not config.state_db_path.is_file():
                        raise OSError("研究数据库不可用")
                    result = list_model_research(config, limit=limit, keyword=keyword or None, offset=offset)
                elif path.path.startswith("/internal/research/"):
                    research_id = unquote(path.path.removeprefix("/internal/research/"))
                    if not research_id or "/" in research_id:
                        raise ValueError("研究记录 ID 无效")
                    config = AppConfig.from_env(project_dir=self.server.home)
                    if not config.state_db_path.is_file():
                        raise OSError("研究数据库不可用")
                    result = show_model_research(config, research_id)
                elif path.path == "/internal/commandRun/list":
                    result = store.list(int(parse_qs(path.query).get("limit", ["50"])[0]))
                elif path.path.startswith("/internal/commandRun/byRequestId/"):
                    result = store.by_request(path.path.rsplit("/", 1)[1])
                    if result is None:
                        raise KeyError("任务不存在")
                elif path.path.startswith("/internal/commandRun/"):
                    suffix = path.path[len("/internal/commandRun/"):].split("/")
                    if len(suffix) == 1:
                        result = store.get(suffix[0])
                    elif len(suffix) == 2 and suffix[1] == "logs":
                        result = store.logs(suffix[0])
                    else:
                        raise KeyError("接口不存在")
                else:
                    raise KeyError("接口不存在")
                self._send(200, result)
                return
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("请求必须声明 Content-Length")
            length = int(self.headers.get("Content-Length", "0"))
            if path.path == "/internal/modelPackage/upload":
                if length < 1 or length > MAX_PACKAGE_BYTES:
                    self._send(413, {"message": "模型包必须介于 1 字节和 512 MiB 之间"})
                    return
                self._send(201, receive_package(self.server.home, self.rfile, length))
                return
            if path.path not in {"/internal/command/submit", "/internal/research/import"}:
                raise KeyError("接口不存在")
            if not 0 < length <= 1_048_576:
                raise ValueError("任务请求大小无效")
            content = self.rfile.read(length)
            if len(content) != length:
                raise ValueError("任务请求未接收完整")
            request = json.loads(content)
            if not isinstance(request, dict):
                raise ValueError("任务请求必须是对象")
            if path.path == "/internal/research/import":
                if not self.server.token:
                    raise ValueError("研究导入必须配置核心调用凭据")
                if set(request) != {"records"}:
                    raise ValueError("研究导入请求无效")
                config = AppConfig.from_env(project_dir=self.server.home)
                self._send(200, import_shared_research(config, request["records"]))
                return
            if request.get("source") not in {"WEB", "CRON", "CLI"}:
                request["source"] = "WEB"
            environment = "local" if self.server.local_mode and request.get("action") == "model-export" else "server"
            self._send(202, store.submit(request, environment))
        except (BusyError, ResearchConflict) as error:
            self._send(409, {"message": str(error)})
        except KeyError:
            self._send(404, {"message": "任务、模型包或接口不存在"})
        except (ValueError, TypeError, BadZipFile) as error:
            self._send(400, {"message": str(error)})
        except OSError:
            self._send(503, {"message": "核心文件或运行状态暂不可用，请查询任务状态后再操作"})
        except Exception:
            self._send(500, {"message": "核心执行接口异常，请查询任务状态与脱敏日志"})


def main() -> None:
    home = load_project_environment()
    token = os.getenv("STOCK_CORE_TOKEN", "")
    if token and len(token) < 32:
        raise ValueError("STOCK_CORE_TOKEN 配置时须为至少 32 个字符的独立调用凭据")
    server = CoreServer((os.getenv("STOCK_CORE_HOST", "0.0.0.0"), int(os.getenv("STOCK_CORE_PORT", "8765"))), home, token)
    if os.getenv("STOCK_CORE_CONSOLE_LOG") == "1":
        print(f"Stock Core listening on {server.server_address[0]}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

# AI_GENERATE_END-------
