# AI_GENERATE_START-

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

from stock_trading.state.database import SQLiteStateDatabase, SCHEMA, SCHEMA_MIGRATIONS, SCHEMA_VERSION


RANKING_TRIGGER_BODY = """
    UPDATE stock_info_meta SET model_id=NEW.model_id,
        (ranking_date, execution_date)=(
            SELECT prediction.prediction_date, prediction.execution_date
            FROM model_version version JOIN prediction_rank prediction ON prediction.model_version_id=version.id
            WHERE version.model_id=NEW.model_id AND version.artifact_hash=NEW.artifact_hash
              AND prediction.ranking_contract_version='full-cross-sectional-rank-v1'
              AND prediction.contract_version='full-cross-sectional-rank-v4'
              AND prediction.execution_date IS NOT NULL AND prediction.execution_date<>''
            ORDER BY prediction.prediction_date DESC, prediction.execution_date DESC LIMIT 1
        ) WHERE singleton=1;
    UPDATE stock_info SET (stable_rank, model_rank, score)=(
        SELECT prediction.stable_rank, prediction.model_rank, prediction.score
        FROM model_version version JOIN prediction_rank prediction ON prediction.model_version_id=version.id
        JOIN stock_info_meta metadata ON metadata.singleton=1
        WHERE version.model_id=NEW.model_id AND version.artifact_hash=NEW.artifact_hash
          AND prediction.instrument=upper(replace(stock_info.code,'.',''))
          AND prediction.prediction_date=metadata.ranking_date
          AND prediction.execution_date=metadata.execution_date
          AND prediction.ranking_contract_version='full-cross-sectional-rank-v1'
          AND prediction.contract_version='full-cross-sectional-rank-v4'
    );
"""


def install_model_triggers(connection: sqlite3.Connection) -> None:
    for event in ("INSERT", "UPDATE"):
        connection.execute(
            f"CREATE TRIGGER IF NOT EXISTS stock_info_model_{event.lower()} "
            f"AFTER {event} ON runtime_model BEGIN {RANKING_TRIGGER_BODY} END"
        )


def refresh_ranking(connection: sqlite3.Connection) -> None:
    runtime_exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_model'"
    ).fetchone()
    connection.execute("UPDATE stock_info SET stable_rank=NULL, model_rank=NULL, score=NULL")
    if not runtime_exists:
        connection.execute("UPDATE stock_info_meta SET model_id=NULL, ranking_date=NULL, execution_date=NULL")
        return
    active = connection.execute(
        """SELECT runtime.model_id, version.id FROM runtime_model runtime
           LEFT JOIN model_version version ON version.model_id=runtime.model_id
                AND version.artifact_hash=runtime.artifact_hash
           WHERE runtime.singleton=1"""
    ).fetchone()
    latest = None if not active or active[1] is None else connection.execute(
        """SELECT prediction_date, execution_date FROM prediction_rank
           WHERE model_version_id=? AND ranking_contract_version='full-cross-sectional-rank-v1'
             AND contract_version='full-cross-sectional-rank-v4'
             AND execution_date IS NOT NULL AND execution_date<>''
           ORDER BY prediction_date DESC, execution_date DESC LIMIT 1""",
        (active[1],),
    ).fetchone()
    connection.execute(
        "UPDATE stock_info_meta SET model_id=?, ranking_date=?, execution_date=? WHERE singleton=1",
        (active[0] if active else None, latest[0] if latest else None, latest[1] if latest else None),
    )
    if latest:
        rows = connection.execute(
            """SELECT stable_rank, model_rank, score, instrument FROM prediction_rank
               WHERE model_version_id=? AND prediction_date=? AND execution_date=?
                 AND ranking_contract_version='full-cross-sectional-rank-v1'
                 AND contract_version='full-cross-sectional-rank-v4'""",
            (active[1], latest[0], latest[1]),
        ).fetchall()
        connection.executemany(
            "UPDATE stock_info SET stable_rank=?, model_rank=?, score=? WHERE code=?",
            ((stable, model, score, instrument[:2].lower() + "." + instrument[2:])
             for stable, model, score, instrument in rows),
        )


