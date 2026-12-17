# AI_GENERATE_START------------------------ --------------

from __future__ import annotations

import calendar
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from time import perf_counter
from typing import Literal, TypeVar

import typer

from stock_trading.config import AppConfig, load_project_environment
from stock_trading.research.config import (
    ModelSpec,
    all_model_specs,
    dataset_specs,
    resolve_model_spec,
)
from stock_trading.utils.logging_utils import (
    configure_logging,
    log_context,
    set_log_context,
)
from stock_trading.market.domain import shanghai_today


def echo(text: object = "") -> None:
    print(text, file=sys.stdout, flush=True)


LOGGER = logging.getLogger(__name__)
T = TypeVar("T")


class CliParameterError(ValueError):
    pass


def _execute(
    command: str,
    parameters: dict[str, object],
    operation: Callable[[AppConfig], T],
    result_summary: Callable[[T], str] | None = None,
) -> T:
    project_dir = load_project_environment()
    configure_logging(project_dir)
    started_at = perf_counter()
    config: AppConfig | None = None
    with log_context(
        task=command,
        step="0/1",
        progress="-/-",
        target=command,
    ):
        try:
            config = AppConfig.from_env(project_dir=project_dir)
            LOGGER.info(
                "业务命令开始：参数=%s",
                json.dumps(parameters, ensure_ascii=False, default=str),
            )
            result = operation(config)
        except CliParameterError as error:
            LOGGER.error(
                "业务命令参数错误：耗时=%.2f 秒；原因=%s",
                perf_counter() - started_at,
                error,
            )
            raise SystemExit(2) from None
        except Exception as error:
            LOGGER.error(
                "业务命令失败：耗时=%.2f 秒；原因=%s",
                perf_counter() - started_at,
                error,
            )
            from stock_trading.utils.notifications import push_system_failure

            push_system_failure(config, command, error)
            raise SystemExit(1) from None
        except KeyboardInterrupt:
            LOGGER.warning(
                "收到 Ctrl+C，业务命令已终止：耗时=%.2f 秒",
                perf_counter() - started_at,
            )
            raise SystemExit(130) from None
        set_log_context(step="1/1", progress="-/-", target=command)
        echo(
            result_summary(result)
            if result_summary is not None
            else f"{command} 执行完成。"
        )
        LOGGER.info("业务命令完成：总耗时=%.2f 秒", perf_counter() - started_at)
        return result


def order_command(
    date_value: str | None = None,
) -> None:
    from stock_trading.trading.workflows import sync_order_workflow

    today = shanghai_today()
    start_date, end_date = _parse_date_expression(date_value, today, today)
    _execute(
        "broker-sync",
        {"date": date_value},
        lambda config: sync_order_workflow(config, start_date, end_date),
        result_summary=_summarize_order,
    )


def permission_command(force: bool = False, resume: bool = False) -> None:
    from stock_trading.trading.workflows import sync_permission_workflow

    _execute(
        "broker-check",
        {"force": force, "resume": resume},
        lambda config: sync_permission_workflow(
            config, resume=resume, force=force
        ),
        result_summary=_summarize_permission,
    )


def collect_command(
    date_value: str | None = None,
    codes_value: str | None = None,
    level: int = 1,
) -> None:
    from stock_trading.market.workflows import collect_workflow

    selected_codes = _parse_stock_codes(codes_value) if codes_value else None

    def run(config: AppConfig) -> dict[str, object]:
        today = shanghai_today()
        start, end = _parse_collect_date_expression(date_value, today)
        return collect_workflow(
            config,
            start,
            end,
            requested_codes=selected_codes,
            level=level,
        )

    result = _execute(
        "data-collect",
        {"date": date_value, "codes": codes_value, "level": level},
        run,
        result_summary=_summarize_collection,
    )
    if result.get("status") == "PARTIAL":
        raise SystemExit(1)

def prepare_command(
    date_value: str | None = None,
    force: bool = False,
    model_id: str | None = None,
) -> None:
    from stock_trading.research.workflows import (
        default_training_range,
        prepare_workflow,
    )

    def run(config: AppConfig) -> dict[str, object]:
        if date_value is None:
            start_date, end_date = default_training_range(config)
        else:
            latest = shanghai_today()
            start_date, end_date = _parse_date_expression(date_value, latest, latest)
        specs = dataset_specs()
        if model_id is not None:
            selected = _resolve_model(model_id)
            specs = tuple(
                spec for spec in specs if spec.dataset_id == selected.dataset_id
            )
        items = [
            prepare_workflow(config, spec, start_date, end_date, force=force)
            for spec in specs
        ]
        return {
            "items": items,
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
        }

    _execute(
        "model-prepare",
        {"date": date_value, "force": force, "model": model_id},
        run,
        result_summary=_summarize_preparation,
    )

