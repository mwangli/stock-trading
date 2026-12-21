# AI_GENERATE_START--3 -----

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from stock_trading.config import AppConfig
from stock_trading.research.config import (
    ModelSpec,
    StrategySpec,
    all_model_specs,
    resolve_model_spec,
)
from stock_trading.research.model import create_research_model
from stock_trading.runtime.jobs import redact
from stock_trading.state.store import StateStore


def canonical_config_hash(payload: dict[str, Any]) -> str:
    """返回与键顺序、输出路径和运行时间无关的研究配置哈希。"""
    normalized = {
        key: value
        for key, value in payload.items()
        if key not in {"artifactPath", "createdAt", "finishedAt", "outputPath"}
    }
    encoded = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def import_research_history(config: AppConfig) -> dict[str, Any]:
    """把既有回测摘要和滚动报告幂等登记到 SQLite。"""
    store = StateStore(config.state_db_path)
    imported = 0
    skipped = 0
    errors: dict[str, str] = {}
    covered_roots: set[Path] = set()

    for report_path in sorted(config.backtest_dir.rglob("report.json")):
        try:
            report = _read_json(report_path)
            if not _is_unified_report(report):
                continue
            imported += _import_unified_report(store, config, report_path, report)
            covered_roots.add(report_path.parent)
        except Exception as error:
            errors[str(report_path)] = str(error)

    for report_path in sorted(config.backtest_dir.rglob("stability-report.json")):
        try:
            _import_stability_report(store, config, report_path)
            imported += 1
        except Exception as error:
            errors[str(report_path)] = str(error)

    for summary_path in sorted(config.backtest_dir.rglob("summary.json")):
        if any(root in summary_path.parents for root in covered_roots):
            skipped += 1
            continue
        try:
            _import_backtest_summary(store, config, summary_path)
            imported += 1
        except Exception as error:
            errors[str(summary_path)] = str(error)

    return {
        "status": "PARTIAL" if errors else "SUCCESS",
        "imported": imported,
        "skippedCoveredArtifacts": skipped,
        "errors": errors,
    }


