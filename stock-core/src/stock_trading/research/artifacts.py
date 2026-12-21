# AI_GENERATE_START----------- -----------------------------

from __future__ import annotations

import hashlib
import json
import pickle
import shutil
import sys
from dataclasses import asdict
from datetime import date, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from uuid import uuid4

import pandas as pd
import pyarrow as pa

from stock_trading.config import AppConfig, TRADING_TIME_CONTRACT
from stock_trading.research.config import (
    ModelSpec,
    PredictionModelSpec,
    QLIB_CONTRACT_VERSION,
    RANKING_CONTRACT_VERSION,
    expected_label_contract,
    expected_qlib_contract,
    strategy_contract,
)
from stock_trading.market.domain import shift_trade_date, to_market_code
from stock_trading.performance import PERFORMANCE_CONTRACT_VERSION

_PROJECT_ROOT = Path(__file__).resolve().parents[3]

_REQUIRED_FILES = (
    "model.pkl",
    "metrics.json",
    "test_predictions.parquet",
)
_TWO_STAGE_SCORE_FORMULA = (
    "profitable_execution_probability_rank_with_conditional_return_tie_break_v2"
)


def model_directory(artifact_dir: Path, spec: ModelSpec) -> Path:
    """返回模型 ID 唯一对应的当前制品目录。"""
    return spec.model_dir(artifact_dir)


def staging_model_directory(target: Path) -> Path:
    return target.with_name(f".{target.name}.{uuid4().hex[:8]}.building")


def replace_model_directory(staging: Path, target: Path) -> None:
    """校验完成后原子替换同一模型 ID 的当前制品。"""
    backup = target.with_name(f".{target.name}.{uuid4().hex[:8]}.previous")
    if target.exists():
        target.replace(backup)
    try:
        staging.replace(target)
    except BaseException:
        if target.exists():
            shutil.rmtree(target)
        if backup.exists():
            backup.replace(target)
        raise
    # 保留上一版模型作为历史基线，不覆盖旧合同制品。


def prediction_artifact_path(model_dir: Path, prediction_date: date) -> Path:
    return model_dir / "predictions" / f"ranking-{prediction_date.isoformat()}.parquet"


def load_valid_prediction_artifact(
    model_dir: Path, prediction_date: date,
) -> pd.DataFrame | None:
    """读取一次排名制品，合同检查通过后返回可复用的数据。"""
    try:
        frame = pd.read_parquet(prediction_artifact_path(model_dir, prediction_date))
        dates = pd.to_datetime(frame["datetime"]).dt.date.unique()
        execution_date = shift_trade_date(prediction_date, 1).isoformat()
        generated = pd.to_datetime(frame["generated_at"], utc=True, errors="coerce")
        earliest = pd.Timestamp(prediction_date).tz_localize("Asia/Shanghai") + pd.Timedelta(hours=15)
        latest = pd.Timestamp(execution_date).tz_localize("Asia/Shanghai") + pd.Timedelta(hours=14)
        contract_valid = (
            frame["execution_date"].eq(execution_date).all()
            and frame["contract_version"].eq(TRADING_TIME_CONTRACT).all()
            and frame["ranking_contract_version"]
            .eq(RANKING_CONTRACT_VERSION)
            .all()
            and generated.notna().all()
            and generated.nunique() == 1
            and generated.ge(earliest).all()
            and generated.lt(latest).all()
        )
    except (OSError, ValueError, KeyError, AttributeError):
        return None
    valid = (
        not frame.empty
        and contract_valid
        and {
            "datetime", "instrument", "model_rank", "stable_rank", "score", "label",
            "ranking_contract_version",
        }.issubset(frame.columns)
        and len(dates) == 1
        and dates[0] == prediction_date
        and frame["instrument"].is_unique
        and frame["score"].notna().all()
        and frame["model_rank"].nunique() == len(frame)
        and frame["stable_rank"].tolist() == list(range(1, len(frame) + 1))
    )
    return frame if valid else None