def refresh_stock_info(market_dir: Path, state_db_path: Path, *, initialize_only: bool = False) -> bool:
    if initialize_only and state_db_path.is_file():
        with closing(sqlite3.connect(state_db_path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_info_meta'"
            ).fetchone()
            if table and connection.execute("SELECT 1 FROM stock_info_meta WHERE singleton=1").fetchone():
                return False
    stocks_path = market_dir / "raw/stock/stocks.parquet"
    if not stocks_path.is_file():
        stocks_path = market_dir / "basic/stocks.parquet"
    daily_root = market_dir / "raw/daily"
    if not daily_root.is_dir():
        daily_root = market_dir / "daily"
    if not stocks_path.is_file() or not daily_root.is_dir():
        return False
    stocks = pd.read_parquet(stocks_path)
    paths = sorted(daily_root.glob("code=*/bars.parquet"))
    if not paths:
        return False
    daily = []
    for path in paths:
        frame = pd.read_parquet(path, columns=["trade_date", "close", "preclose", "volume", "amount"])
        if not frame.empty:
            frame = frame.copy()
            frame["trade_date"] = pd.to_datetime(frame["trade_date"])
            frame = frame.loc[frame["trade_date"] == frame["trade_date"].max()].copy()
            frame["code"] = path.parent.name.removeprefix("code=")
            daily.append(frame)
    if not daily:
        return False
    bars = pd.concat(daily, ignore_index=True)
    latest = bars["trade_date"].max()
    bars = bars.loc[bars["trade_date"] == latest]
    stocks = stocks.loc[
        stocks["security_type"].eq("1")
        & stocks["status"].fillna("").isin(["", "1"])
        & stocks["trade_status"].fillna("").isin(["", "1"])
    ]
    joined = stocks.merge(bars, on="code", how="inner")
    if joined.empty:
        raise ValueError("股票查询快照没有最新行情")
    if joined["code"].duplicated().any():
        raise ValueError("股票查询快照包含重复股票代码")
    basics = []
    basic_root = market_dir / "derived/basic"
    if basic_root.is_dir():
        for path in sorted(basic_root.glob("code=*/indicators.parquet")):
            frame = pd.read_parquet(path, columns=["trade_date", "turnover_rate", "volume_ratio", "circulating_market_value"])
            frame = frame.loc[pd.to_datetime(frame["trade_date"]) == latest].copy()
            if not frame.empty:
                frame["code"] = path.parent.name.removeprefix("code=")
                basics.append(frame.drop(columns="trade_date"))
    else:
        path = market_dir / "daily_basic" / f"trade_date={latest.date().isoformat()}" / "indicators.parquet"
        if path.is_file():
            basics.append(pd.read_parquet(path, columns=["code", "turnover_rate", "volume_ratio", "circulating_market_value"]))
    if basics:
        indicators = pd.concat(basics, ignore_index=True)
        if indicators["code"].duplicated().any():
            raise ValueError("股票查询快照包含重复日线指标")
        joined = joined.merge(indicators, on="code", how="left")
    else:
        for field in ("turnover_rate", "volume_ratio", "circulating_market_value"):
            joined[field] = None
    def value(item: object) -> object:
        if pd.isna(item):
            return None
        if isinstance(item, pd.Timestamp):
            return item.date().isoformat()
        if isinstance(item, Decimal):
            return float(item)
        return item.item() if hasattr(item, "item") else item
    rows = []
    for row in joined.to_dict("records"):
        code = str(row["code"])
        instrument = code.replace(".", "").upper()
        scope = next((name for prefix, name in (("SH60", "SH_MAIN"), ("SH68", "SH_STAR"),
                      ("SZ00", "SZ_MAIN"), ("SZ30", "SZ_GEM")) if instrument.startswith(prefix)), "UNKNOWN")
        price, previous = value(row["close"]), value(row["preclose"])
        rows.append((code, value(row["snapshot_date"]), value(row["ipo_date"]), value(row["code_name"]),
                     "SH" if code.lower().startswith("sh.") else "SZ", value(row["market_category"]),
                     latest.date().isoformat(), price, price - previous if price is not None and previous is not None else None,
                     (price - previous) / previous * 100 if price is not None and previous not in (None, 0) else None,
                     value(row["volume"]), value(row["amount"]), value(row["turnover_rate"]),
                     value(row["volume_ratio"]), value(row["circulating_market_value"]), scope))
    database = SQLiteStateDatabase(state_db_path)
    database.initialize_schema(SCHEMA, SCHEMA_VERSION, SCHEMA_MIGRATIONS)
    with database._connect() as connection:
        current = connection.execute("SELECT as_of_date FROM stock_info_meta WHERE singleton=1").fetchone()
        if current and (initialize_only or (current[0] and current[0] > latest.date().isoformat())):
            return False
        connection.execute("DELETE FROM stock_info")
        connection.executemany(
            """INSERT INTO stock_info(code,as_of_date,listed_date,name,market,market_category,update_time,
               price,change_amount,change_percent,volume,amount,turnover_rate,volume_ratio,
               circulating_market_value,permission_scope) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        connection.execute(
            """INSERT INTO stock_info_meta(singleton,as_of_date,updated_at) VALUES(1,?,?)
               ON CONFLICT(singleton) DO UPDATE SET as_of_date=excluded.as_of_date,updated_at=excluded.updated_at""",
            (latest.date().isoformat(), datetime.now(timezone.utc).isoformat()),
        )
        connection.execute(
            """UPDATE stock_info SET (permission_status, permission_observed_at) =
               (SELECT status, observed_at FROM broker_stock_permission
                WHERE instrument=upper(replace(stock_info.code,'.','')))
               WHERE EXISTS (SELECT 1 FROM broker_stock_permission
                WHERE instrument=upper(replace(stock_info.code,'.','')))"""
        )
        refresh_ranking(connection)
    return True

# AI_GENERATE_END-
