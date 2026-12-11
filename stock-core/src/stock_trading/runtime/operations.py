# AI_GENERATE_START--

from __future__ import annotations

from datetime import date
import os
from typing import Any

from stock_trading.config import AppConfig


def execute(config: AppConfig, action: str, parameters: dict[str, Any]) -> dict[str, Any]:
    from stock_trading.commands import _parse_collect_date_expression, _parse_date_expression
    from stock_trading.market.domain import shanghai_today
    from stock_trading.research.config import all_model_specs, dataset_specs, resolve_model_spec

    today = shanghai_today()
    selected = resolve_model_spec(parameters.get("model") or config.active_model_id)
    force = parameters.get("force", False)
    value = parameters.get("date")
    if action == "data-collect":
        from stock_trading.market.workflows import collect_workflow
        start, end = _parse_collect_date_expression(value, today)
        return collect_workflow(config, start, end, level=parameters.get("level", 1))
    if action == "data-generate":
        from stock_trading.market.workflows import derive_workflow
        start, end = _parse_collect_date_expression(value, today)
        return derive_workflow(config, start, end, level=parameters.get("level", 1))
    if action == "model-prepare":
        from stock_trading.research.workflows import default_training_range, prepare_workflow
        if value:
            start, end = _parse_collect_date_expression(value, today)
        elif os.getenv("STOCK_CORE_MODE") == "server":
            from stock_trading.research.model import create_research_model
            from stock_trading.market.domain import latest_completed_trade_date, shanghai_now
            context = create_research_model(config, selected).date_range()
            if context is None:
                raise ValueError("缺少线上推理上下文，请先导入模型包或显式准备日期范围")
            start, end = context[0], latest_completed_trade_date(shanghai_now())
        else:
            start, end = default_training_range(config)
        specs = (selected,) if parameters.get("model") or os.getenv("STOCK_CORE_MODE") == "server" else dataset_specs()
        return {"items": [prepare_workflow(config, spec, start, end, force=force) for spec in specs]}
    if action == "model-rank":
        from stock_trading.research.workflows import rank_workflow
        return rank_workflow(config, selected, date.fromisoformat(value) if value else None)
    if action in {"model-train", "model-backtests", "model-stability"}:
        from stock_trading.research.workflows import run_backtest_pipeline, run_stability_evaluation, run_training_pipeline
        specs = (selected,) if parameters.get("model") else all_model_specs()
        if action == "model-stability":
            return run_stability_evaluation(config, selected, force=force)
        items = []
        for spec in specs:
            if action == "model-train":
                items.append(run_training_pipeline(config, spec, force=force))
            else:
                items.append(run_backtest_pipeline(config, spec, force=force,
                                                  capital=parameters.get("capital"), slippage_bps=0.0, order_fee=0.0))
        return {"items": items}
    if action == "model-research-list":
        from stock_trading.research.registry import list_model_research
        return list_model_research(config, limit=100)
    if action in {"trade-buy", "trade-sell", "broker-sync", "broker-check"}:
        from stock_trading.trading.workflows import sync_order_workflow, sync_permission_workflow, trading_workflow
        if action.startswith("trade-"):
            return trading_workflow(config, selected, today, "BUY" if action == "trade-buy" else "SELL")
        if action == "broker-check":
            return sync_permission_workflow(config)
        start, end = _parse_date_expression(value, today, today)
        return sync_order_workflow(config, start, end)
    if action == "model-evaluate":
        from stock_trading.research.workflows import review_workflow
        return review_workflow(config, selected, date.fromisoformat(value) if value else today)
    if action == "system-clean":
        from stock_trading.state.workflows import cleanup_workflow
        return cleanup_workflow(config, today)
    if action == "after-close":
        results: dict[str, Any] = {}
        levels = [1, 2] + ([3] if selected.data_level == "L3" else [])
        for level in levels:
            collected = execute(config, "data-collect", {"level": level})
            results[f"collect{level}"] = collected
            if collected.get("status") == "PARTIAL":
                return {"status": "PARTIAL", "steps": results}
            results[f"generate{level}"] = execute(config, "data-generate", {"level": level})
        results["prepare"] = execute(config, "model-prepare", {"model": selected.model_id})
        results["rank"] = execute(config, "model-rank", {"model": selected.model_id})
        return {"steps": results}
    if action == "order-review":
        synced = execute(config, "broker-sync", {})
        if synced.get("status") == "PARTIAL":
            return {"status": "PARTIAL", "sync": synced}
        return {"sync": synced, "review": execute(config, "model-evaluate", {})}
    if action == "model-export":
        from stock_trading.runtime.packages import export_package
        from dataclasses import replace
        return export_package(replace(config, active_model_id=selected.model_id))
    if action == "model-import":
        from stock_trading.runtime.packages import import_package
        return import_package(config, parameters["packageId"])
    raise ValueError("不支持的命令")

# AI_GENERATE_END--
