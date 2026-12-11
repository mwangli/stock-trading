# AI_GENERATE_START-

from __future__ import annotations

import argparse
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from stock_trading.runtime.catalog import catalog


def submit_legacy(arguments: list[str]) -> None:
    parser = argparse.ArgumentParser(description="提交线上固定业务任务，不直接执行交易")
    commands = parser.add_subparsers(dest="action", required=True)
    for command in catalog("server")["commands"]:
        item = commands.add_parser(command["action"], help=command["label"])
        for field in command["parameters"]:
            flag = "--package-id" if field["name"] == "packageId" else "--" + field["name"]
            if field["type"] == "boolean":
                item.add_argument(flag, dest=field["name"], action="store_true")
            else:
                item.add_argument(flag, dest=field["name"], required=field.get("required", False),
                                  type=int if field["type"] == "integer" else str)
    values = vars(parser.parse_args(arguments))
    action = values.pop("action")
    token = os.getenv("STOCK_CORE_TOKEN", "")
    if not token:
        parser.error("缺少 STOCK_CORE_TOKEN")
    payload = {"requestId": str(uuid4()), "action": action,
               "parameters": {key: value for key, value in values.items() if value is not None},
               "source": "CRON", "requestedBy": "scheduler"}
    request = Request("http://127.0.0.1:" + os.getenv("STOCK_CORE_PORT", "8765") + "/internal/command/submit",
                      data=json.dumps(payload).encode("utf-8"), method="POST",
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=15) as response:
            print(response.read().decode("utf-8"))
    except HTTPError as error:
        print(error.read().decode("utf-8"))
        raise SystemExit(1) from None
    except URLError:
        print(json.dumps({"requestId": payload["requestId"], "message": "提交结果不确定，请按 requestId 查询，勿自动重新下单"}, ensure_ascii=False))
        raise SystemExit(1) from None

# AI_GENERATE_END-