def generate_command(
    date_value: str | None = None,
    level: int | None = None,
) -> None:
    from stock_trading.research.workflows import default_training_range
    from stock_trading.market.workflows import derive_workflow

    def run(config: AppConfig) -> dict[str, object]:
        latest = shanghai_today()
        if date_value is None:
            start, end = default_training_range(config)
        else:
            start, end = _parse_date_expression(date_value, latest, latest)
        return derive_workflow(config, start, end, level=level)

    _execute(
        "data-generate",
        {"date": date_value, "level": level},
        run,
        result_summary=lambda result: (
            f"派生数据生成完成：日期 {result['startDate']} 至 {result['endDate']}，"
            f"研究股票 {result['researchCodes']} 只"
        ),
    )

def train_command(
    force: bool = False,
    model_id: str | None = None,
) -> None:
    from stock_trading.research.workflows import run_training_pipeline

    def run(config: AppConfig) -> dict[str, object]:
        specs = tuple(spec for spec in all_model_specs() if spec.training_objective != "direction")
        if model_id is not None:
            specs = (_resolve_model(model_id),)
        items: list[dict[str, object]] = []
        errors: dict[str, str] = {}
        for spec in specs:
            try:
                items.append(
                    run_training_pipeline(
                        config,
                        spec,
                        force=force,
                    )
                )
            except Exception as error:
                errors[spec.model_id] = str(error)
                LOGGER.error("模型批量训练失败：模型=%s；原因=%s", spec.model_id, error)
        return {
            "status": "PARTIAL" if errors else "SUCCESS",
            "items": items,
            "errors": errors,
        }

    result = _execute(
        "model-train",
        {
            "force": force,
            "model": model_id,
        },
        run,
        result_summary=_summarize_training,
    )
    if result.get("status") == "PARTIAL":
        raise SystemExit(1)


def backtests_command(
    force: bool = False,
    model_id: str | None = None,
    backtest_id: str | None = None,
    retain_rank_limit: int | None = None,
    fallback_retain_rank_limit: int = 20,
    rank_grace_days: int = 1,
    max_holding_days: int | None = None,
    capital: int | None = None,
    slippage_bps: float = 0.0,
    order_fee: float | None = None,
    config_path: str | None = None,
) -> None:
    from stock_trading.research.workflows import run_backtest_pipeline

    def run(config: AppConfig) -> dict[str, object]:
        batch: dict[str, object] = {}
        if config_path:
            batch = json.loads(Path(config_path).read_text(encoding="utf-8"))
        configured_models = batch.get("modelIds")
        specs = tuple(spec for spec in all_model_specs() if spec.training_objective != "direction") if not configured_models else tuple(
            resolve_model_spec(str(value)) for value in configured_models
        )
        if model_id is not None:
            specs = (_resolve_model(model_id),)
        strategies = batch.get("strategies") or [{}]
        items: list[dict[str, object]] = []
        errors: dict[str, str] = {}
        for spec in specs:
            for strategy in strategies:
                try:
                    strategy = dict(strategy)
                    items.append(
                        run_backtest_pipeline(
                            config,
                            spec,
                            force=force,
                            backtest_id=backtest_id,
                            retain_rank_limit=strategy.get(
                                "retainRankLimit", retain_rank_limit
                            ),
                            fallback_retain_rank_limit=int(
                                strategy.get(
                                    "fallbackRetainRankLimit",
                                    fallback_retain_rank_limit,
                                )
                            ),
                            rank_grace_days=int(strategy.get("rankGraceDays", rank_grace_days)),
                            max_holding_days=(
                                None
                                if strategy.get("maxHoldingDays", max_holding_days) is None
                                else int(strategy.get("maxHoldingDays", max_holding_days))
                            ),
                            capital=(
                                None
                                if strategy.get("capital", capital) is None
                                else int(strategy.get("capital", capital))
                            ),
                            slippage_bps=float(
                                strategy.get("slippageBps", slippage_bps)
                            ),
                            order_fee=(
                                None
                                if strategy.get("orderFee", order_fee) is None
                                else float(strategy.get("orderFee", order_fee))
                            ),
                        )
                    )
                except Exception as error:
                    key = f"{spec.model_id}:{strategy}"
                    errors[key] = str(error)
                    LOGGER.error("模型回测失败：模型=%s；原因=%s", key, error)
        return {
            "status": "PARTIAL" if errors else "SUCCESS",
            "items": items,
            "errors": errors,
        }

    result = _execute(
        "model-backtests",
        {
            "force": force,
            "model": model_id,
            "backtestId": backtest_id,
            "retainRankLimit": retain_rank_limit,
            "fallbackRetainRankLimit": fallback_retain_rank_limit,
            "rankGraceDays": rank_grace_days,
            "maxHoldingDays": max_holding_days,
            "capital": capital,
            "slippageBps": slippage_bps,
            "orderFee": order_fee,
        },
        run,
        result_summary=lambda value: (
            f"模型回测完成：成功={len(value['items'])}；失败={len(value['errors'])}"
        ),
    )
    if result.get("status") == "PARTIAL":
        raise SystemExit(1)