def prediction_artifact_valid(
    model_dir: Path, prediction_date: date,
) -> bool:
    """保留布尔校验入口；需要内容的调用方直接使用加载函数。"""
    return (
        load_valid_prediction_artifact(model_dir, prediction_date)
        is not None
    )


def _prediction_model_artifacts_valid(directory: Path, spec: PredictionModelSpec) -> bool:
    try:
        if not all((directory / name).is_file() and (directory / name).stat().st_size > 0 for name in _REQUIRED_FILES):
            return False
        metrics = json.loads((directory / "metrics.json").read_text(encoding="utf-8"))
        if not isinstance(metrics, dict):
            return False
        if (
            metrics.get("modelId") != spec.model_id
            or metrics.get("datasetId") != spec.dataset_id
            or metrics.get("algorithm") != "LogisticRegression"
            or metrics.get("trainingObjective") != "direction"
            or metrics.get("featureContract") != spec.feature_contract
            or metrics.get("targetContract") != spec.target_contract
        ):
            return False
        feature_names = metrics.get("featureNames")
        if (
            not isinstance(feature_names, list)
            or not feature_names
            or any(not isinstance(name, str) or not name.strip() for name in feature_names)
            or len(set(feature_names)) != len(feature_names)
        ):
            return False
        with (directory / "model.pkl").open("rb") as stream:
            artifact_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        if metrics.get("modelArtifactHash") != artifact_hash:
            return False
        trained_at = datetime.fromisoformat(metrics["trainedAt"])
        if trained_at.tzinfo is None:
            return False
        segments = metrics["segments"]
        if not isinstance(segments, dict):
            return False
        bounds = [
            date.fromisoformat(segments[key])
            for key in ("train_start", "train_end", "valid_start", "valid_end", "test_start", "test_end")
        ]
        if not (bounds[0] <= bounds[1] < bounds[2] <= bounds[3] < bounds[4] <= bounds[5]):
            return False
        frame = pd.read_parquet(
            directory / "test_predictions.parquet",
            columns=["datetime", "instrument", "score", "model_rank", "model_id", "model_artifact_hash"],
        )
        if frame.empty or frame[["datetime", "instrument", "score", "model_rank", "model_id", "model_artifact_hash"]].isna().any().any():
            return False
        if not frame["model_id"].eq(spec.model_id).all() or not frame["model_artifact_hash"].eq(artifact_hash).all():
            return False
        if not frame["instrument"].map(lambda item: isinstance(item, str) and bool(item.strip())).all():
            return False
        days = pd.to_datetime(frame["datetime"], errors="raise").dt.date
        if days.isna().any() or not days.between(bounds[4], bounds[5]).all():
            return False
        if pd.DataFrame({"day": days, "instrument": frame["instrument"]}).duplicated().any():
            return False
        scores = pd.to_numeric(frame["score"], errors="raise")
        if not scores.between(0.0, 1.0).all():
            return False
        ranks = pd.to_numeric(frame["model_rank"], errors="raise")
        ranked = pd.DataFrame({"day": days, "instrument": frame["instrument"], "score": scores, "rank": ranks})
        ranked = ranked.sort_values(["day", "score", "instrument"], ascending=[True, False, True])
        return ranked["rank"].tolist() == (ranked.groupby("day", sort=False).cumcount() + 1).tolist()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False


