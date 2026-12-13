# AI_GENERATE_START-1

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pandas as pd

from stock_trading.market.domain import (
    TRADE_CALENDAR_PATH,
    normalize_instrument,
    to_market_code,
    tradable_days,
    trade_dates,
)
from stock_trading.market.storage import ParquetMarketStore
from stock_trading.research.backtest import (
    BacktestConfig,
    PortfolioBacktester,
    _sell_locked_at_limit,
    window_benchmark_valid,
)
from stock_trading.research.config import resolve_model_spec
from stock_trading.research.dataset import (
    BASIC_FEATURE_FIELDS,
    TRADABILITY_FEATURE_FIELDS,
    _attach_tradability_features,
)


@dataclass
class CandidateData:
    features: pd.DataFrame
    observations: pd.DataFrame
    calendar: pd.DatetimeIndex
    factors: dict[str, pd.Series]
    quality: dict


def _bounded_factors(records: pd.DataFrame, calendar: pd.DatetimeIndex) -> pd.Series:
    """仅在原始因子记录首末日期内向前填充，区间外保持未知。"""
    if records.empty:
        return pd.Series(np.nan, index=calendar, dtype="float64")
    source = records.set_index(pd.to_datetime(records["operate_date"]))[
        "cumulative_factor"
    ].sort_index()
    source = pd.to_numeric(source, errors="coerce")
    aligned = source.reindex(calendar, method="ffill")
    known = (calendar >= source.index.min()) & (calendar <= source.index.max())
    return aligned.where(known & np.isfinite(aligned) & aligned.gt(0))


def _retain_signal_features(frame: pd.DataFrame, names: list[str]) -> pd.DataFrame:
    """只按信号日收盘价保留特征，不读取任何未来标签或退出状态。"""
    frame = frame.reorder_levels(["datetime", "instrument"])
    frame.index = pd.MultiIndex.from_arrays(
        [
            pd.to_datetime(frame.index.get_level_values("datetime")),
            frame.index.get_level_values("instrument").map(normalize_instrument),
        ],
        names=["datetime", "instrument"],
    )
    close = pd.to_numeric(frame["__signal_close"], errors="coerce")
    return frame.loc[np.isfinite(close) & close.gt(0), names].astype("float32").sort_index()


