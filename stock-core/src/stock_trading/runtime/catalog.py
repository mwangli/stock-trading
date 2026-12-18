# AI_GENERATE_START-----

from __future__ import annotations

import re
from datetime import date
from typing import Any


def _parameter(name: str, label: str, kind: str = "string", **values: Any) -> dict[str, Any]:
    return {"name": name, "label": label, "type": kind, **values}


_MODEL = _parameter("model", "模型 ID")
_DATE = _parameter("date", "日期或日期范围")
_FORCE = _parameter("force", "重新生成", "boolean", default=False)
_LEVEL = _parameter("level", "数据层级", "integer", default=1, options=[1, 2, 3])
_COMMON = [
    {"action": "data-collect", "label": "增量采集", "parameters": [_DATE, _LEVEL]},
    {"action": "data-generate", "label": "更新派生数据", "parameters": [_DATE, _LEVEL]},
    {"action": "model-prepare", "label": "准备模型数据", "parameters": [_DATE, _MODEL, _FORCE]},
    {"action": "model-rank", "label": "生成完整排名", "parameters": [_DATE, _MODEL, _parameter("modelVersionId", "模型版本 ID", "integer")]},
    {"action": "model-verify-rank", "label": "验证模型排名（不交易）", "parameters": [
        _parameter("date", "验证日期", required=True), _parameter("model", "模型 ID", required=True),
        _parameter("modelVersionId", "模型版本 ID", "integer", required=True),
    ]},
    {"action": "model-activate", "label": "激活本地模型", "parameters": [_MODEL, _parameter("modelVersionId", "模型版本 ID", "integer")]},
]
_SERVER = [
    {"action": "trade-buy", "label": "执行当天买入", "parameters": []},
    {"action": "trade-sell", "label": "执行当天卖出", "parameters": []},
    {"action": "broker-check", "label": "检查券商权限", "parameters": []},
    {"action": "broker-sync", "label": "同步券商事实", "parameters": [_DATE]},
    {"action": "model-evaluate", "label": "评价已实现收益", "parameters": [_DATE]},
    {"action": "after-close", "label": "收盘数据与排名", "parameters": []},
    {"action": "order-review", "label": "同步并复盘", "parameters": []},
    {"action": "system-clean", "label": "清理过期数据", "parameters": []},
    {"action": "model-import", "label": "导入模型包（不激活）", "parameters": [
        _parameter("packageId", "已上传模型包 ID", required=True),
    ]},
]
_LOCAL = [
    {"action": "model-train", "label": "训练模型", "parameters": [_MODEL, _FORCE]},
    {"action": "model-backtests", "label": "模型毛收益回测", "parameters": [
        _MODEL, _FORCE, _parameter("capital", "研究本金", "integer", default=10000),
    ]},
    {"action": "model-stability", "label": "滚动稳定性研究", "parameters": [_MODEL, _FORCE]},
    {"action": "model-research-list", "label": "查询研究记录", "parameters": []},
    {"action": "model-export", "label": "导出选定模型交付包", "parameters": [_MODEL, _parameter("modelVersionId", "模型版本 ID", "integer")]},
    {"action": "model-research", "label": "新建完整研究", "parameters": [
        _parameter("name", "实验名称", required=True),
        _parameter("model", "模型 ID", required=True),
        _parameter("date", "研究日期范围", required=True),
        _parameter("split", "训练:验证:测试占比", default="70:15:15"),
        _parameter("capital", "研究本金", "integer", default=10000),
        _parameter("collect", "先采集所需行情", "boolean", default=False),
        _FORCE,
    ]},
]


def catalog(environment: str) -> dict[str, Any]:
    if environment not in {"local", "server"}:
        raise ValueError("运行环境必须为 local 或 server")
    return {"environment": environment, "commands": _COMMON + (_LOCAL if environment == "local" else _SERVER)}


def validate(action: str, parameters: Any, environment: str) -> dict[str, Any]:
    command = next((item for item in catalog(environment)["commands"] if item["action"] == action), None)
    if command is None:
        raise ValueError("当前环境不支持此命令")
    if not isinstance(parameters, dict):
        raise ValueError("parameters 必须是对象")
    allowed = {item["name"]: item for item in command["parameters"]}
    if set(parameters) - set(allowed):
        raise ValueError("命令包含未定义参数")
    result: dict[str, Any] = {}
    for name, field in allowed.items():
        value = parameters.get(name, field.get("default"))
        if value is None or value == "":
            if field.get("required"):
                raise ValueError(f"缺少参数：{name}")
            continue
        if field["type"] == "boolean":
            valid = isinstance(value, bool)
        elif field["type"] == "integer":
            valid = type(value) is int and value > 0
        else:
            valid = isinstance(value, str) and len(value) <= 256
        if not valid or ("options" in field and value not in field["options"]):
            raise ValueError(f"参数类型或范围无效：{name}")
        if name == "model" and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError("模型 ID 无效")
        if name == "packageId" and not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("模型包 ID 无效")
        if name == "split":
            if not re.fullmatch(r"[1-9][0-9]?:[1-9][0-9]?:[1-9][0-9]?", value) or sum(map(int, value.split(":"))) != 100:
                raise ValueError("训练、验证和测试占比必须为正整数，合计为 100")
        if name == "name" and (not value.strip() or len(value) > 80 or any(ord(character) < 32 for character in value)):
            raise ValueError("实验名称必须为 1 至 80 个可见字符")
        if name == "date" and action == "model-research":
            parts = value.split(":")
            if len(parts) != 2 or date.fromisoformat(parts[0]) >= date.fromisoformat(parts[1]):
                raise ValueError("研究必须指定开始:结束日期，结束日期须晚于开始日期")
        if name == "date":
            if action in {"model-rank", "model-verify-rank", "model-evaluate"}:
                date.fromisoformat(value)
            elif environment == "server":
                parts = value.split(":")
                if len(parts) > 2:
                    raise ValueError("日期范围无效")
                for part in parts:
                    date.fromisoformat(part)
            elif not re.fullmatch(r"(?:\d{4}-\d{2}-\d{2})(?::\d{4}-\d{2}-\d{2})?|-[1-9][0-9]*[dmy]", value):
                raise ValueError("日期表达式无效")
        result[name] = value
    return result

# AI_GENERATE_END-----
