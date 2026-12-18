# AI_GENERATE_START---------

from __future__ import annotations

from datetime import date
import logging
import os
from pathlib import Path
from typing import Any

from stock_trading.config import AppConfig


LOGGER = logging.getLogger(__name__)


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
                raise ValueError("缺少服务器推理数据，请先采集行情并显式指定日期范围准备数据")
            start, end = context[0], latest_completed_trade_date(shanghai_now())
        else:
            start, end = default_training_range(config)
        specs = (selected,) if parameters.get("model") or os.getenv("STOCK_CORE_MODE") == "server" else dataset_specs()
        return {"items": [prepare_workflow(config, spec, start, end, force=force) for spec in specs]}
    if action == "model-verify-rank":
        from dataclasses import replace
        from stock_trading.research.workflows import verify_rank_workflow
        model_dir, _ = _selected_model_directory(config, selected.model_id, parameters["modelVersionId"])
        return verify_rank_workflow(replace(config, model_dir=model_dir.parent), selected, date.fromisoformat(value))
    if action == "model-rank":
        from dataclasses import replace
        from stock_trading.research.workflows import rank_workflow
        if parameters.get("model") or parameters.get("modelVersionId") is not None:
            model_dir, _ = _selected_model_directory(config, selected.model_id, parameters.get("modelVersionId"))
            config = replace(config, model_dir=model_dir.parent)
        return rank_workflow(config, selected, date.fromisoformat(value) if value else None)
    if action == "model-research":
        from stock_trading.market.workflows import collect_workflow, derive_workflow
        from stock_trading.research.workflows import prepare_workflow, run_backtest_pipeline, run_training_pipeline

        start, end = (date.fromisoformat(part) for part in parameters["date"].split(":"))
        split = tuple(int(part) for part in parameters.get("split", "70:15:15").split(":"))
        steps: dict[str, Any] = {}
        result = {"name": parameters["name"].strip(), "modelId": selected.model_id, "steps": steps}
        if parameters.get("collect", False):
            LOGGER.info("RESEARCH_STEP collect START 采集所需行情")
            collected = []
            steps["collect"] = collected
            for level in [1, 2] + ([3] if selected.data_level == "L3" else []):
                item = collect_workflow(config, start, end, level=level)
                collected.append(item)
                if item.get("status") == "PARTIAL":
                    return result | {"status": "PARTIAL"}
            LOGGER.info("RESEARCH_STEP collect DONE 所需行情采集完成")
        LOGGER.info("RESEARCH_STEP generate START 派生研究数据")
        steps["generate"] = [
            derive_workflow(config, start, end, level=level)
            for level in [2] + ([3] if selected.data_level == "L3" else [])
        ]
        LOGGER.info("RESEARCH_STEP generate DONE 研究数据派生完成")
        LOGGER.info("RESEARCH_STEP prepare START 准备所选模型样本")
        steps["prepare"] = prepare_workflow(config, selected, start, end, force=force)
        LOGGER.info("RESEARCH_STEP prepare DONE 所选模型样本准备完成")
        LOGGER.info("RESEARCH_STEP train START 按研究范围和占比训练")
        steps["train"] = run_training_pipeline(
            config, selected, force=force, split=split, date_range=(start, end)
        )
        LOGGER.info("RESEARCH_STEP train DONE 模型训练完成")
        LOGGER.info("RESEARCH_STEP backtest START 执行零费率毛收益回测")
        steps["backtest"] = run_backtest_pipeline(
            config, selected, force=force, capital=parameters.get("capital", 10000),
            slippage_bps=0.0, order_fee=0.0,
        )
        LOGGER.info("RESEARCH_STEP backtest DONE 毛收益回测完成")
        return result | {"backtest": steps["backtest"]}
    if action in {"model-train", "model-backtests", "model-stability"}:
        from stock_trading.research.workflows import run_backtest_pipeline, run_stability_evaluation, run_training_pipeline
        specs = (selected,) if parameters.get("model") else all_model_specs()
        if action in {"model-train", "model-backtests"} and not parameters.get("model"):
            specs = tuple(spec for spec in specs if spec.training_objective != "direction")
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
        levels = (
            [1] if selected.data_level == "L1"
            else [1, 2] + ([3] if selected.data_level == "L3" else [])
        )
        for level in levels:
            collected = execute(config, "data-collect", {"level": level})
            results[f"collect{level}"] = collected
            if collected.get("status") == "PARTIAL":
                return {"status": "PARTIAL", "steps": results}
            results[f"generate{level}"] = execute(config, "data-generate", {"level": level})
        results["prepare"] = execute(config, "model-prepare", {"model": selected.model_id})
        results["rank"] = execute(config, "model-rank", {})
        return {"steps": results}
    if action == "order-review":
        synced = execute(config, "broker-sync", {})
        if synced.get("status") == "PARTIAL":
            return {"status": "PARTIAL", "sync": synced}
        return {"sync": synced, "review": execute(config, "model-evaluate", {})}
    if action == "model-export":
        from stock_trading.runtime.packages import export_package
        from dataclasses import replace
        if parameters.get("model") or parameters.get("modelVersionId") is not None:
            model_dir, _ = _selected_model_directory(config, selected.model_id, parameters.get("modelVersionId"))
        else:
            model_dir = selected.model_dir(config.model_dir)
        return export_package(replace(config, active_model_id=selected.model_id, model_dir=model_dir.parent))
    if action == "model-import":
        from stock_trading.runtime.packages import import_package
        return import_package(config, parameters["packageId"])
    if action == "model-activate":
        return _activate_local_model(config, selected.model_id, parameters.get("modelVersionId"))
    raise ValueError("不支持的命令")