def run_model_research(
    config: AppConfig,
    config_path: Path,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """按单一 JSON 配置执行训练、OOS 回测和可选滚动评估并登记。"""
    request = _read_json(config_path)
    model_id = str(request["modelId"])
    model_artifact_path = request.get("modelArtifactPath")
    model_dir = Path(str(model_artifact_path)) if model_artifact_path else None
    if model_dir is not None:
        spec = _artifact_model_spec(model_dir)
        if spec.model_id != model_id:
            raise ValueError(
                f"研究配置模型 ID 与制品不一致：{model_id}/{spec.model_id}"
            )
        request["modelArtifactHash"] = _sha256_file(model_dir / "model.pkl")
    else:
        spec = resolve_model_spec(model_id)
    config_hash = canonical_config_hash(request)
    store = StateStore(config.state_db_path)
    existing = store.find_successful_model_research(config_hash)
    if existing is not None and not force:
        return {"status": "REUSED", "research": existing}

    started_at = datetime.now(UTC)
    research_id = (
        f"research-{started_at.strftime('%Y%m%dT%H%M%SZ')}-"
        f"{config_hash[:12]}-{started_at.microsecond:06d}"
    )
    summary: dict[str, Any] = {}
    results: list[dict[str, Any]] = []
    artifact_path = config_path
    try:
        if model_dir is not None and (
            bool(request.get("train", False)) or bool(request.get("stability", False))
        ):
            raise ValueError("外部研究制品不支持重新训练或自动滚动训练")
        if bool(request.get("train", False)):
            from stock_trading.research.workflows import run_training_pipeline

            summary["training"] = run_training_pipeline(config, spec, force=force)

        backtest_request = request.get("backtest")
        if isinstance(backtest_request, dict):
            from stock_trading.research.workflows import run_backtest_pipeline

            backtest_result = run_backtest_pipeline(
                config,
                spec,
                force=force,
                backtest_id=backtest_request.get("backtestId"),
                retain_rank_limit=_optional_int(
                    backtest_request.get("retainRankLimit")
                ),
                fallback_retain_rank_limit=int(
                    backtest_request.get("fallbackRetainRankLimit", 20)
                ),
                rank_grace_days=int(backtest_request.get("rankGraceDays", 1)),
                max_holding_days=_optional_int(
                    backtest_request.get("maxHoldingDays")
                ),
                capital=_optional_int(backtest_request.get("capital")),
                slippage_bps=float(backtest_request.get("slippageBps", 0.0)),
                order_fee=_optional_float(backtest_request.get("orderFee")),
            )
            summary["backtest"] = backtest_result
            artifact_path = Path(str(backtest_result["artifactPath"]))
            rank_ic = _model_rank_ic(config, spec.model_id)
            results.append(
                _summary_result(
                    backtest_result["backtest"],
                    scope="OOS",
                    segment_id=str(backtest_result["backtestId"]),
                    rank_ic=rank_ic,
                    backtest_id=str(backtest_result["backtestId"]),
                )
            )

        portfolio_request = request.get("portfolioBacktest")
        if isinstance(portfolio_request, dict):
            if "rankWeights" in portfolio_request or "rank_weights" in portfolio_request:
                raise ValueError("portfolioBacktest 不支持排名平滑权重")
            if "ranking_column" in portfolio_request:
                raise ValueError("portfolioBacktest 请使用 rankingColumn 指定排序字段")
            if model_dir is None:
                raise ValueError("portfolioBacktest 必须提供 modelArtifactPath")
            qlib_dir_value = portfolio_request.get("qlibDir")
            if not qlib_dir_value:
                raise ValueError("portfolioBacktest 必须提供 qlibDir")
            from stock_trading.research.workflows import (
                run_portfolio_backtest_pipeline,
            )

            portfolio_result = run_portfolio_backtest_pipeline(
                config,
                spec,
                model_dir,
                Path(str(qlib_dir_value)),
                force=force,
                backtest_id=portfolio_request.get("backtestId"),
                retain_rank_limit=_optional_int(
                    portfolio_request.get("retainRankLimit")
                ),
                fallback_retain_rank_limit=int(
                    portfolio_request.get("fallbackRetainRankLimit", 20)
                ),
                rank_grace_days=int(
                    portfolio_request.get("rankGraceDays", 1)
                ),
                max_holding_days=_optional_int(
                    portfolio_request.get("maxHoldingDays")
                ),
                capital=_optional_int(portfolio_request.get("capital")),
                ranking_column=str(
                    portfolio_request.get("rankingColumn", "model_rank")
                ),
                position_slots=int(portfolio_request.get("positionSlots", 1)),
                max_position_fraction=float(
                    portfolio_request.get("maxPositionFraction", 1.0)
                ),
                slippage_bps=float(
                    portfolio_request.get("slippageBps", 0.0)
                ),
                order_fee=_optional_float(portfolio_request.get("orderFee")),
            )
            portfolio_summary = portfolio_result["backtest"]
            gate = _portfolio_gate(
                portfolio_summary, portfolio_result.get("evaluation") or {}
            )
            portfolio_summary["concentrationPassed"] = gate[
                "concentrationPassed"
            ]
            portfolio_summary["jointPassed"] = gate["passed"]
            summary["portfolioBacktest"] = portfolio_result
            summary["gate"] = gate
            artifact_path = Path(str(portfolio_result["artifactPath"]))
            results.append(
                _summary_result(
                    portfolio_summary,
                    scope=str(request.get("scope") or "OOS"),
                    segment_id=str(
                        request.get("segmentId")
                        or portfolio_result["backtestId"]
                    ),
                    rank_ic=_artifact_rank_ic(model_dir),
                    backtest_id=str(portfolio_result["backtestId"]),
                )
            )

        if bool(request.get("stability", False)):
            from stock_trading.research.workflows import run_stability_evaluation

            stability = run_stability_evaluation(config, spec, force=force)
            summary["stability"] = stability
            results.extend(_stability_results(stability))

        finished_at = datetime.now(UTC).isoformat()
        gate = summary.get("gate") or {}
        decision = str(
            request.get("decision")
            or ("PASS" if gate.get("passed") else "REJECT" if gate else "REVIEW")
        )
        conclusion = request.get("conclusion") or (
            _portfolio_conclusion(gate) if gate else None
        )
        record = _research_record(
            research_id=research_id,
            config_hash=config_hash,
            topic=str(request.get("topic") or "model-research"),
            model_id=model_id,
            status="SUCCESS",
            decision=decision,
            config_payload=request,
            summary=summary,
            artifact_path=artifact_path,
            created_at=started_at.isoformat(),
            finished_at=finished_at,
            hypothesis=request.get("hypothesis"),
            changed_variable=request.get("changedVariable"),
            baseline_research_id=request.get("baselineResearchId"),
            parent_research_id=request.get("parentResearchId"),
            conclusion=conclusion,
        )
        store.save_model_research(record, results)
        return {"status": "SUCCESS", "research": record, "results": results}
    except Exception as error:
        record = _research_record(
            research_id=research_id,
            config_hash=config_hash,
            topic=str(request.get("topic") or "model-research"),
            model_id=model_id,
            status="FAILED",
            decision="ERROR",
            config_payload=request,
            summary=summary | {"error": str(error)},
            artifact_path=artifact_path,
            created_at=started_at.isoformat(),
            finished_at=datetime.now(UTC).isoformat(),
            hypothesis=request.get("hypothesis"),
            changed_variable=request.get("changedVariable"),
            baseline_research_id=request.get("baselineResearchId"),
            parent_research_id=request.get("parentResearchId"),
            conclusion=str(error),
        )
        store.save_model_research(record)
        raise


def archive_model_research(config: AppConfig, archive_path: Path) -> dict[str, Any]:
    raw = archive_path.read_bytes()
    request = json.loads(raw.decode("utf-8"))
    if not isinstance(request, dict):
        raise ValueError("研究档案 JSON 根节点必须是对象")
    if redact(request) != request:
        raise ValueError("研究档案包含敏感字段或内容，请移除后再登记")
    topic = request.get("topic")
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("研究档案必须包含非空 topic")
    summary = request.get("summary", {})
    if not isinstance(summary, dict):
        raise ValueError("研究档案的 summary 必须是对象")
    model_id = request.get("modelId")
    if model_id is not None and not isinstance(model_id, str):
        raise ValueError("研究档案的 modelId 必须是字符串")
    store = StateStore(config.state_db_path)
    for field in ("baselineResearchId", "parentResearchId"):
        reference = request.get(field)
        if reference is not None and (
            not isinstance(reference, str) or store.get_model_research(reference) is None
        ):
            raise ValueError(f"{field} 指定的研究记录不存在")
    now = datetime.now(UTC).isoformat()
    record = _research_record(
        research_id=f"archive-{uuid4()}",
        config_hash=canonical_config_hash(request),
        topic=topic.strip(),
        model_id=model_id,
        status="ARCHIVED",
        decision=str(request.get("decision") or "REVIEW"),
        config_payload=request,
        summary=summary,
        artifact_path=archive_path.resolve(),
        artifact_hash=hashlib.sha256(raw).hexdigest(),
        created_at=now,
        finished_at=now,
        hypothesis=request.get("hypothesis"),
        changed_variable=request.get("changedVariable"),
        baseline_research_id=request.get("baselineResearchId"),
        parent_research_id=request.get("parentResearchId"),
        conclusion=request.get("conclusion"),
    )
    store.save_model_research(record)
    return {"status": "ARCHIVED", "research": record}


class ResearchConflict(ValueError):
    pass


def import_shared_research(config: AppConfig, records: object) -> dict[str, Any]:
    if not isinstance(records, list) or not 1 <= len(records) <= 100:
        raise ValueError("研究记录必须是 1 至 100 条的数组")
    allowed = {
        "researchId", "topic", "hypothesis", "changedVariable", "modelId", "label",
        "timeContract", "data", "code", "evidenceLevel", "summary", "conclusion",
        "artifacts", "sourceHash", "baselineResearchId", "parentResearchId",
        "researchDate", "decision", "method", "source",
    }
    prepared = []
    for item in records:
        if not isinstance(item, dict) or set(item) - allowed or redact(item) != item:
            raise ValueError("研究记录包含未允许或敏感的字段")
        research_id, topic = item.get("researchId"), item.get("topic")
        if not isinstance(research_id, str) or not re.fullmatch(r"(?:history|archive)-[A-Za-z0-9_-]{1,96}", research_id):
            raise ValueError("研究记录 ID 无效")
        if not isinstance(topic, str) or not topic.strip() or len(topic) > 200:
            raise ValueError("研究主题必须为 1 至 200 个字符")
        if not isinstance(item.get("summary", {}), dict):
            raise ValueError("研究摘要必须是对象")
        for field in ("hypothesis", "changedVariable", "modelId", "conclusion", "decision", "sourceHash"):
            if item.get(field) is not None and not isinstance(item[field], str):
                raise ValueError(f"研究字段类型无效：{field}")
        encoded = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        prepared.append((item, encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()))
    store = StateStore(config.state_db_path)
    store.initialize()
    inserted = 0
    reused = 0
    now = datetime.now(UTC).isoformat()
    with store._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for item, encoded, digest in prepared:
            existing = connection.execute(
                "SELECT source_hash, status FROM model_research WHERE research_id = ?", (item["researchId"],)
            ).fetchone()
            if existing:
                if existing["status"] != "ARCHIVED" or existing["source_hash"] != digest:
                    raise ResearchConflict(f"研究记录 {item['researchId']} 已存在且内容不同，未覆盖现有记录")
                reused += 1
                continue
            connection.execute(
                """INSERT INTO model_research(
                    research_id, config_hash, topic, hypothesis, changed_variable, model_id,
                    status, decision, config_json, summary_json, conclusion, artifact_path,
                    artifact_hash, source_hash, created_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'ARCHIVED', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (item["researchId"], canonical_config_hash(item), item["topic"].strip(),
                 item.get("hypothesis"), item.get("changedVariable"), item.get("modelId"),
                 item.get("decision") or "REVIEW", encoded,
                 json.dumps(item.get("summary", {}), ensure_ascii=False, allow_nan=False),
                 item.get("conclusion"), "local", item.get("sourceHash") or "unknown",
                 digest, now, now),
            )
            inserted += 1
    return {"inserted": inserted, "reused": reused}


def list_model_research(
    config: AppConfig, limit: int = 50, keyword: str | None = None, offset: int = 0
) -> dict[str, Any]:
    rows = StateStore(config.state_db_path).list_model_research(limit, keyword, offset)
    total = rows[0]["total_count"] if rows else 0
    if not rows and offset:
        first = StateStore(config.state_db_path).list_model_research(1, keyword, 0)
        total = first[0]["total_count"] if first else 0
    for row in rows:
        row.pop("total_count")
    return {"count": len(rows), "total": total, "items": rows}


def show_model_research(config: AppConfig, research_id: str) -> dict[str, Any]:
    row = StateStore(config.state_db_path).get_model_research(research_id)
    if row is None:
        raise ValueError(f"研究记录不存在：{research_id}")
    return row


def compare_model_research(
    config: AppConfig, research_ids: list[str]
) -> dict[str, Any]:
    if len(research_ids) < 2:
        raise ValueError("至少提供两个研究 ID")
    items = [show_model_research(config, value) for value in research_ids]
    return {
        "researchIds": research_ids,
        "items": [
            {
                "researchId": item["research_id"],
                "modelId": item["model_id"],
                "topic": item["topic"],
                "decision": item["decision"],
                "conclusion": item["conclusion"],
                "config": item["config"],
                "summary": item["summary"],
                "results": item["results"],
            }
            for item in items
        ],
    }


def _import_unified_report(
    store: StateStore,
    config: AppConfig,
    report_path: Path,
    report: dict[str, Any],
) -> int:
    count = 0
    decisions = report.get("researchDecisions") or {}
    research_contract = report.get("researchContract") or {}
    oos_by_model: dict[str, list[dict[str, Any]]] = {}
    for item in report.get("oos", []):
        oos_by_model.setdefault(str(item["modelId"]), []).append(item)
    walk_by_model = {
        str(item["modelId"]): list(item.get("windows", []))
        for item in report.get("walkForward", [])
    }
    for model_id in sorted(set(oos_by_model) | set(walk_by_model)):
        assessment = decisions.get(model_id) or {}
        research_config = {
            "source": "unified-report",
            "modelId": model_id,
            "researchContract": report.get("researchContract", {}),
            "oosSegments": report.get("oosSegments", {}),
            "walkForwardContract": report.get("walkForwardContract", {}),
        }
        config_hash = canonical_config_hash(research_config)
        research_id = _history_id(config, report_path, model_id)
        results = [
            _report_result(item, "OOS", f"capital-{item.get('capital')}")
            for item in oos_by_model.get(model_id, [])
        ]
        results.extend(
            _report_result(item, "WALK_FORWARD", str(item["windowId"]))
            for item in walk_by_model.get(model_id, [])
        )
        summary = {
            "oos": oos_by_model.get(model_id, []),
            "walkForward": walk_by_model.get(model_id, []),
        }
        store.save_model_research(
            _research_record(
                research_id=research_id,
                config_hash=config_hash,
                topic=report_path.parent.name,
                model_id=model_id,
                status="IMPORTED",
                decision=str(assessment.get("decision") or "REVIEW"),
                config_payload=research_config,
                summary=summary,
                artifact_path=report_path,
                created_at=_file_time(report_path),
                finished_at=_file_time(report_path),
                hypothesis=research_contract.get("hypothesis"),
                changed_variable=research_contract.get("changedVariable"),
                baseline_research_id=assessment.get("baselineResearchId"),
                conclusion=str(
                    assessment.get("conclusion")
                    or "历史统一标签研究报告，结论需结合研究合同解释。"
                ),
            ),
            results,
        )
        count += 1
    return count


def _import_stability_report(
    store: StateStore, config: AppConfig, report_path: Path
) -> None:
    report = _read_json(report_path)
    model_id = str(report.get("modelId") or report_path.parent.name)
    research_config = {
        "source": "stability-report",
        "modelId": model_id,
        "windowContract": report.get("windowContract", {}),
        "stabilityGate": report.get("stabilityGate", {}),
    }
    store.save_model_research(
        _research_record(
            research_id=_history_id(config, report_path),
            config_hash=canonical_config_hash(research_config),
            topic="walk-forward-stability",
            model_id=model_id,
            status="IMPORTED",
            decision=str(report.get("decision") or "UNKNOWN"),
            config_payload=research_config,
            summary=report,
            artifact_path=report_path,
            created_at=_file_time(report_path),
            finished_at=_file_time(report_path),
            conclusion=str(report.get("conclusion") or "历史滚动稳定性报告。"),
        ),
        _stability_results(report),
    )


def _import_backtest_summary(
    store: StateStore, config: AppConfig, summary_path: Path
) -> None:
    summary = _read_json(summary_path)
    model_id = _infer_model_id(summary_path, summary)
    research_config = {
        "source": "backtest-summary",
        "modelId": model_id,
        "initialCash": summary.get("initialCash"),
        "config": summary.get("config", {}),
        "timeContract": summary.get("timeContract", {}),
        "simulationType": summary.get("simulationType"),
        "rankingSource": summary.get("rankingSource"),
        "candidateSelection": summary.get("candidateSelection"),
        "optimizationConfig": summary.get("optimizationConfig", {}),
    }
    scope = "WALK_FORWARD" if _is_walk_forward(summary_path) else "OOS"
    segment_id = _segment_id(summary_path, summary)
    store.save_model_research(
        _research_record(
            research_id=_history_id(config, summary_path),
            config_hash=canonical_config_hash(research_config),
            topic=_relative_topic(config, summary_path),
            model_id=model_id,
            status="IMPORTED",
            decision="UNKNOWN",
            config_payload=research_config,
            summary=summary,
            artifact_path=summary_path,
            created_at=_file_time(summary_path),
            finished_at=_file_time(summary_path),
            conclusion="历史回测摘要，未自动推断模型选择结论。",
        ),
        [
            _summary_result(
                summary,
                scope=scope,
                segment_id=segment_id,
                rank_ic=None,
            )
        ],
    )


def _research_record(
    *,
    research_id: str,
    config_hash: str,
    topic: str,
    model_id: str | None,
    status: str,
    decision: str,
    config_payload: dict[str, Any],
    summary: dict[str, Any],
    artifact_path: Path,
    created_at: str,
    finished_at: str,
    artifact_hash: str | None = None,
    hypothesis: object = None,
    changed_variable: object = None,
    baseline_research_id: object = None,
    parent_research_id: object = None,
    conclusion: object = None,
) -> dict[str, Any]:
    artifact_file = artifact_path if artifact_path.is_file() else None
    return {
        "research_id": research_id,
        "config_hash": config_hash,
        "topic": topic,
        "hypothesis": _optional_text(hypothesis),
        "changed_variable": _optional_text(changed_variable),
        "baseline_research_id": _optional_text(baseline_research_id),
        "parent_research_id": _optional_text(parent_research_id),
        "model_id": model_id,
        "model_version_id": None,
        "backtest_id": None,
        "status": status,
        "decision": decision,
        "config": config_payload,
        "summary": summary,
        "conclusion": _optional_text(conclusion),
        "artifact_path": str(artifact_path),
        "artifact_hash": artifact_hash or (
            _sha256_file(artifact_file)
            if artifact_file is not None
            else hashlib.sha256(str(artifact_path).encode("utf-8")).hexdigest()
        ),
        "source_hash": None,
        "created_at": created_at,
        "finished_at": finished_at,
    }


def _summary_result(
    summary: dict[str, Any],
    *,
    scope: str,
    segment_id: str,
    rank_ic: float | None,
    backtest_id: str | None = None,
) -> dict[str, Any]:
    months = summary.get("monthlyPerformance") or []
    return {
        "scope": scope,
        "segment_id": segment_id,
        "start_date": str(months[0].get("month")) if months else None,
        "end_date": str(months[-1].get("month")) if months else None,
        "backtest_id": backtest_id,
        "rank_ic": rank_ic,
        "gross_return": _number(
            summary.get("grossReturnBeforeFees", summary.get("grossReturn"))
        ),
        "max_drawdown": _number(summary.get("maxDrawdown")),
        "closed_trades": _optional_int(summary.get("closedTrades")),
        "capital_utilization": _number(
            summary.get("averageCapitalUtilization")
        ),
        "concentration_passed": summary.get("concentrationPassed"),
        "joint_passed": summary.get("jointPassed"),
        "metrics": summary,
    }


def _report_result(
    item: dict[str, Any], scope: str, segment_id: str
) -> dict[str, Any]:
    segments = item.get("segments") or {}
    return {
        "scope": scope,
        "segment_id": segment_id,
        "start_date": segments.get("test_start"),
        "end_date": segments.get("test_end"),
        "backtest_id": None,
        "rank_ic": _number(item.get("rankIcMean")),
        "gross_return": _number(item.get("grossReturn")),
        "max_drawdown": _number(item.get("maxDrawdown")),
        "closed_trades": _optional_int(item.get("closedTrades")),
        "capital_utilization": _number(item.get("averageCapitalUtilization")),
        "concentration_passed": item.get("concentrationPassed"),
        "joint_passed": item.get("jointPassed"),
        "metrics": item,
    }


def _stability_results(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in report.get("windows", []):
        backtest = item.get("backtest") or {}
        metrics = item.get("metrics") or {}
        segments = item.get("segments") or {}
        robustness = item.get("robustness") or {}
        rows.append(
            {
                "scope": "WALK_FORWARD",
                "segment_id": str(item.get("windowId")),
                "start_date": segments.get("test_start"),
                "end_date": segments.get("test_end"),
                "backtest_id": None,
                "rank_ic": _number(metrics.get("rankIcMean")),
                "gross_return": _number(
                    backtest.get("grossReturn", backtest.get("grossReturnBeforeFees"))
                ),
                "max_drawdown": _number(backtest.get("maxDrawdown")),
                "closed_trades": _optional_int(backtest.get("closedTrades")),
                "capital_utilization": _number(
                    backtest.get("averageCapitalUtilization")
                ),
                "concentration_passed": robustness.get("concentrationPassed"),
                "joint_passed": item.get("passed"),
                "metrics": item,
            }
        )
    return rows


def _model_rank_ic(config: AppConfig, model_id: str) -> float | None:
    model = create_research_model(config, resolve_model_spec(model_id))
    metrics_path = model.artifact_dir / "metrics.json"
    if not metrics_path.is_file():
        return None
    metrics = _read_json(metrics_path).get("metrics") or {}
    return _number(metrics.get("rankIcMean"))


def _artifact_model_spec(model_dir: Path) -> ModelSpec:
    metrics_path = model_dir / "metrics.json"
    if not metrics_path.is_file():
        raise ValueError(f"模型指标不存在：{metrics_path}")
    metrics = _read_json(metrics_path)
    time_contract = metrics.get("timeContract") or {}
    sell_window = tuple(time_contract.get("sellWindow") or ())
    buy_window = tuple(time_contract.get("buyWindow") or ())
    if len(sell_window) != 2 or len(buy_window) != 2:
        raise ValueError(f"模型时间合同不完整：{metrics_path}")
    data_level = str(metrics["featureLevel"])
    data_feature = str(metrics.get("dataFeature") or "daily")
    return ModelSpec(
        model_id=str(metrics["modelId"]),
        data_level=data_level,
        dataset_id=f"artifact_{data_level}_{data_feature}",
        algorithm=str(metrics["algorithm"]),
        feature_frequency=data_feature,
        feature_set=str(metrics["featureSet"]),
        business_description=str(metrics.get("businessDescription") or "研究制品"),
        algorithm_parameters=dict(metrics.get("algorithmParameters") or {}),
        training_objective=str(metrics.get("trainingObjective") or "regression"),
        required_fields=tuple(str(value) for value in metrics.get("requiredFields", ())),
        strategy=StrategySpec(
            strategy_id=str(metrics["strategyId"]),
            display_name=str(metrics.get("strategyName") or metrics["strategyId"]),
            label_contract=str(time_contract["labelContract"]),
            signal_timing=str(time_contract.get("signalTiming") or "after-close"),
            rank_ready_time=str(time_contract.get("rankReadyTime") or "15:00"),
            execution_date_offset=int(
                time_contract.get("executionDateOffset", 1)
            ),
            sell_window=(str(sell_window[0]), str(sell_window[1])),
            buy_window=(str(buy_window[0]), str(buy_window[1])),
            price_benchmark=str(time_contract["priceBenchmark"]),
            holding_policy=str(time_contract["holdingPolicy"]),
        ),
    )


def _artifact_rank_ic(model_dir: Path) -> float | None:
    metrics = _read_json(model_dir / "metrics.json").get("metrics") or {}
    return _number(metrics.get("rankIcMean"))


def _portfolio_gate(
    backtest: dict[str, Any], evaluation: dict[str, Any]
) -> dict[str, Any]:
    monthly = list(backtest.get("monthlyPerformance") or [])
    rolling_checks: list[dict[str, Any]] = []
    for start in range(max(0, len(monthly) - 5)):
        window = monthly[start : start + 6]
        if len(window) < 6:
            continue
        profits = [float(item.get("grossProfit") or 0.0) for item in window]
        rolling_checks.append(
            {
                "startMonth": window[0]["month"],
                "endMonth": window[-1]["month"],
                "positiveMonths": sum(value > 0 for value in profits),
                "grossProfit": sum(profits),
                "passed": sum(value > 0 for value in profits) >= 4
                and sum(profits) > 0,
            }
        )
    robustness = evaluation.get("robustness") or {}
    confidence = robustness.get("confidenceIntervals") or {}
    monthly_interval = confidence.get("monthlyBlockReturn95Pct")
    bootstrap_lower = (
        float(monthly_interval[0])
        if isinstance(monthly_interval, list) and len(monthly_interval) == 2
        else None
    )
    concentration_passed = bool(robustness.get("concentrationPassed"))
    checks = {
        "grossReturnPositive": float(backtest.get("grossReturnBeforeFees") or 0.0)
        > 0,
        "maxDrawdownWithin25Pct": abs(float(backtest.get("maxDrawdown") or 0.0))
        <= 0.25,
        "rollingSixMonthStable": bool(rolling_checks)
        and all(item["passed"] for item in rolling_checks),
        "concentrationPassed": concentration_passed,
        "monthlyBootstrapLowerPositive": bootstrap_lower is not None
        and bootstrap_lower > 0,
    }
    return {
        "version": "portfolio-survival-25pct-v1",
        "passed": all(checks.values()),
        "checks": checks,
        "rollingSixMonth": rolling_checks,
        "concentrationPassed": concentration_passed,
        "monthlyBootstrapLower": bootstrap_lower,
    }


def _portfolio_conclusion(gate: dict[str, Any]) -> str:
    if gate.get("passed"):
        return "组合通过收益、25%回撤、滚动六月、集中度和月度重采样生存门槛。"
    failed = [
        key for key, value in (gate.get("checks") or {}).items() if not value
    ]
    return "组合未通过生存门槛：" + "、".join(failed)


def _infer_model_id(path: Path, summary: dict[str, Any]) -> str | None:
    explicit = summary.get("modelId")
    if explicit:
        return str(explicit)
    normalized = str(path).lower().replace("_", "-")
    for spec in all_model_specs():
        if spec.model_id.lower().replace("_", "-") in normalized:
            return spec.model_id
    return None


def _history_id(config: AppConfig, path: Path, suffix: str = "") -> str:
    relative = str(path.relative_to(config.backtest_dir)).replace("\\", "/")
    digest = hashlib.sha256(f"{relative}|{suffix}".encode("utf-8")).hexdigest()
    return f"history-{digest[:20]}"


def _relative_topic(config: AppConfig, path: Path) -> str:
    relative = path.relative_to(config.backtest_dir)
    return relative.parts[0] if len(relative.parts) > 1 else path.parent.name


def _segment_id(path: Path, summary: dict[str, Any]) -> str:
    if path.parent.name.isdigit():
        return f"capital-{path.parent.name}"
    return str(summary.get("backtestId") or path.parent.name)


def _is_walk_forward(path: Path) -> bool:
    normalized = str(path).lower()
    return "walk-forward" in normalized or "wf_" in normalized


def _is_unified_report(report: dict[str, Any]) -> bool:
    return all(key in report for key in ("researchContract", "oos", "walkForward"))


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON 根节点必须是对象：{path}")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _file_time(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()


def _number(value: object) -> float | None:
    return None if value is None else float(value)


def _optional_int(value: object) -> int | None:
    return None if value is None else int(value)


def _optional_float(value: object) -> float | None:
    return None if value is None else float(value)


def _optional_text(value: object) -> str | None:
    return None if value is None else str(value)


# AI_GENERATE_END--3 -----
