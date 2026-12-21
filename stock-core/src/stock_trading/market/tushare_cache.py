# AI_GENERATE_START--

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from stock_trading.runtime.jobs import execution_lock

LOGGER = logging.getLogger(__name__)


class TushareCache:
    def __init__(self, home: Path, token: str) -> None:
        self._root = home / ".tmp" / "TuShareCache"
        self._token = token.strip()

    def fetch(
        self,
        api: str,
        day: date,
        params: dict[str, object],
        fields: tuple[str, ...],
    ) -> list[dict[str, object]]:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", api):
            raise ValueError("Tushare 接口名无效")
        if not self._token:
            raise ValueError("未配置 TUSHARE_TOKEN")
        if not fields or not all(
            isinstance(field, str) and field for field in fields
        ) or len(set(fields)) != len(fields):
            raise ValueError("Tushare 请求字段无效")
        try:
            params_json = json.dumps(params, ensure_ascii=False, sort_keys=True, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("Tushare 请求参数无法序列化") from None
        if self._token in params_json or '"token"' in params_json.lower():
            raise ValueError("Tushare 请求参数不得包含凭据")
        directory = self._root / api / day.isoformat()
        data_path = directory / "data.json"
        attempted_path = directory / "requested"
        with execution_lock(directory / ".lock", wait=True):
            if data_path.is_file():
                return self._read(data_path, api, day, params, fields)
            if attempted_path.exists():
                LOGGER.error("TuShare 请求缓存未完成：接口=%s；日期=%s；不允许自动重复请求", api, day)
                raise RuntimeError("Tushare 请求已尝试但缓存未完成，不允许自动重复请求")
            payload = json.dumps(
                {"api_name": api, "token": self._token, "params": params, "fields": ",".join(fields)},
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            with attempted_path.open("xb") as marker:
                marker.write(b"requested\n")
                marker.flush()
                os.fsync(marker.fileno())
            request = Request(
                "https://api.tushare.pro",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urlopen(request, timeout=60) as response:
                    result = json.load(response)
            except (HTTPError, URLError, TimeoutError, OSError, UnicodeError, ValueError) as error:
                http_status = error.code if isinstance(error, HTTPError) and type(error.code) is int else None
                reason_type = type(error.reason).__name__ if isinstance(error, URLError) else None
                LOGGER.error(
                    "TuShare 请求失败：接口=%s；日期=%s；异常类型=%s；HTTP状态码=%s；网络原因类型=%s",
                    api, day, type(error).__name__, http_status, reason_type,
                )
                raise RuntimeError("Tushare 请求失败或结果无法确认，未自动重试") from None
            if not isinstance(result, dict):
                LOGGER.error("TuShare 返回无效结果：接口=%s；日期=%s", api, day)
                raise RuntimeError(f"Tushare 接口 {api} 返回无效结果，未自动重试")
            code = result.get("code")
            if code != 0:
                error_code = str(code) if type(code) is int else "UNKNOWN"
                LOGGER.error("TuShare 接口返回错误：接口=%s；日期=%s；错误码=%s", api, day, error_code)
                raise RuntimeError(f"Tushare 接口 {api} 请求失败：错误码={error_code}，未自动重试")
            data = result.get("data")
            if not isinstance(data, dict):
                LOGGER.error("TuShare 返回数据无效：接口=%s；日期=%s", api, day)
                raise ValueError("Tushare 返回数据无效")
            response_fields = data.get("fields")
            items = data.get("items")
            if (
                not isinstance(response_fields, list)
                or any(not isinstance(field, str) for field in response_fields)
                or len(response_fields) != len(fields)
                or set(response_fields) != set(fields)
                or not isinstance(items, list)
                or any(not isinstance(item, list) or len(item) != len(fields) for item in items)
            ):
                LOGGER.error("TuShare 返回字段或数据行不完整：接口=%s；日期=%s", api, day)
                raise ValueError("Tushare 返回字段或数据行不完整")
            rows = [dict(zip(response_fields, item, strict=True)) for item in items]
            record = {
                "api": api,
                "date": day.isoformat(),
                "params": params,
                "fields": list(fields),
                "fetchedAt": datetime.now(timezone.utc).isoformat(),
                "data": rows,
            }
            try:
                serialized = json.dumps(record, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError):
                raise ValueError("Tushare 返回数据不能保存为缓存") from None
            if self._token in serialized:
                raise ValueError("Tushare 返回数据包含凭据，拒绝写入缓存")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=directory, prefix=".data-", delete=False
                ) as stream:
                    temporary = Path(stream.name)
                    stream.write(serialized)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, data_path)
            finally:
                if temporary is not None and temporary.exists():
                    temporary.unlink()
            return rows

    @staticmethod
    def _read(
        path: Path,
        api: str,
        day: date,
        params: dict[str, object],
        fields: tuple[str, ...],
    ) -> list[dict[str, object]]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            raise ValueError("Tushare 缓存无法读取，不允许自动重复请求") from None
        if (
            not isinstance(record, dict)
            or record.get("api") != api
            or record.get("date") != day.isoformat()
            or record.get("params") != params
            or record.get("fields") != list(fields)
            or not isinstance(record.get("data"), list)
            or any(not isinstance(row, dict) or set(row) != set(fields) for row in record["data"])
        ):
            raise ValueError("Tushare 缓存合同不一致或已损坏，不允许自动重复请求")
        return record["data"]


# AI_GENERATE_END--