def rank_command(
    prediction_date: str | None = None,
    model_id: str | None = None,
) -> None:
    from stock_trading.research.workflows import rank_workflow

    business_date = _parse_date(prediction_date) if prediction_date else None
    _execute(
        "model-rank",
        {"date": prediction_date, "model": model_id},
        lambda config: rank_workflow(
            config,
            _resolve_model(model_id) if model_id else _resolve_active_model(config),
            business_date,
        ),
        result_summary=_summarize_rank,
    )


def stability_command(force: bool = False, model_id: str | None = None) -> None:
    from stock_trading.research.workflows import run_stability_evaluation

    def run(config: AppConfig) -> dict[str, object]:
        spec = _resolve_model(model_id) if model_id else _resolve_active_model(config)
        return run_stability_evaluation(config, spec, force=force)

    _execute(
        "model-stability",
        {"force": force, "model": model_id},
        run,
        result_summary=lambda value: (
            f"滚动稳定性评估完成：窗口={value['windowCount']}；"
            f"联合通过={value['jointPassedWindows']}；结论={value['decision']}"
        ),
    )


def research_command(
    *,
    config_path: str | None = None,
    archive_path: str | None = None,
    history_export: str | None = None,
    search: str | None = None,
    list_runs: bool = False,
    show_id: str | None = None,
    compare_ids: str | None = None,
    import_history: bool = False,
    force: bool = False,
    limit: int = 50,
) -> None:
    from stock_trading.research.registry import (
        archive_model_research,
        compare_model_research,
        import_research_history,
        list_model_research,
        run_model_research,
        show_model_research,
    )

    action_count = sum(
        (
            config_path is not None,
            archive_path is not None,
            history_export is not None,
            search is not None,
            list_runs,
            show_id is not None,
            compare_ids is not None,
            import_history,
        )
    )
    if action_count != 1:
        raise CliParameterError(
            "--config、--archive、--history-export、--search、--list、--show、--compare、--import-history 必须且只能选择一个"
        )

    if search is not None and not search.strip():
        raise CliParameterError("研究检索关键词不能为空")

    def run(config: AppConfig) -> dict[str, object]:
        if config_path is not None:
            return run_model_research(config, Path(config_path), force=force)
        if archive_path is not None:
            return archive_model_research(config, Path(archive_path))
        if history_export is not None:
            from stock_trading.research.history_archive import export_history_archives
            return export_history_archives(config, Path(history_export))
        if search is not None:
            return list_model_research(config, limit=limit, keyword=search.strip())
        if list_runs:
            return list_model_research(config, limit=limit)
        if show_id is not None:
            return show_model_research(config, show_id)
        if compare_ids is not None:
            research_ids = [
                value.strip() for value in compare_ids.split(",") if value.strip()
            ]
            return compare_model_research(config, research_ids)
        return import_research_history(config)

    result = _execute(
        "model-research",
        {
            "config": config_path,
            "archive": archive_path,
            "historyExport": history_export,
            "search": search is not None,
            "list": list_runs,
            "show": show_id,
            "compare": compare_ids,
            "importHistory": import_history,
            "force": force,
            "limit": limit,
        },
        run,
        result_summary=lambda value: (
            f"模型研究操作完成：状态={value.get('status', 'SUCCESS')}"
        ),
    )
    echo(json.dumps(result, ensure_ascii=False, indent=2, default=str))

def settle_command(trade_type: str) -> None:
    from stock_trading.trading.workflows import trading_workflow

    if trade_type not in {"B", "S"}:
        raise CliParameterError("交易方向只能是 B 或 S")
    side = "BUY" if trade_type == "B" else "SELL"
    business_date = shanghai_today()
    _execute(
        f"trade-{side.lower()}",
        {"side": side, "businessDate": business_date.isoformat()},
        lambda config: trading_workflow(
            config, _resolve_active_model(config), business_date, side
        ),
        result_summary=_summarize_trading,
    )

def review_command(business_date: str | None = None) -> None:
    from stock_trading.research.workflows import review_workflow

    target_date = _business_date(business_date)
    _execute(
        "model-evaluate",
        {"date": business_date},
        lambda config: review_workflow(
            config, _resolve_active_model(config), target_date
        ),
        result_summary=_summarize_review,
    )

def clean_command(
    reference_date: str | None = None,
) -> None:
    from stock_trading.state.workflows import cleanup_workflow

    target_date = _business_date(reference_date)
    _execute(
        "system-clean",
        {"date": reference_date},
        lambda config: cleanup_workflow(config, target_date),
        result_summary=_summarize_cleanup,
    )


def sync_command(
    pull: bool = False,
    push: bool = False,
    force: bool = False,
    scope: str | None = None,
) -> None:
    from stock_trading.state.data_sync import sync_data

    if pull == push:
        raise CliParameterError("必须且只能指定 --pull 或 --push")
    if force and not push:
        raise CliParameterError("--force 仅用于 --push")
    result = _execute(
        "system-push" if push else "system-pull",
        {
            "pull": pull,
            "push": push,
            "force": force,
            "scope": scope,
        },
        lambda config: sync_data(config, pull=pull, push=push, force=force, scope=scope),
        result_summary=_summarize_sync,
    )
    if result.get("status") == "PARTIAL":
        raise SystemExit(1)