def model_artifacts_valid(directory: Path, spec: ModelSpec | PredictionModelSpec) -> bool:
    """检查模型、指标和测试预测是否属于同一模型配置。"""
    if isinstance(spec, PredictionModelSpec):
        return _prediction_model_artifacts_valid(directory, spec)
    try:
        if not all(
            (directory / name).is_file()
            and (directory / name).stat().st_size > 0
            for name in _REQUIRED_FILES
        ):
            return False
        metrics = json.loads((directory / "metrics.json").read_text(encoding="utf-8"))
        prediction_columns = [
            "datetime", "instrument", "score", "model_rank", "stable_rank"
        ]
        if spec.training_objective == "two_stage":
            prediction_columns.extend(
                [
                    "profitable_execution_probability",
                    "conditional_return",
                    "buy_executable",
                    "profitable_execution",
                ]
            )
        predictions = pd.read_parquet(
            directory / "test_predictions.parquet",
            columns=prediction_columns,
        )
        if not isinstance(metrics, dict):
            return False
    except Exception:
        return False
    two_stage_valid = True
    if spec.training_objective == "two_stage":
        diagnostics = metrics.get("tradabilityDiagnostics")
        two_stage_valid = (
            isinstance(diagnostics, dict)
            and diagnostics.get("scoreFormula") == _TWO_STAGE_SCORE_FORMULA
            and predictions["profitable_execution_probability"]
            .between(0.0, 1.0)
            .all()
            and predictions["conditional_return"].notna().all()
            and predictions["buy_executable"].dropna().isin((0.0, 1.0)).all()
            and predictions["profitable_execution"]
            .dropna()
            .isin((0.0, 1.0))
            .all()
        )
    return (
        not predictions.empty
        and predictions["score"].notna().any()
        and predictions[["model_rank", "stable_rank"]].notna().all().all()
        and metrics.get("timeContractVersion") == TRADING_TIME_CONTRACT
        and metrics.get("labelContract") == expected_label_contract(spec)
        and metrics.get("modelId") == spec.model_id
        and metrics.get("strategyId") == spec.strategy.strategy_id
        and metrics.get("algorithm") == spec.algorithm
        and metrics.get("trainingObjective", "regression")
        == spec.training_objective
        and two_stage_valid
    )


def validate_model_artifacts(directory: Path, spec: ModelSpec | PredictionModelSpec) -> None:
    if not model_artifacts_valid(directory, spec):
        raise ValueError(f"训练制品检查失败: {directory}")
    try:
        with (directory / "model.pkl").open("rb") as stream:
            model = pickle.load(stream)
        if isinstance(spec, PredictionModelSpec):
            metrics = json.loads((directory / "metrics.json").read_text(encoding="utf-8"))
            if (
                not isinstance(model, dict)
                or model.get("model_type") != "research_linear_raw_rank"
                or model.get("model_id") != spec.model_id
                or model.get("dataset_id") != spec.dataset_id
                or model.get("feature_contract") != spec.feature_contract
                or model.get("target_contract") != spec.target_contract
                or model.get("feature_names") != metrics["featureNames"]
                or 1 not in model["pipeline"].classes_
            ):
                raise ValueError("方向预测模型制品结构不匹配")
            return
        if spec.training_objective == "two_stage" and (
            not isinstance(model, dict)
            or model.get("type") != "two_stage"
            or model.get("scoreFormula") != _TWO_STAGE_SCORE_FORMULA
        ):
            raise ValueError("两阶段模型制品结构不匹配")
    except Exception as error:
        raise ValueError(f"训练模型无法反序列化: {directory / 'model.pkl'}") from error