def _instrument_observations(
    daily: pd.DataFrame,
    windows: pd.DataFrame,
    factors: pd.Series,
    calendar: pd.DatetimeIndex,
    *,
    instrument: str,
    signal_dates: pd.DatetimeIndex,
    entry_checker: Callable[[pd.DatetimeIndex, pd.Series], pd.Series],
    validator: Callable = window_benchmark_valid,
    sell_locked: Callable = _sell_locked_at_limit,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """按官方 D+1/D+2 构造原始窗口标签；可成交诊断不参与标签屏蔽。"""
    raw = daily.reindex(calendar)
    window = windows.reindex(calendar)
    valid_buy = validator(window, raw, "buy").reindex(calendar, fill_value=False)
    valid_sell = validator(window, raw, "sell").reindex(calendar, fill_value=False)
    buy_price = pd.to_numeric(
        window.get("buy_vwap", pd.Series(np.nan, index=calendar)), errors="coerce"
    ).shift(-1)
    sell_price = pd.to_numeric(
        window.get("sell_vwap", pd.Series(np.nan, index=calendar)), errors="coerce"
    ).shift(-2)
    buy_valid = valid_buy.shift(-1, fill_value=False)
    sell_valid = valid_sell.shift(-2, fill_value=False)
    trading = raw["tradestatus"].astype(str).eq("1")
    buy_trading = trading.shift(-1, fill_value=False)
    sell_trading = trading.shift(-2, fill_value=False)
    factor = factors.reindex(calendar)
    buy_factor, sell_factor = factor.shift(-1), factor.shift(-2)
    known_factor = np.isfinite(buy_factor) & np.isfinite(sell_factor)
    known_factor &= buy_factor.gt(0) & sell_factor.gt(0)
    same_factor = buy_factor.eq(sell_factor)
    buy_days = pd.Series(calendar, index=calendar).shift(-1)
    sell_days = pd.Series(calendar, index=calendar).shift(-2)
    reasons = np.select(
        [
            buy_days.isna(),
            ~buy_valid,
            ~buy_trading,
            sell_days.isna(),
            ~sell_valid,
            ~sell_trading,
            ~known_factor,
            ~same_factor,
        ],
        [
            "BUY_DATE_UNAVAILABLE",
            "BUY_WINDOW_INVALID_OR_MISSING",
            "BUY_SUSPENDED",
            "SELL_DATE_UNAVAILABLE",
            "SELL_WINDOW_INVALID_OR_MISSING",
            "SELL_SUSPENDED",
            "FACTOR_UNKNOWN",
            "CORPORATE_ACTION",
        ],
        default="OK",
    )
    label = (sell_price / buy_price - 1.0).where(reasons == "OK").astype("float32")
    entry = entry_checker(calendar, valid_buy).reindex(calendar, fill_value=False)
    exit_on_day = pd.Series(False, index=calendar)
    wanted_exits = pd.DatetimeIndex(sell_days.reindex(signal_dates).dropna())
    valid_exit_dates = calendar[valid_sell & trading & calendar.isin(wanted_exits)]
    code = to_market_code(instrument)
    for timestamp in valid_exit_dates:
        exit_on_day.loc[timestamp] = not sell_locked(
            code, raw.loc[timestamp], window.loc[timestamp]
        )
    frame = pd.DataFrame(
        {
            "label": label,
            "entry_feasible": entry.astype(bool),
            "exit_feasible": exit_on_day.shift(-2, fill_value=False),
            "label_reason": reasons,
        },
        index=calendar,
    ).reindex(signal_dates)
    frame.index = pd.MultiIndex.from_arrays(
        [signal_dates, [instrument] * len(signal_dates)],
        names=["datetime", "instrument"],
    )
    audit = pd.DataFrame(
        {
            "buy_date": buy_days,
            "sell_date": sell_days,
            "raw_buy_vwap": buy_price,
            "raw_sell_vwap": sell_price,
            "buy_factor": buy_factor,
            "sell_factor": sell_factor,
            "buy_window_valid": buy_valid,
            "sell_window_valid": sell_valid,
        },
        index=calendar,
    ).reindex(signal_dates)
    audit.index = frame.index
    return frame, audit.join(frame)


def _entry_feasibility(
    engine: PortfolioBacktester,
    instrument: str,
    calendar: pd.DatetimeIndex,
    valid_buy: pd.Series,
    signal_dates: pd.DatetimeIndex,
) -> tuple[pd.Series, int]:
    """预筛只减少共享准入调用；最终可买必须经现有回测规则确认。"""
    code = to_market_code(instrument)
    daily = engine._daily[code]
    config = engine._config
    known_signal = tradable_days(
        daily, code, config.min_price, config.max_price,
        config.limit_down_lookback_days, config.max_recent_limit_downs,
    ).reindex(calendar, fill_value=False)
    raw = daily.reindex(calendar)
    windows = engine._windows[code].reindex(calendar)
    prices = pd.to_numeric(
        windows.get("buy_vwap", pd.Series(np.nan, index=calendar)), errors="coerce"
    )
    affordable = np.isfinite(prices) & prices.gt(0) & prices.le(100.0)
    possible = known_signal & calendar.isin(signal_dates) & (
        valid_buy & affordable & raw["tradestatus"].astype(str).eq("1")
    ).shift(-1, fill_value=False)
    result = pd.Series(False, index=calendar)
    calls = 0
    for position in np.flatnonzero(possible.to_numpy()):
        if position + 1 >= len(calendar):
            continue
        signal_date = calendar[position].date()
        buy_date = calendar[position + 1].date()
        calls += 1
        reason = engine._buy_reject_reason(instrument, code, signal_date, buy_date)
        if reason is None:
            quantity, fees = engine._affordable_quantity(
                config.initial_cash, float(prices.iloc[position + 1])
            )
            result.iloc[position] = quantity >= config.lot_size and fees == 0.0
    engine._buy_reject_cache.clear()
    return result, calls


def _record_input(entries: list[dict], root: str, base: Path, path: Path) -> None:
    record: dict = {"root": root, "path": path.relative_to(base).as_posix()}
    if path.is_file():
        stat = path.stat()
        record.update(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    else:
        record["missing"] = True
    entries.append(record)


def load_candidate_data(
    prepared_dir: Path,
    market_dir: Path,
    start: date,
    end: date,
    output_dir: Path,
) -> CandidateData:
    """加载共享候选研究数据，不执行训练、回测或真实交易。"""
    if start > end:
        raise ValueError("候选研究开始日期不能晚于结束日期")
    started = perf_counter()
    prepared_dir, market_dir, output_dir = map(Path, (prepared_dir, market_dir, output_dir))
    calendar_path = prepared_dir / "calendars/day.txt"
    prepared_calendar = pd.DatetimeIndex(
        pd.to_datetime(calendar_path.read_text(encoding="utf-8").splitlines())
    )
    calendar = pd.DatetimeIndex(
        pd.to_datetime([
            day
            for year in range(prepared_calendar.min().year, prepared_calendar.max().year + 1)
            for day in trade_dates(year)
            if prepared_calendar.min().date() <= day <= prepared_calendar.max().date()
        ])
    )
    if not prepared_calendar.equals(calendar):
        raise ValueError("prepared 日历必须与该区间官方交易日逐日一致")
    start_position = int(calendar.searchsorted(pd.Timestamp(start)))
    if start_position < 40 or end > calendar.max().date() or start > calendar.max().date():
        raise ValueError("研究区间必须位于 prepared 日历内，且开始前至少有40个交易日")
    context_start = calendar[start_position - 40]
    spans: dict[str, list[tuple[pd.Timestamp, pd.Timestamp]]] = {}
    instrument_path = prepared_dir / "instruments/all.txt"
    for line in instrument_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        instrument, first, last = line.split()
        spans.setdefault(normalize_instrument(instrument), []).append(
            (pd.Timestamp(first), pd.Timestamp(last))
        )
    if not spans:
        raise ValueError("prepared instrument spans 为空")

    import qlib
    from qlib.constant import REG_CN
    from qlib.contrib.data.loader import Alpha158DL
    from qlib.data import D

    fields, names = Alpha158DL.get_feature_config()
    fields.extend(f"${field}" for field in BASIC_FEATURE_FIELDS)
    names.extend(field.upper() for field in BASIC_FEATURE_FIELDS)
    qlib.init(
        provider_uri=str(prepared_dir), region=REG_CN, kernels=2,
        expression_cache=None, dataset_cache=None,
    )
    frame = D.features(
        spans, fields + ["$close"], start_time=context_start,
        end_time=pd.Timestamp(end), freq="day", disk_cache=0,
    )
    frame.columns = names + ["__signal_close"]
    features = _retain_signal_features(frame, names)
    del frame
    if features.empty:
        raise ValueError("候选研究区间没有有限正收盘价的日线特征")
    features_loaded = perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    inputs: list[dict] = []
    for path in (calendar_path, instrument_path):
        _record_input(inputs, "prepared", prepared_dir, path)
    _record_input(inputs, "source", TRADE_CALENDAR_PATH.parent, TRADE_CALENDAR_PATH)
    needed_fields = sorted(set(re.findall(r"\$([a-z_][a-z_0-9]*)", " ".join(fields + ["$close"]))))
    for instrument in spans:
        for field in needed_fields:
            _record_input(
                inputs, "prepared", prepared_dir,
                prepared_dir / "features" / instrument.lower() / f"{field}.day.bin",
            )
    _record_input(inputs, "market", market_dir, market_dir / "raw/stock/stocks.parquet")
    store = ParquetMarketStore(market_dir)
    config = BacktestConfig(initial_cash=10_000.0, allowed_prefixes=("SH60", "SZ00"))
    codes = [to_market_code(instrument) for instrument in spans]
    for code in codes:
        for relative in (
            f"raw/daily/code={code}/bars.parquet",
            f"derived/minute5_summary/code={code}/windows.parquet",
            f"derived/factor/code={code}/factors.parquet",
        ):
            _record_input(inputs, "market", market_dir, market_dir / relative)
    temporary_root = Path(__file__).resolve().parents[4] / ".tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="candidate-data-", dir=temporary_root) as temporary:
        dummy_path = Path(temporary) / "predictions.parquet"
        pd.DataFrame({
            "datetime": [pd.Timestamp(start)], "instrument": [next(iter(spans))],
            "score": [0.0], "model_rank": [1], "stable_rank": [1],
        }).to_parquet(dummy_path, index=False)
        engine = PortfolioBacktester(
            store, calendar_path, dummy_path, config,
            model_spec=resolve_model_spec("L1_daily_LightGBM"),
        )
    engine._load_market(codes)
    market_loaded = perf_counter()
    feature_groups = features.groupby(level="instrument", sort=False).indices
    feature_dates = features.index.get_level_values("datetime")
    extra_names = [field.upper() for field in TRADABILITY_FEATURE_FIELDS]
    extra = np.full((len(features), len(extra_names)), np.nan, dtype="float32")
    factors: dict[str, pd.Series] = {}
    observation_blocks: list[pd.DataFrame] = []
    audit_blocks: list[pd.DataFrame] = []
    rule_calls = 0
    for instrument, code in zip(spans, codes):
        factor_path = market_dir / f"derived/factor/code={code}/factors.parquet"
        records = store.read_factors(code) if factor_path.is_file() else pd.DataFrame()
        factors[instrument] = _bounded_factors(records, calendar)
        positions = feature_groups.get(instrument)
        if positions is None:
            continue
        daily, windows = engine._daily[code], engine._windows[code]
        signal_features = _attach_tradability_features(code, daily.copy(), daily)
        extra[positions] = signal_features.loc[:, list(TRADABILITY_FEATURE_FIELDS)].reindex(
            feature_dates[positions]
        ).to_numpy(dtype="float32")
        dates = pd.DatetimeIndex(feature_dates[positions])
        dates = dates[(dates >= pd.Timestamp(start)) & (dates <= pd.Timestamp(end))]

        def entry_checker(index: pd.DatetimeIndex, valid: pd.Series) -> pd.Series:
            nonlocal rule_calls
            values, calls = _entry_feasibility(engine, instrument, index, valid, dates)
            rule_calls += calls
            return values

        observations, audit = _instrument_observations(
            daily, windows, factors[instrument], calendar,
            instrument=instrument, signal_dates=dates, entry_checker=entry_checker,
        )
        observation_blocks.append(observations)
        audit_blocks.append(audit)
    del engine
    features = pd.concat(
        [features, pd.DataFrame(extra, index=features.index, columns=extra_names)],
        axis=1,
    )
    observations = pd.concat(observation_blocks).sort_index()
    audit = pd.concat(audit_blocks).sort_index()
    quality = {
        "contract": "candidate-data-raw-window-v1",
        "start": start.isoformat(), "end": end.isoformat(),
        "contextStart": context_start.date().isoformat(), "contextTradingDays": 40,
        "featureColumns": len(features.columns), "baseFeatureColumns": len(names),
        "featureRows": len(features), "observationRows": len(observations),
        "labeledRows": int(observations["label"].notna().sum()),
        "featureRowsWithMissingLabel": int(observations["label"].isna().sum()),
        "labelReasons": {str(key): int(value) for key, value in observations["label_reason"].value_counts().items()},
        "entryFeasibleRows": int(observations["entry_feasible"].sum()),
        "exitFeasibleRows": int(observations["exit_feasible"].sum()),
        "entryFeasibilityContext": {
            "initialCash": config.initial_cash, "lotSize": config.lot_size,
            "maximumRawBuyVwap": 100.0, "allowedPrefixes": list(config.allowed_prefixes),
            "actualDailyCashOrBrokerPermissionGuarantee": False,
        },
        "sharedBuyRuleCalls": rule_calls,
        "seconds": {
            "features": round(features_loaded - started, 3),
            "market": round(market_loaded - features_loaded, 3),
            "observations": round(perf_counter() - market_loaded, 3),
        },
        "testUniverseFilteredByFutureFacts": False,
        "inputManifestEvidence": "relative-path-size-mtime; not content hashes",
    }
    observations.to_parquet(output_dir / "labels.parquet")
    audit.to_parquet(output_dir / "audit.parquet")
    (output_dir / "quality.json").write_text(
        json.dumps(quality, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    (output_dir / "input_manifest.json").write_text(
        json.dumps({
            "evidence": quality["inputManifestEvidence"],
            "roots": {"prepared": str(prepared_dir.resolve()), "market": str(market_dir.resolve()), "source": str(TRADE_CALENDAR_PATH.parent)},
            "files": inputs,
        }, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return CandidateData(features, observations, calendar, factors, quality)

# AI_GENERATE_END-1