def _business_date(value: str | None) -> date:
    return (
        _parse_date(value)
        if value
        else shanghai_today()
    )


def _resolve_active_model(config: AppConfig) -> ModelSpec:
    return _resolve_model(config.active_model_id)


def _resolve_model(value: str | None) -> ModelSpec:
    try:
        return resolve_model_spec(value)
    except ValueError as error:
        raise CliParameterError(str(error)) from None


def _parse_date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise CliParameterError(
            f"日期格式错误：{value}；请使用 YYYY-MM-DD，例如 2026-10-31"
        )
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise CliParameterError(f"日期无效：{value}；请检查年月日是否存在") from None


def _parse_date_expression(
    value: str | None,
    default_start: date,
    default_end: date,
) -> tuple[date, date]:
    if value is None:
        return default_start, default_end
    normalized = value.strip()
    parts = normalized.split(":")
    example = "正确示例：--date 2025-10-10 或 --date 2025-10-10:2025-10-30"
    if len(parts) not in {1, 2} or any(not part for part in parts):
        raise CliParameterError(f"日期参数格式错误：{value}；{example}")
    try:
        start_date = _parse_date(parts[0])
        end_date = _parse_date(parts[1]) if len(parts) == 2 else start_date
    except CliParameterError as error:
        raise CliParameterError(f"{error}；{example}") from None
    if end_date < start_date:
        raise CliParameterError(
            f"日期范围错误：结束日期 {end_date} 不能早于开始日期 {start_date}；{example}"
        )
    return start_date, end_date


def _parse_collect_date_expression(
    value: str | None,
    today: date,
) -> tuple[date, date]:
    if value is not None:
        relative = re.fullmatch(r"-(\d+)([ymd])", value.strip(), re.IGNORECASE)
        if relative is not None:
            amount = int(relative.group(1))
            unit = relative.group(2).lower()
            try:
                if unit == "d":
                    start = today - timedelta(days=amount)
                else:
                    months = amount * (12 if unit == "y" else 1)
                    month_index = today.year * 12 + today.month - 1 - months
                    year, month_index = divmod(month_index, 12)
                    month = month_index + 1
                    day = min(today.day, calendar.monthrange(year, month)[1])
                    start = date(year, month, day)
            except (OverflowError, ValueError):
                raise CliParameterError(f"相对日期超出支持范围：{value}") from None
            return start, today
    return _parse_date_expression(value, today, today)

def _parse_stock_code(value: str) -> str:
    normalized = value.strip().lower()
    if re.fullmatch(r"\d{6}", normalized):
        if normalized.startswith("6"):
            normalized = f"sh.{normalized}"
        elif normalized.startswith(("0", "3")):
            normalized = f"sz.{normalized}"
    if not re.fullmatch(r"(?:sh|sz)\.\d{6}", normalized):
        raise CliParameterError(
            f"股票代码格式错误：{value}；示例：600000、sh.600000 或 sz.000001"
        )
    return normalized


def _parse_stock_codes(value: str) -> list[str]:
    raw_codes = [item.strip() for item in value.split(",") if item.strip()]
    if not raw_codes:
        raise CliParameterError("股票代码列表不能为空")
    return list(dict.fromkeys(_parse_stock_code(code) for code in raw_codes))


def _summarize_order(result: dict[str, object]) -> str:
    account_snapshot = dict(result["accountSnapshot"])
    settlement = dict(result["settlement"])
    return (
        f"券商账户及订单同步完成：账户采集时间 "
        f"{account_snapshot['captured_at']}，日期 "
        f"{result['startDate']} 至 {result['endDate']}，"
        f"有效订单 {result['validOrders']} 条，新增 {result['insertedOrders']} 条，"
        f"更新 {result['updatedOrders']} 条，新增闭环 "
        f"{settlement.get('realizedTrades', 0)} 条，未匹配卖出 "
        f"{settlement.get('unmatchedSellQuantity', 0)} 股。"
    )


def _summarize_permission(result: dict[str, object]) -> str:
    return (
        f"交易权限同步完成：总数 {result['total']}，本次检查 "
        f"{result['checked']}，跳过 {result['skipped']}，允许 "
        f"{result['allowed']}，拒绝 {result['denied']}。"
    )


def _summarize_collection(result: dict[str, object]) -> str:
    type_names = {
        "ensure_stock_info": "股票基础信息",
        "daily": "日线数据",
        "minute5": "5 分钟数据",
        "minute1": "统一 1 分钟数据",
    }
    details = []
    for name, value in dict(result["collection"]).items():
        item = dict(value)
        label = type_names.get(name, name)
        if item.get("status") == "FAILED":
            details.append(f"{label}失败：{item.get('error', '-')}")
        elif item.get("skipped"):
            details.append(f"{label}已有完整数据，已跳过")
        else:
            details.append(
                f"{label}采集成功，质量"
                f"{_format_quality(item.get('dataQuality'))}"
            )
    status = "部分完成" if result.get("status") == "PARTIAL" else "完成"
    return (
        f"数据采集{status}：日期 {result['startDate']} 至 {result['endDate']}；"
        + "；".join(details)
        + "。"
    )


