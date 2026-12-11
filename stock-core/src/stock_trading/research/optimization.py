# AI_GENERATE_START---7------------------------------------------------------------

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from stock_trading.config import AppConfig
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.research.backtest import BacktestConfig, PortfolioBacktester
from stock_trading.research.config import ModelSpec
from stock_trading.research.ranking import DEFAULT_RANK_SMOOTHING_WEIGHTS


class MultiSlotPortfolioBacktester(PortfolioBacktester):
    """研究用完整排名多持仓槽位回测器。"""

    def __init__(
        self,
        market_store: ParquetMarketStore,
        calendar_path: Path,
        prediction_path: Path,
        config: BacktestConfig,
        model_spec: ModelSpec,
        *,
        ranking_column: str,
        position_slots: int,
        max_position_fraction: float,
        rank_weights: tuple[float, float, float] | None = None,
    ) -> None:
        super().__init__(
            market_store,
            calendar_path,
            prediction_path,
            config,
            model_spec,
            ranking_column=ranking_column,
            position_slots=position_slots,
            max_position_fraction=max_position_fraction,
            rank_weights=rank_weights,
        )


def run_optimized_portfolio_backtest(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    artifact_dir: Path,
    initial_cash: Decimal | int | float,
    *,
    qlib_dir: Path,
    ranking_column: str,
    position_slots: int,
    max_position_fraction: float,
    rank_weights: tuple[
        float, float, float
    ] = DEFAULT_RANK_SMOOTHING_WEIGHTS,
    slippage_bps: float = 0.0,
    order_fee: float = 0.0,
) -> dict[str, object]:
    backtest_config = BacktestConfig(
        initial_cash=float(initial_cash),
        min_price=config.trading_min_price,
        max_price=config.trading_max_price,
        order_fee=float(order_fee),
        slippage_bps=float(slippage_bps),
        allowed_prefixes=config.trading_allowed_prefixes,
        retain_rank_limit=config.retain_rank_limit,
        fallback_retain_rank_limit=config.fallback_retain_rank_limit,
        rank_grace_days=config.rank_grace_days,
        max_holding_days=config.trading_max_holding_days,
        limit_down_lookback_days=config.trading_limit_down_lookback_days,
        max_recent_limit_downs=config.trading_max_recent_limit_downs,
    )
    return MultiSlotPortfolioBacktester(
        ParquetMarketStore(config.market_dir),
        qlib_dir / "calendars" / "day.txt",
        model_dir / "test_predictions.parquet",
        backtest_config,
        spec,
        ranking_column=ranking_column,
        position_slots=position_slots,
        max_position_fraction=max_position_fraction,
        rank_weights=rank_weights,
    ).run(artifact_dir)


# AI_GENERATE_END---7------------------------------------------------------------