def research_input_fingerprint(
    config: AppConfig,
    spec: ModelSpec,
    model_dir: Path,
    qlib_dir: Path,
    *,
    parameters: dict[str, object],
    include_qlib_features: bool = False,
    include_model: bool = True,
) -> dict[str, object]:
    from stock_trading.performance import RESEARCH_STANDARD_VERSION

    effective_parameters = json.loads(json.dumps(parameters, allow_nan=False))
    instrument_paths = sorted((qlib_dir / "instruments").glob("*.txt"))
    qlib_paths = {".contract-version", "calendars/day.txt", "instruments/all.txt"}
    qlib_paths.update(path.relative_to(qlib_dir).as_posix() for path in instrument_paths)
    known_hashes: dict[Path, str] = {}
    prediction_path = model_dir / "test_predictions.parquet"
    codes: set[str] = set()
    if include_model and prediction_path.is_file():
        with pa.memory_map(str(prediction_path), "r") as source:
            content = source.read_buffer()
            known_hashes[prediction_path] = hashlib.sha256(content).hexdigest()
            predictions = pd.read_parquet(pa.BufferReader(content), columns=["instrument"])
            codes.update(to_market_code(value) for value in predictions["instrument"].unique())
    elif include_qlib_features:
        for path in instrument_paths:
            content = path.read_bytes()
            known_hashes[path] = hashlib.sha256(content).hexdigest()
            codes.update(
                to_market_code(line.split()[0])
                for line in content.decode("utf-8").splitlines()
                if line.strip()
            )
    if include_qlib_features:
        feature_paths = [
            path.relative_to(qlib_dir).as_posix()
            for path in (qlib_dir / "features").rglob("*.bin")
        ]
        qlib_paths.update(feature_paths or ["features/"])
    market_paths = {"raw/stock/stocks.parquet"}
    for code in sorted(codes):
        market_paths.add(f"raw/daily/code={code}/bars.parquet")
        if spec.strategy.price_benchmark == "window-vwap":
            market_paths.add(f"derived/minute5_summary/code={code}/windows.parquet")
        if spec.data_level == "L3":
            market_paths.add(f"derived/minute1_morning_summary/code={code}/features.parquet")
    source_paths = {"pyproject.toml"}
    source_paths.update(
        path.relative_to(_PROJECT_ROOT).as_posix()
        for path in (_PROJECT_ROOT / "src" / "stock_trading").rglob("*.py")
    )
    sources = _fingerprint_files(_PROJECT_ROOT, source_paths, known_hashes)
    qlib = _fingerprint_files(qlib_dir, qlib_paths, known_hashes)
    market = _fingerprint_files(config.market_dir, market_paths, known_hashes)
    model = (
        _fingerprint_files(model_dir, {"model.pkl", "metrics.json"}, known_hashes)
        if include_model else None
    )
    prediction_hash = (
        known_hashes.get(prediction_path, "MISSING") if include_model else None
    )
    dependencies: dict[str, str] = {}
    for name in ("numpy", "pandas", "pyarrow", "pyqlib", "lightgbm", "xgboost"):
        try:
            dependencies[name] = version("xgboost-cpu" if name == "xgboost" else name)
        except PackageNotFoundError:
            dependencies[name] = "MISSING"
    payload = {
        "version": "research-input-v1",
        "sourceHash": sources["hash"],
        "dataHash": _fingerprint_hash({"qlib": qlib["hash"], "market": market["hash"]}),
        "modelHash": model["hash"] if model is not None else None,
        "modelArtifactHash": known_hashes.get(model_dir / "model.pkl") if include_model else None,
        "predictionHash": prediction_hash,
        "modelSpec": asdict(spec),
        "parameters": effective_parameters,
        "contracts": {
            "trading": TRADING_TIME_CONTRACT,
            "qlib": QLIB_CONTRACT_VERSION,
            "expectedQlib": expected_qlib_contract(spec),
            "ranking": RANKING_CONTRACT_VERSION,
            "performance": PERFORMANCE_CONTRACT_VERSION,
            "research": RESEARCH_STANDARD_VERSION,
            "strategy": strategy_contract(spec),
        },
        "dependencies": dependencies,
        "python": ".".join(str(value) for value in sys.version_info[:3]),
        "pythonImplementation": sys.implementation.name,
        "includeQlibFeatures": include_qlib_features,
        "includeModel": include_model,
    }
    return {
        **payload,
        "hash": _fingerprint_hash(payload),
        "files": {
            "source": sources["files"],
            "qlib": qlib["files"],
            "market": market["files"],
            "model": model["files"] if model is not None else [],
            "prediction": [
                {"path": "test_predictions.parquet", "sha256": prediction_hash}
            ] if include_model else [],
        },
    }


def _fingerprint_files(
    root: Path, names: set[str], known_hashes: dict[Path, str]
) -> dict[str, object]:
    files: list[dict[str, str]] = []
    for name in sorted(names):
        path = root / name
        if path not in known_hashes:
            if path.is_file():
                digest = hashlib.sha256()
                with path.open("rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(chunk)
                known_hashes[path] = digest.hexdigest()
            else:
                known_hashes[path] = "MISSING"
        files.append({"path": name, "sha256": known_hashes[path]})
    return {"hash": _fingerprint_hash(files), "files": files}


def _fingerprint_hash(payload: object) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# AI_GENERATE_END----------- -----------------------------