def _summarize_preparation(result: dict[str, object]) -> str:
    items = list(result.get("items") or [])
    modes = ", ".join(
        f"{item.get('modelId', item.get('datasetId', '-'))}:{dict(item.get('qlib') or {}).get('mode', '-')}"
        for item in items
    ) or "无"
    return (
        f"Qlib 数据准备完成：数据集 {len(items)} 个，"
        f"日期 {result.get('startDate', '-')} 至 {result.get('endDate', '-')}，"
        f"状态 {modes}"
    )

def _summarize_training(result: dict[str, object]) -> str:
    items = list(result.get("items") or [])
    errors = dict(result.get("errors") or {})
    completed = ", ".join(str(item.get("modelId", "-")) for item in items) or "无"
    summary = f"模型批量训练完成：成功或复用 {len(items)} 个，模型={completed}"
    if errors:
        summary += "；失败=" + ", ".join(f"{key}: {value}" for key, value in errors.items())
    return summary

def _summarize_rank(result: dict[str, object]) -> str:
    prediction = dict(result["prediction"])
    candidates = ", ".join(
        f"{item.get('stableRank')}:{item.get('instrument')}"
        for item in prediction.get("leadingRanks", [])
    ) or "无"
    return (
        f"横截面排名完成：模型 {result['modelId']}，日期 "
        f"{prediction.get('predictionDate', '-')}，评分 "
        f"{prediction.get('universeRows', 0)} 只，排名 "
        f"{prediction.get('rankingRows', 0)} 只，前列排名 {candidates}。"
    )


def _summarize_trading(result: dict[str, object]) -> str:
    selection = dict(result["selection"])
    mode = {
        "AFTERNOON_BUY": "下午买入",
        "AFTERNOON_SELL": "下午卖出",
        "MORNING_SELL": "上午卖出",
    }.get(str(result["mode"]), str(result["mode"]))
    return (
        f"交易窗口执行完成：日期 {result['businessDate']}，模型 "
        f"{result['modelId']}，模式 {mode}，目标 "
        f"{len(selection.get('targets', []))} 个，执行结果 "
        f"{len(result.get('executed', []))} 个。"
    )


def _summarize_review(result: dict[str, object]) -> str:
    profit = dict(result["profit"])
    decision = dict(result["decision"])
    fees = float(profit.get("buy_fees") or 0) + float(
        profit.get("sell_fees") or 0
    )
    return (
        f"交易复盘完成：日期 {result['businessDate']}，闭环交易 "
        f"{profit.get('trade_count', 0)} 条，毛损益 "
        f"{_format_amount(profit.get('gross_pnl'))} 元，费用 "
        f"{_format_amount(fees)} 元，净损益 "
        f"{_format_amount(profit.get('net_pnl'))} 元，"
        f"模型判断 {decision.get('decision', '-')}，原因 "
        f"{decision.get('reason', '-')}。"
    )


def _summarize_cleanup(result: dict[str, object]) -> str:
    market = dict(result["market"])
    state = dict(result["state"])
    storage = dict(result.get("storage") or {})
    return (
        f"数据清理完成：基准日期 {result['referenceDate']}，处理分钟股票 "
        f"{market.get('codes', 0)} 只，删除分钟原始数据 "
        f"{market.get('deletedRawRows', 0)} 行、聚合数据 "
        f"{market.get('deletedSummaryRows', 0)} 行，SQLite 删除 "
        f"{state.get('deletedRows', 0)} 条，释放空间 "
        f"{_format_bytes(storage.get('releasedBytes'))}。"
    )


def _summarize_sync(result: dict[str, object]) -> str:
    operations = list(result.get("operations", []))
    direction_names = {"pull": "拉取", "push": "推送"}
    scopes = "，".join(
        f"{direction_names.get(str(item.get('direction')), item.get('direction'))}"
        f" {item.get('scope')}={item.get('status', 'SUCCESS')}"
        for item in operations
        if isinstance(item, dict)
    ) or "无"
    status = "部分完成" if result.get("status") == "PARTIAL" else "完成"
    return f"数据同步{status}：操作 {len(operations)} 项；{scopes}。"


def _format_quality(value: object) -> str:
    if not isinstance(value, dict):
        return "无质量数据"
    if "valid" in value:
        return "有效" if value["valid"] else "无效"
    return (
        f"{value.get('usableCodes', 0)}/{value.get('expectedCodes', 0)}"
        f"({_format_percent(value.get('coverageRate'))})"
    )


def _format_amount(value: object) -> str:
    return "-" if value is None else f"{float(value):,.2f}"


