# AI_GENERATE_START-- ----

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import date, time

from stock_trading.broker.captcha import BaiduCaptchaSolver
from stock_trading.broker.client import ZXBrokerClient
from stock_trading.config import AppConfig
from stock_trading.market.domain import live_codes, normalize_instrument, shanghai_now, shanghai_today, trade_dates
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.research.model import create_research_model
from stock_trading.research.config import ModelSpec
from stock_trading.state.store import ORDER_ACTIVE_STATUSES, StateStore
from stock_trading.trading.execution import OrderExecutionOrchestrator
from stock_trading.trading.orchestrator import LiveTradingOrchestrator
from stock_trading.trading.post_trade import BrokerOrderSyncService, BrokerPermissionSyncService, _is_permission_denial
from stock_trading.utils.notifications import push_execution_result
from stock_trading.state.workflows import _record_task

LOGGER = logging.getLogger(__name__)



def sync_order_workflow(
    config: AppConfig,
    start_date: date,
    end_date: date,
    broker: ZXBrokerClient | None = None,
) -> dict[str, object]:
    """同步券商已成交事实和费用，并完成可闭环的 FIFO 收益。"""
    LOGGER.info("开始同步券商历史订单：日期=%s 至 %s", start_date, end_date)
    store = StateStore(config.state_db_path)
    active_broker = broker or _build_broker(config)
    with _record_task(store, "ORDER", end_date):
        account_snapshot = store.save_account_snapshot(
            active_broker.get_account()
        )
        LOGGER.info(
            "订单同步前账户快照已更新：采集时间=%s；可用资金=%s；"
            "总资产=%s；持仓市值=%s；冻结金额=%s",
            account_snapshot["captured_at"],
            account_snapshot["available_cash"],
            account_snapshot["total_assets"],
            account_snapshot["total_position"],
            account_snapshot["frozen_amount"],
        )
        result = BrokerOrderSyncService(config, store, active_broker).sync(
            start_date, end_date
        )
        result["accountSnapshot"] = account_snapshot
    LOGGER.info(
        "券商历史订单同步完成：日期=%s 至 %s；有效订单=%s；新增闭环=%s",
        start_date,
        end_date,
        result["validOrders"],
        result["settlement"]["realizedTrades"],
    )
    return result



def sync_permission_workflow(
    config: AppConfig,
    broker: ZXBrokerClient | None = None,
    resume: bool = False,
    force: bool = False,
) -> dict[str, object]:
    """对当前全部有效主板股票执行高价合法数量权限探测并逐股落库。"""
    business_date = shanghai_today()
    market_store = ParquetMarketStore(config.market_dir)
    instruments = [
        normalize_instrument(code)
        for code in live_codes(
            market_store.read_stock_basics(),
            business_date,
            include_special_boards=True,
        )
    ]
    if not instruments:
        raise ValueError("股票基础信息中没有可执行权限探测的有效股票")
    instruments = sorted(
        instruments,
        key=lambda item: (0 if item.startswith("SH68") else 1, item),
    )
    store = StateStore(config.state_db_path)
    previous_task = store.task_status("PERMISSION", business_date)
    if resume and previous_task and previous_task.get("status") == "FAILED":
        started_at = str(previous_task.get("started_at") or "")
        completed_in_run = {
            str(item["instrument"])
            for item in store.broker_stock_permissions()
            if started_at and str(item.get("updated_at") or "") >= started_at
        }
        instruments = [
            instrument for instrument in instruments if instrument not in completed_in_run
        ]
        LOGGER.info(
            "续跑上次未完成权限探测：已完成=%d；待检查=%d",
            len(completed_in_run),
            len(instruments),
        )
        if not instruments:
            return {
                "total": 0,
                "checked": 0,
                "skipped": len(completed_in_run),
                "allowed": 0,
                "denied": 0,
                "failures": [],
                "observedAt": shanghai_now().isoformat(timespec="seconds"),
            }
    active_broker = broker or _build_broker(config)
    observed_at = shanghai_now().isoformat(timespec="seconds")
    with _record_task(store, "PERMISSION", business_date):
        result = BrokerPermissionSyncService(
            config, store, active_broker
        ).sync(instruments, observed_at, force=force)
        if result["failures"]:
            raise RuntimeError(
                f"仍有 {len(result['failures'])} 只股票权限探测网络失败，请续跑补齐"
            )
    LOGGER.info(
        "逐股券商权限同步完成：总数=%d；允许=%d；拒绝=%d",
        result["total"],
        result["allowed"],
        result["denied"],
    )
    return result



def _permission_rejected(status: object, error: object) -> bool:
    message = str(error or "")
    match = re.search(r"错误码=(-?\d+)", message)
    return status == "REJECTED" and match is not None and _is_permission_denial(match.group(1), message)


def _permission_exclusions(store: StateStore, broker: ZXBrokerClient, business_date: date) -> set[str]:
    attempts = [
        row for row in store.list_order_intents()
        if row["business_date"] == business_date.isoformat() and row["side"] == "BUY"
    ]
    denied = {
        normalize_instrument(str(row["instrument"])) for row in attempts
        if _permission_rejected(row["status"], row["error_message"])
    }
    if not denied:
        return denied
    if any(row["status"] in ORDER_ACTIVE_STATUSES or row["status"] == "FILLED" for row in attempts):
        raise ValueError("存在未完成或已成交买入委托，不能切换买入目标")
    if any(normalize_instrument(str(row["instrument"])) in denied and row["status"] != "REJECTED" for row in attempts):
        raise ValueError("被拒股票存在其他委托尝试，不能确认未成交")
    for order in broker.get_today_orders():
        if order.direction == "BUY" and (order.order_time is None or order.order_time.date() == business_date):
            if int(order.filled_quantity or 0) > 0 or order.status not in {"REJECTED", "CANCELLED"}:
                raise ValueError("券商存在未终结或已成交买入委托，不能切换买入目标")
    return denied


