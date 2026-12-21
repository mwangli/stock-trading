# AI_GENERATE_START--

from __future__ import annotations

import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from stock_trading.market.models import (
    DAILY_CONTRACT_TUSHARE,
    STOCK_CONTRACT_TUSHARE,
    DailyBar,
    StockBasic,
    _market_category,
)
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.market.tushare_cache import TushareCache

LOGGER = logging.getLogger(__name__)

STOCK_FIELDS = ("ts_code", "symbol", "name", "list_date", "delist_date", "list_status")
DAILY_FIELDS = ("ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "vol", "amount")
BASIC_FIELDS = ("ts_code", "trade_date", "turnover_rate", "pe_ttm", "pb", "ps_ttm")


class TushareMarketProvider:
    name = "tushare"

    def __init__(self, home: Path, token: str) -> None:
        self._cache = TushareCache(home, token)

    def sync_stock_basics(
        self, store: ParquetMarketStore, snapshot_date: date
    ) -> dict[str, object]:
        try:
            existing = store.read_stock_basics()
        except FileNotFoundError:
            raise ValueError("缺少既有股票清单，无法确认退市及暂停上市历史") from None
        required = {
            "code", "code_name", "ipo_date", "out_date", "security_type",
            "market_category", "status", "trade_status", "snapshot_date", "source_contract",
        }
        if not required.issubset(existing.columns) or existing.empty:
            raise ValueError("既有股票清单不完整，无法保留历史股票")
        if existing["code"].duplicated().any():
            raise ValueError("既有股票清单包含重复证券")

        rows = self._cache.fetch(
            "stock_basic", snapshot_date, {"list_status": "L"}, STOCK_FIELDS
        )
        if len(rows) < 100:
            raise ValueError("Tushare 上市股票清单数量异常")
        traded = self._daily_rows(snapshot_date)
        values = {
            str(row.code).lower(): _existing_stock(row)
            for row in existing.itertuples(index=False)
        }
        listed: set[str] = set()
        for row in rows:
            code = _market_code(row["ts_code"])
            if code is None:
                continue
            if code in listed:
                raise ValueError("Tushare 股票清单包含重复证券")
            if str(row["symbol"]) != code.split(".", maxsplit=1)[1]:
                raise ValueError("Tushare 股票代码与证券代码不一致")
            listed.add(code)
            if row["list_status"] != "L":
                raise ValueError("Tushare 股票清单包含非上市状态")
            ipo_date = _tushare_date(row["list_date"])
            if ipo_date is None:
                raise ValueError("Tushare 上市股票缺少上市日期")
            values[code] = StockBasic(
                code=code,
                code_name=str(row["name"] or ""),
                ipo_date=ipo_date,
                out_date=_tushare_date(row["delist_date"]),
                security_type="1",
                market_category=_market_category(code),
                status="1",
                trade_status="1" if code in traded else "UNKNOWN",
                snapshot_date=snapshot_date,
                source_contract=STOCK_CONTRACT_TUSHARE,
            )
        for code in values.keys() - listed:
            old = values[code]
            if old.out_date is None:
                values[code] = StockBasic(
                    code=old.code,
                    code_name=old.code_name,
                    ipo_date=old.ipo_date,
                    out_date=old.out_date,
                    security_type=old.security_type,
                    market_category=old.market_category,
                    status="UNKNOWN",
                    trade_status="UNKNOWN",
                    snapshot_date=old.snapshot_date,
                    source_contract=old.source_contract,
                )
        path = store.write_tushare_stock_basics(list(values.values()))
        return {
            "provider": self.name,
            "rows": len(values),
            "listedRows": len(listed),
            "historyCoverage": "PRESERVED_EXISTING_ONLY",
            "path": str(path),
        }

    def sync_daily(
        self,
        store: ParquetMarketStore,
        stocks: pd.DataFrame,
        codes: list[str],
        dates: list[date],
    ) -> dict[str, object]:
        if not dates:
            raise ValueError("指定日期范围内没有交易日")
        if "code" not in stocks.columns:
            raise ValueError("股票清单缺少证券代码，无法检查历史覆盖")
        known_codes = set(stocks["code"].astype(str).str.lower())
        selected = set(codes)
        written_codes: set[str] = set()
        written_rows = 0
        for start in range(0, len(dates), 20):
            by_code: dict[str, list[DailyBar]] = {}
            for day in dates[start:start + 20]:
                daily = self._daily_rows(day)
                unknown = {
                    code for code in daily
                    if code.startswith(("sh.60", "sz.00")) and code not in known_codes
                }
                if unknown:
                    LOGGER.warning("TuShare 日线存在未登记主板股票：日期=%s；数量=%d", day, len(unknown))
                basic = _indexed_rows(
                    self._cache.fetch("daily_basic", day, _trade_date_params(day), BASIC_FIELDS),
                    day, "daily_basic", 6000,
                )
                daily_selected = set(daily) & selected
                missing = daily_selected - basic.keys()
                if missing:
                    LOGGER.warning("TuShare 每日指标缺失：日期=%s；股票数=%d", day, len(missing))
                for code in sorted(daily_selected - missing):
                    row = daily[code]
                    indicators = basic[code]
                    try:
                        bar = DailyBar(
                            trade_date=day,
                            code=code,
                            open=_number(row["open"], positive=True),
                            high=_number(row["high"], positive=True),
                            low=_number(row["low"], positive=True),
                            close=_number(row["close"], positive=True),
                            preclose=_number(row["pre_close"], positive=True),
                            volume=_number(row["vol"]) * Decimal(100),
                            amount=_number(row["amount"]) * Decimal(1000),
                            turnover_rate=_optional_number(indicators.get("turnover_rate")),
                            pe_ttm=_optional_number(indicators.get("pe_ttm")),
                            pb_mrq=_optional_number(indicators.get("pb")),
                            ps_ttm=_optional_number(indicators.get("ps_ttm")),
                            pcf_ncf_ttm=None,
                            tradestatus="1",
                            is_st="UNKNOWN",
                            source_contract=DAILY_CONTRACT_TUSHARE,
                        )
                    except (KeyError, ValueError) as error:
                        LOGGER.warning("TuShare 日线无效：日期=%s；股票=%s；原因=%s", day, code, error)
                        continue
                    by_code.setdefault(code, []).append(bar)
            for code, bars in by_code.items():
                store.write_tushare_daily_history(code, bars)
                written_codes.add(code)
                written_rows += len(bars)
        return {
            "provider": self.name,
            "dates": len(dates),
            "requestedCodes": len(selected),
            "codesWithRows": len(written_codes),
            "rows": written_rows,
        }

    def _daily_rows(self, day: date) -> dict[str, dict[str, object]]:
        return _indexed_rows(
            self._cache.fetch("daily", day, _trade_date_params(day), DAILY_FIELDS),
            day, "daily", 6000,
        )


def _trade_date_params(day: date) -> dict[str, str]:
    return {"trade_date": day.strftime("%Y%m%d")}


def _market_code(value: object) -> str | None:
    match = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", str(value).upper())
    if not match:
        raise ValueError("Tushare 证券代码无效")
    symbol, exchange = match.groups()
    if exchange == "BJ":
        return None
    return f"{exchange.lower()}.{symbol}"


def _indexed_rows(
    rows: list[dict[str, object]],
    day: date,
    api: str,
    maximum: int,
    *,
    allow_empty: bool = False,
) -> dict[str, dict[str, object]]:
    if len(rows) >= maximum:
        raise ValueError(f"Tushare {api} 返回达到上限，无法确认全量")
    if not rows and not allow_empty:
        raise ValueError(f"Tushare {api} 返回空数据")
    indexed: dict[str, dict[str, object]] = {}
    for row in rows:
        if _tushare_date(row["trade_date"]) != day:
            raise ValueError(f"Tushare {api} 返回日期不一致")
        code = _market_code(row["ts_code"])
        if code is None:
            continue
        if code in indexed:
            raise ValueError(f"Tushare {api} 包含重复证券")
        indexed[code] = row
    if not indexed and not allow_empty:
        raise ValueError(f"Tushare {api} 没有沪深证券数据")
    return indexed


def _tushare_date(value: object) -> date | None:
    if value is None or value == "":
        return None
    text = str(value)
    if not re.fullmatch(r"\d{8}", text):
        raise ValueError("Tushare 日期格式无效")
    return date(int(text[:4]), int(text[4:6]), int(text[6:]))


def _number(value: object, *, positive: bool = False) -> Decimal:
    if value is None or value == "" or isinstance(value, bool):
        raise ValueError("Tushare 日线缺少数值")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Tushare 日线数值无效") from None
    if not result.is_finite() or result < 0 or (positive and result == 0):
        raise ValueError("Tushare 日线数值超出范围")
    return result


def _optional_number(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Tushare 每日指标数值无效") from None
    if not result.is_finite():
        raise ValueError("Tushare 每日指标数值无效")
    return result


def _existing_stock(row: object) -> StockBasic:
    def text(value: object) -> str:
        return "" if pd.isna(value) else str(value)

    def date_value(value: object) -> date | None:
        return None if pd.isna(value) else pd.Timestamp(value).date()

    snapshot = date_value(row.snapshot_date)
    if snapshot is None:
        raise ValueError("既有股票清单缺少快照日期")
    return StockBasic(
        code=text(row.code).lower(),
        code_name=text(row.code_name),
        ipo_date=date_value(row.ipo_date),
        out_date=date_value(row.out_date),
        security_type=text(row.security_type),
        market_category=text(row.market_category),
        status=text(row.status),
        trade_status=text(row.trade_status),
        snapshot_date=snapshot,
        source_contract=text(row.source_contract),
    )


# AI_GENERATE_END--