def _model_artifact_status(runtime_dir: Path, model_id: str, artifact_path: str, artifact_hash: str, hashes: dict[Path, str]) -> str:
    import hashlib

    artifact = Path(artifact_path).resolve()
    if not artifact.is_relative_to(runtime_dir):
        return "INVALID_PATH"
    if not artifact.is_file():
        return "MISSING"
    if len(artifact.parents) < 4:
        return "INVALID_PATH"
    release_root = artifact.parents[3]
    if (artifact != release_root / "models" / "trained" / model_id / "model.pkl"
            or (release_root != runtime_dir and not release_root.is_relative_to(runtime_dir / "releases"))):
        return "INVALID_PATH"
    try:
        if artifact not in hashes:
            with artifact.open("rb") as stream:
                hashes[artifact] = hashlib.file_digest(stream, "sha256").hexdigest()
        return "AVAILABLE" if hashes[artifact] == artifact_hash else "HASH_MISMATCH"
    except OSError:
        return "UNREADABLE"


def model_artifact_statuses(config: AppConfig) -> dict[str, str]:
    import sqlite3
    from contextlib import closing

    runtime_dir = config.state_db_path.parents[1].resolve()
    with closing(sqlite3.connect(config.state_db_path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute("SELECT id, model_id, artifact_path, artifact_hash FROM model_version").fetchall()
    hashes: dict[Path, str] = {}
    return {str(row[0]): _model_artifact_status(runtime_dir, row[1], row[2], row[3], hashes) for row in rows}


def _selected_model_directory(config: AppConfig, model_id: str, model_version_id: int | None = None):
    import sqlite3
    from contextlib import closing

    runtime_dir = config.state_db_path.parents[1].resolve()
    row = None
    if config.state_db_path.is_file():
        with closing(sqlite3.connect(config.state_db_path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='model_version'").fetchone():
                if model_version_id is None:
                    row = connection.execute(
                        "SELECT artifact_path, artifact_hash FROM model_version WHERE model_id = ? AND status IN ('READY', 'ACTIVE') ORDER BY id DESC LIMIT 1",
                        (model_id,),
                    ).fetchone()
                else:
                    row = connection.execute(
                        "SELECT artifact_path, artifact_hash FROM model_version WHERE id = ? AND model_id = ? AND status IN ('READY', 'ACTIVE')",
                        (model_version_id, model_id),
                    ).fetchone()
    if row:
        status = _model_artifact_status(runtime_dir, model_id, row[0], row[1], {})
        if status != "AVAILABLE":
            reasons = {"MISSING": "模型文件不存在", "HASH_MISMATCH": "模型文件与登记的哈希不一致",
                       "INVALID_PATH": "模型制品路径无效", "UNREADABLE": "模型文件无法读取"}
            raise ValueError(reasons[status])
        artifact = Path(row[0]).resolve()
        return artifact.parent, artifact.parents[3]
    if model_version_id is not None:
        raise ValueError("指定的模型版本不存在或不可用")
    return runtime_dir / "models" / "trained" / model_id, runtime_dir


def _activate_local_model(config: AppConfig, model_id: str, model_version_id: int | None = None) -> dict[str, Any]:
    """激活已登记或本地模型制品。"""
    import hashlib
    import sqlite3
    from contextlib import closing

    from stock_trading.research.artifacts import validate_model_artifacts
    from stock_trading.research.config import resolve_model_spec
    from stock_trading.runtime.jobs import now

    spec = resolve_model_spec(model_id)
    model_dir, release_root = _selected_model_directory(config, spec.model_id, model_version_id)
    if not model_dir.is_dir():
        raise ValueError(f"本地模型目录不存在：{model_dir}")
    validate_model_artifacts(model_dir, spec)

    artifact_path = model_dir / "model.pkl"
    artifact_hash = hashlib.sha256(artifact_path.read_bytes()).hexdigest()

    runtime_root = str(release_root)
    activated_at = now()

    with closing(sqlite3.connect(config.state_db_path)) as connection:
        connection.execute(
            """INSERT INTO runtime_model(singleton, model_id, release_root, artifact_hash, activated_at)
               VALUES(1,?,?,?,?)
               ON CONFLICT(singleton) DO UPDATE SET
                   model_id=excluded.model_id,
                   release_root=excluded.release_root,
                   artifact_hash=excluded.artifact_hash,
                   activated_at=excluded.activated_at""",
            (spec.model_id, runtime_root, artifact_hash, activated_at),
        )
        connection.commit()

    return {
        "modelId": spec.model_id,
        "activatedAt": activated_at,
        "artifactHash": artifact_hash,
        "modelDir": str(model_dir),
        "releaseRoot": runtime_root,
    }

# AI_GENERATE_END---------