def trading_workflow(
    config: AppConfig, spec: ModelSpec, business_date: date, side: str
) -> dict[str, object]:
    """选择实时交易目标并逐个执行，返回可供 CLI 输出的完整摘要。"""
    if side not in {"BUY", "SELL"}:
        raise ValueError("交易方向必须是 BUY 或 SELL")
    now = shanghai_now()
    strategy = spec.strategy
    if side == "BUY":
        buy_windows = (("09:30", "11:30"), ("13:00", "15:00"))
        window = next(
            (values for values in buy_windows
             if time.fromisoformat(values[0]) <= now.time() < time.fromisoformat(values[1])),
            None,
        )
        if now.date() != business_date or window is None:
            raise ValueError("买入只能在当日 09:30-11:30 或 13:00-15:00 执行")
        strategy = replace(strategy, buy_window=window)
    elif now.date() != business_date:
        raise ValueError("卖出只能处理当日交易")
    start_time, end_time = (time.fromisoformat(value) for value in (
        strategy.buy_window if side == "BUY" else strategy.sell_window
    ))
    dates = trade_dates(business_date.year)
    if business_date not in dates:
        raise ValueError(f"不是交易日: {business_date}")
    mode = f"{spec.data_level}_{side}"
    mode_name = "买入" if side == "BUY" else "卖出"
    LOGGER.info(
        "开始执行实时交易窗口：日期=%s；时段=%s；策略=%s；窗口=%d秒",
        business_date,
        mode_name,
        config.trading_execution_strategy,
        ((end_time.hour * 60 + end_time.minute) - (start_time.hour * 60 + start_time.minute)) * 60,
    )
    store = StateStore(config.state_db_path)
    broker = _build_broker(config)
    account_snapshot = store.save_account_snapshot(broker.get_account())
    LOGGER.info(
        "交易前账户快照已更新：采集时间=%s；可用资金=%s；总资产=%s；持仓市值=%s；冻结金额=%s",
        account_snapshot["captured_at"],
        account_snapshot["available_cash"],
        account_snapshot["total_assets"],
        account_snapshot["total_position"],
        account_snapshot["frozen_amount"],
    )
    model = create_research_model(config, spec)
    selector = LiveTradingOrchestrator(config, store, broker, spec.model_id, model.qlib_dir, spec.strategy)
    excluded = _permission_exclusions(store, broker, business_date) if side == "BUY" else set()
    selection = selector.select_targets(business_date, side, excluded)
    executed: list[dict[str, object]] = []
    while selection["targets"]:
        switch_candidate = False
        for target in selection["targets"]:
            target_strategy = strategy
            if side == "SELL":
                target_strategy = replace(target_strategy, sell_window=tuple(target["sellWindow"]))
            execution = OrderExecutionOrchestrator(config, store, broker, target_strategy)
            result = execution.execute_target(business_date, target)
            executed.append(result)
            push_execution_result(config, business_date, result)
            attempts = result["attempts"]
            if side == "BUY" and attempts and _permission_rejected(result["status"], attempts[-1].get("errorMessage")):
                excluded = _permission_exclusions(store, broker, business_date)
                if normalize_instrument(str(target["instrument"])) not in excluded:
                    raise ValueError("未能确认权限拒单记录，不能切换买入目标")
                LOGGER.info("券商确认股票权限不足，继续筛选下一候选：已排除=%d", len(excluded))
                switch_candidate = True
        if not switch_candidate:
            break
        selection = selector.select_targets(business_date, side, excluded)
    LOGGER.info(
        "实时交易窗口完成：目标数=%d；执行结果数=%d",
        len(selection["targets"]),
        len(executed),
    )
    post_trade_sync: dict[str, object] = {"status": "SKIPPED"}
    if any(
        result["status"] == "FILLED"
        or any(attempt["status"] != "REJECTED" for attempt in result["attempts"])
        for result in executed
    ):
        LOGGER.info("开始交易后订单同步：日期=%s；方向=%s", business_date, side)
        try:
            summary = BrokerOrderSyncService(config, store, broker).sync_today(business_date)
        except Exception as exc:
            error_type = type(exc).__name__
            post_trade_sync = {"status": "FAILED", "errorType": error_type}
            LOGGER.error("交易后订单同步失败：日期=%s；方向=%s；异常类型=%s", business_date, side, error_type)
        else:
            post_trade_sync = {"status": "SUCCESS", "summary": summary}
            LOGGER.info(
                "交易后订单同步完成：日期=%s；方向=%s；新增订单=%s；更新订单=%s",
                business_date, side, summary["insertedOrders"], summary["updatedOrders"],
            )
    return {
        "modelId": spec.model_id,
        "businessDate": business_date.isoformat(),
        "mode": mode,
        "strategy": config.trading_execution_strategy,
        "accountSnapshot": account_snapshot,
        "selection": selection,
        "executed": executed,
        "postTradeSync": post_trade_sync,
    }



def _build_broker(config: AppConfig) -> ZXBrokerClient:
    return ZXBrokerClient(config, captcha_solver=BaiduCaptchaSolver(config).solve)


# AI_GENERATE_END----------------------------------------------- -------------------------------------
# AI_GENERATE_END-- ----