def _format_percent(value: object) -> str:
    return "-" if value is None else f"{float(value) * 100:.2f}%"


def _format_bytes(value: object) -> str:
    if value is None:
        return "-"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024
    return "-"


SyncScope = Literal[
    "deployment", "market", "research", "prepared", "model", "backtest", "state"
]
HELP_CONTEXT = {"help_option_names": ["-h", "--help"]}


app = typer.Typer(
    name="stock",
    help="A 股 T+1 数据、模型、交易和运行维护命令。",
    no_args_is_help=True,
    add_completion=True,
    context_settings=HELP_CONTEXT,
)

@app.command("data-collect")
def data_collect(
    date_value: str | None = typer.Option(
        None,
        "--date",
        help="采集日期、日期范围或相对日期（如 -3y、-2m、-23d），默认当天。",
    ),
    codes_value: str | None = typer.Option(
        None, "--codes", help="股票代码，逗号分隔，默认全市场。"
    ),
    level: int = typer.Option(
        1,
        "--level",
        help="数据层级：1=日线，2=五分钟线，3=统一一分钟线。",
    ),
) -> None:
    """按数据层级幂等采集股票基础信息、日线和统一分钟原始行情。"""
    collect_command(date_value, codes_value, level)


@app.command("data-generate")
def data_generate(
    date_value: str | None = typer.Option(
        None, "--date", help="生成日期或日期范围，默认训练历史范围。"
    ),
    level: int | None = typer.Option(
        None,
        "--level",
        help="数据层级：1=日线，2=五分钟线，3=统一一分钟线；默认全部。",
    ),
) -> None:
    """从原始数据生成派生数据。"""
    generate_command(date_value, level)


@app.command("model-prepare")
def model_prepare(
    date_value: str | None = typer.Option(
        None, "--date", help="准备日期或日期范围，默认训练历史范围。"
    ),
    force: bool = typer.Option(False, "--force", help="强制准备。"),
    model_id: str | None = typer.Option(
        None, "--model", help="只准备指定模型的数据集，默认全部。"
    ),
) -> None:
    """准备模型所需的 Qlib 数据集。"""
    prepare_command(date_value, force, model_id)


@app.command("model-train")
def model_train(
    force: bool = typer.Option(False, "--force", help="强制训练。"),
    model_id: str | None = typer.Option(
        None, "--model", help="只训练指定模型，默认全部。"
    ),
) -> None:
    """只训练已准备好的模型；默认不执行回测。"""
    train_command(force, model_id)


@app.command("model-backtests")
def model_backtests(
    force: bool = typer.Option(False, "--force", help="强制重新回测。"),
    model_id: str | None = typer.Option(
        None, "--model", help="只回测指定模型，默认全部。"
    ),
    backtest_id: str | None = typer.Option(
        None, "--backtest-id", help="指定回测实验 ID；省略时按合同自动生成。"
    ),
    retain_rank_limit: int | None = typer.Option(None, "--retain-rank-limit"),
    fallback_retain_rank_limit: int = typer.Option(
        20, "--fallback-retain-rank-limit"
    ),
    rank_grace_days: int = typer.Option(1, "--rank-grace-days"),
    max_holding_days: int | None = typer.Option(None, "--max-holding-days"),
    capital: int | None = typer.Option(None, "--capital"),
    slippage_bps: float = typer.Option(0.0, "--slippage-bps"),
    order_fee: float | None = typer.Option(None, "--order-fee"),
    config_path: str | None = typer.Option(None, "--config"),
) -> None:
    """只执行已训练模型的回测，不准备数据或训练模型。"""
    backtests_command(
        force,
        model_id,
        backtest_id,
        retain_rank_limit,
        fallback_retain_rank_limit,
        rank_grace_days,
        max_holding_days,
        capital,
        slippage_bps,
        order_fee,
        config_path,
    )


@app.command("model-rank")
def model_rank(
    date_value: str | None = typer.Option(None, "--date", help="排名日期。"),
    model_id: str | None = typer.Option(
        None, "--model", help="指定模型，默认当前激活模型。"
    ),
) -> None:
    """使用指定模型生成完整横截面排名。"""
    rank_command(date_value, model_id)


@app.command("model-evaluate")
def model_evaluate(
    business_date: str | None = typer.Option(
        None, "--date", help="评估日期，默认当天。"
    ),
) -> None:
    """评估已实现交易收益并判断是否需要重训。"""
    review_command(business_date)


@app.command("model-stability")
def model_stability(
    force: bool = typer.Option(False, "--force", help="强制重新生成全部滚动窗口。"),
    model_id: str | None = typer.Option(
        None, "--model", help="指定模型，默认当前激活模型。"
    ),
) -> None:
    """执行 24/6/6 月、每 3 个月滚动的模型稳定性评估。"""
    stability_command(force, model_id)


