# AI_GENERATE_START ---------

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR

from stock_trading.broker.models import FiveLevelQuote
from stock_trading.config import FIXED_TIME_URGENCY_STRATEGY
from stock_trading.market.domain import normalize_instrument

LOT_SIZE = 100


@dataclass(frozen=True)
class ExecutionPriceDecision:
    """固定时间紧迫度策略的一次实时定价结果。"""

    strategy: str
    stage: str
    price_level: str
    price: Decimal


def select_execution_price(
    quote: FiveLevelQuote,
    side: str,
    elapsed_seconds: float,
    window_seconds: float,
    passive_fraction: float,
    normal_fraction: float,
) -> ExecutionPriceDecision:
    """按执行窗口剩余时间，从被动报价逐步切换到主动报价。"""
    if side not in {"BUY", "SELL"}:
        raise ValueError(f"不支持的交易方向: {side}")
    progress = min(1.0, max(0.0, elapsed_seconds / max(window_seconds, 1.0)))
    if progress < passive_fraction:
        stage = "PATIENT"
        level = "BID3" if side == "BUY" else "ASK3"
        price = quote.bids[2] if side == "BUY" else quote.asks[2]
    elif progress < normal_fraction:
        stage = "NORMAL"
        level = "BID1" if side == "BUY" else "ASK1"
        price = quote.bids[0] if side == "BUY" else quote.asks[0]
    else:
        stage = "URGENT"
        level = "ASK1" if side == "BUY" else "BID1"
        price = quote.asks[0] if side == "BUY" else quote.bids[0]
    return ExecutionPriceDecision(
        strategy=FIXED_TIME_URGENCY_STRATEGY,
        stage=stage,
        price_level=level,
        price=price,
    )


def affordable_quantity(
    cash: Decimal,
    price: Decimal,
    order_fee: Decimal,
) -> int:
    """按实时资金、固定订单费用和 100 股整手计算最大可买数量。"""
    if cash <= 0 or price <= 0:
        return 0
    lots = (cash / (price * LOT_SIZE)).to_integral_value(rounding=ROUND_FLOOR)
    quantity = int(lots) * LOT_SIZE
    while quantity > 0:
        if price * quantity + order_fee <= cash:
            return quantity
        quantity -= LOT_SIZE
    return 0
def permission_scope(instrument: str | None) -> str | None:
    """把券商、行情或 Qlib 股票代码统一映射为交易权限范围。"""
    try:
        normalized = normalize_instrument(instrument)
    except ValueError:
        return None
    if normalized.startswith("SH60"):
        return "SH_MAIN"
    if normalized.startswith("SH68"):
        return "SH_STAR"
    if normalized.startswith("SZ00"):
        return "SZ_MAIN"
    if normalized.startswith("SZ30"):
        return "SZ_GEM"
    return None

@dataclass(frozen=True)
class PositionExitDecision:
    should_exit: bool
    reason: str
    grace_days_used: int


def decide_position_exit(
    *,
    holding_policy: str,
    holding_days: int,
    available_quantity: int,
    decision_rank: int | None,
    grace_days_used: int,
    retain_rank_limit: int,
    fallback_retain_rank_limit: int,
    rank_grace_days: int,
    max_holding_days: int,
    target_holding_days: int | None = None,
) -> PositionExitDecision:
    if available_quantity <= 0:
        return PositionExitDecision(False, "NO_AVAILABLE_QUANTITY", grace_days_used)
    if holding_days <= 0:
        return PositionExitDecision(False, "T_PLUS_ONE", grace_days_used)
    if holding_policy == "FIXED_NEXT_TRADING_DAY":
        return PositionExitDecision(True, "FIXED_HORIZON", grace_days_used)
    if target_holding_days is not None and holding_days >= target_holding_days:
        return PositionExitDecision(True, "PREDICTED_HORIZON", grace_days_used)
    if holding_days >= max_holding_days:
        return PositionExitDecision(True, "MAX_HOLDING_DAYS", grace_days_used)
    if decision_rank is not None and decision_rank <= retain_rank_limit:
        return PositionExitDecision(False, "RANK_RETAINED", 0)
    if (
        decision_rank is not None
        and decision_rank <= fallback_retain_rank_limit
        and grace_days_used < rank_grace_days
    ):
        return PositionExitDecision(False, "RANK_GRACE", grace_days_used + 1)
    return PositionExitDecision(True, "RANK_EXIT", grace_days_used + 1)


# AI_GENERATE_END ---------