@app.command("model-research")
def model_research(
    config_path: str | None = typer.Option(
        None, "--config", help="执行一份模型研究 JSON 配置。"
    ),
    archive_path: str | None = typer.Option(
        None, "--archive", help="登记已完成或中断研究的 JSON 档案，不执行训练。"
    ),
    history_export: str | None = typer.Option(
        None, "--history-export", help="只读盘点历史研究并生成不覆盖的元数据文件。"
    ),
    search: str | None = typer.Option(None, "--search", help="按关键词检索研究档案。"),
    list_runs: bool = typer.Option(False, "--list", help="列出最近研究记录。"),
    show_id: str | None = typer.Option(None, "--show", help="查看研究详情。"),
    compare_ids: str | None = typer.Option(
        None, "--compare", help="比较逗号分隔的研究 ID。"
    ),
    import_history: bool = typer.Option(
        False, "--import-history", help="幂等导入既有回测和滚动评估制品。"
    ),
    force: bool = typer.Option(False, "--force", help="忽略同配置成功记录并重新执行。"),
    limit: int = typer.Option(50, "--limit", min=1, max=500),
) -> None:
    """统一执行、登记、查询和比较模型研究。"""
    research_command(
        config_path=config_path,
        archive_path=archive_path,
        history_export=history_export,
        search=search,
        list_runs=list_runs,
        show_id=show_id,
        compare_ids=compare_ids,
        import_history=import_history,
        force=force,
        limit=limit,
    )


@app.command("model-direction-study")
def model_direction_study(
    output: Path = typer.Option(..., "--output", help="新的方向研究制品目录，禁止覆盖。"),
    start: str = typer.Option(..., "--start", help="信号开始日期 YYYY-MM-DD。"),
    end: str = typer.Option(..., "--end", help="信号结束日期 YYYY-MM-DD。"),
    prepared_dir: Path = typer.Option(Path("data/models/prepared/L1_daily"), "--prepared-dir"),
    market_dir: Path = typer.Option(Path("data/market"), "--market-dir"),
    sample_size: int | None = typer.Option(None, "--sample-size", min=1, help="研究起始日有效股票的固定样本数。"),
    qlib_workers: int = typer.Option(2, "--qlib-workers", help="Qlib worker 数量：1 或 2。"),
    train_threads: int = typer.Option(2, "--train-threads", help="LightGBM 线程数量：2、4 或 8。"),
) -> None:
    """独立训练和评价下一交易日方向概率，不激活模型。"""
    from stock_trading.research.direction_study import run_direction_study

    run_direction_study(
        prepared_dir.resolve(), market_dir.resolve(), output.resolve(),
        date.fromisoformat(start), date.fromisoformat(end), sample_size=sample_size,
        qlib_workers=qlib_workers, train_threads=train_threads,
    )
    echo(json.dumps({"artifactPath": str(output.resolve())}, ensure_ascii=False))


@app.command("model-direction-windows")
def model_direction_windows(
    output: Path = typer.Option(..., "--output", help="新的滚动研究制品目录，禁止覆盖。"),
    first_start: str = typer.Option(..., "--first-start", help="第一窗口开始日期 YYYY-MM-DD。"),
    first_end: str = typer.Option(..., "--first-end", help="第一窗口结束日期 YYYY-MM-DD。"),
    second_start: str = typer.Option(..., "--second-start", help="第二窗口开始日期 YYYY-MM-DD。"),
    second_end: str = typer.Option(..., "--second-end", help="第二窗口结束日期 YYYY-MM-DD。"),
    prepared_dir: Path = typer.Option(Path("data/models/prepared/L1_daily"), "--prepared-dir"),
    market_dir: Path = typer.Option(Path("data/market"), "--market-dir"),
    sample_size: int | None = typer.Option(None, "--sample-size", min=1),
    qlib_workers: int = typer.Option(2, "--qlib-workers"),
    train_threads: int = typer.Option(2, "--train-threads"),
) -> None:
    """复用日线特征依次评价两个独立方向研究窗口。"""
    from stock_trading.research.direction_study import run_direction_windows

    run_direction_windows(
        prepared_dir.resolve(), market_dir.resolve(), output.resolve(),
        [(date.fromisoformat(first_start), date.fromisoformat(first_end)),
         (date.fromisoformat(second_start), date.fromisoformat(second_end))],
        sample_size=sample_size, qlib_workers=qlib_workers, train_threads=train_threads,
    )
    echo(json.dumps({"artifactPath": str(output.resolve())}, ensure_ascii=False))


@app.command("model-direction-predict")
def model_direction_predict(
    model_dir: Path = typer.Option(..., "--model-dir", help="方向研究模型目录。"),
    output: Path = typer.Option(..., "--output", help="新的预测 Parquet 文件，禁止覆盖。"),
    signal_date: str = typer.Option(..., "--date", help="收盘信号日期 YYYY-MM-DD。"),
    prepared_dir: Path = typer.Option(Path("data/models/prepared/L1_daily"), "--prepared-dir"),
) -> None:
    """使用已冻结的研究模型生成指定日期的方向概率。"""
    from stock_trading.research.direction_study import predict_direction

    predict_direction(
        prepared_dir.resolve(), model_dir.resolve(), output.resolve(), date.fromisoformat(signal_date),
    )
    echo(json.dumps({"artifactPath": str(output.resolve())}, ensure_ascii=False))


@app.command("model-candidates")
def model_candidates(
    output: Path = typer.Option(..., "--output", help="新的研究制品目录，禁止覆盖。"),
    start: str = typer.Option(..., "--start", help="信号开始日期 YYYY-MM-DD。"),
    end: str = typer.Option(..., "--end", help="信号结束日期 YYYY-MM-DD。"),
    prepared_dir: Path = typer.Option(Path("data/models/prepared/L1_daily"), "--prepared-dir"),
    market_dir: Path = typer.Option(Path("data/market"), "--market-dir"),
    rolling: bool = typer.Option(True, "--rolling/--no-rolling", help="执行无重叠的滚动研究。"),
) -> None:
    """隔离比较方向、原始收益、XGBoost 与 GRU，不登记或激活模型。"""
    from stock_trading.research.candidates import run_candidate_study

    result = run_candidate_study(
        prepared_dir.resolve(), market_dir.resolve(), output.resolve(),
        date.fromisoformat(start), date.fromisoformat(end), rolling=rolling,
    )
    echo(json.dumps({"artifactPath": str(output.resolve()), "decision": result["decision"]}, ensure_ascii=False))


@app.command("model-r2a")
def model_r2a(
    output: Path = typer.Option(..., "--output", help="新的 R2-A 研究制品目录，禁止覆盖。"),
    start: str = typer.Option(..., "--start", help="信号开始日期 YYYY-MM-DD。"),
    end: str = typer.Option(..., "--end", help="信号结束日期 YYYY-MM-DD。"),
    prepared_dir: Path = typer.Option(Path("data/models/prepared/L1_daily"), "--prepared-dir"),
    market_dir: Path = typer.Option(Path("data/market"), "--market-dir"),
    rolling: bool = typer.Option(True, "--rolling/--no-rolling", help="执行无重叠的滚动研究。"),
) -> None:
    """隔离评估可成交概率、条件收益及联合排序，不登记或激活模型。"""
    from stock_trading.research.r2a_study import run_r2a_study

    result = run_r2a_study(
        prepared_dir.resolve(), market_dir.resolve(), output.resolve(),
        date.fromisoformat(start), date.fromisoformat(end), rolling=rolling,
    )
    echo(json.dumps({"artifactPath": str(output.resolve()), "decision": result["decision"]}, ensure_ascii=False))


@app.command("trade-buy")
def trade_buy() -> None:
    """使用当前模型执行买入。"""
    settle_command("B")


@app.command("trade-sell")
def trade_sell() -> None:
    """使用当前模型执行卖出。"""
    settle_command("S")


@app.command("broker-check")
def broker_permissions(
    force: bool = typer.Option(
        False, "--force", help="重新探测全部股票，不跳过当天已有结果。"
    ),
    resume: bool = typer.Option(
        False, "--resume", help="续跑上次闭市或中断后尚未完成的股票。"
    ),
) -> None:
    """逐股检查交易权限。"""
    permission_command(force, resume)


@app.command("broker-sync")
def broker_orders(
    date_value: str | None = typer.Option(
        None, "--date", help="订单同步日期或日期范围。"
    ),
) -> None:
    """同步账户快照、历史订单和成交事实。"""
    order_command(date_value)


@app.command("system-pull")
def system_pull(
    scope: SyncScope | None = typer.Option(
        None, "--scope", help="只同步一个范围，省略时沿用默认范围。"
    ),
) -> None:
    """从服务器拉取运行数据。"""
    sync_command(pull=True, scope=scope)


@app.command("system-push")
def system_push(
    scope: SyncScope | None = typer.Option(
        None, "--scope", help="只同步一个范围，省略时沿用默认范围。"
    ),
    force: bool = typer.Option(
        False, "--force", help="同时覆盖服务器 state。"
    ),
) -> None:
    """向服务器推送运行数据。"""
    sync_command(push=True, force=force, scope=scope)


@app.command("system-clean")
def system_clean(
    reference_date: str | None = typer.Option(
        None, "--date", help="清理基准日期，默认当天。"
    ),
) -> None:
    """清理超过保留期的数据和已终结状态。"""
    clean_command(reference_date)


def main() -> None:
    os.environ["STOCK_CORE_MODE"] = "local"
    if not sys.argv[1:] or any(value in {"--help", "-h", "--show-completion", "--install-completion"} for value in sys.argv[1:]):
        app()
        return
    from stock_trading.runtime.jobs import BusyError, execution_lock
    try:
        with execution_lock(load_project_environment() / "data/state/scheduler.lock"):
            app()
    except BusyError as error:
        echo(str(error))
        raise SystemExit(1) from None


# AI_GENERATE_END------------------------ --------------
