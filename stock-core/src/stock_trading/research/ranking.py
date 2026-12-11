# AI_GENERATE_START -
from __future__ import annotations

import pandas as pd


DEFAULT_RANK_SMOOTHING_WEIGHTS = (1.0, 0.0, 0.0)


def rank_prediction_history(
    frame: pd.DataFrame,
    rank_weights: tuple[float, float, float] = DEFAULT_RANK_SMOOTHING_WEIGHTS,
) -> pd.DataFrame:
    """按交易日生成完整模型排名，并仅用此前交易日计算平滑排名。"""
    ordered = frame.sort_values(
        ["datetime", "score", "instrument"],
        ascending=[True, False, True],
    ).reset_index(drop=True)
    ordered["model_rank"] = ordered.groupby("datetime", sort=True).cumcount() + 1
    ranked_days: list[pd.DataFrame] = []
    historical: list[pd.Series] = []
    for _, day in ordered.groupby("datetime", sort=True):
        day = day.copy()
        current = day.set_index("instrument")["model_rank"] / max(len(day), 1)
        stable_score = stable_rank_scores(
            current, historical[-5:], rank_weights
        )
        day["stable_rank_score"] = day["instrument"].map(stable_score)
        day = day.sort_values(
            ["stable_rank_score", "score", "instrument"],
            ascending=[True, False, True],
        ).reset_index(drop=True)
        day["stable_rank"] = range(1, len(day) + 1)
        ranked_days.append(day)
        historical.append(current)
    return pd.concat(ranked_days, ignore_index=True)


def stable_rank_scores(
    current: pd.Series,
    historical: list[pd.Series],
    rank_weights: tuple[float, float, float] = DEFAULT_RANK_SMOOTHING_WEIGHTS,
) -> pd.Series:
    """按指定权重合并当日、近三日和近五日标准化排名。"""
    if len(rank_weights) != 3 or any(weight < 0 for weight in rank_weights):
        raise ValueError("rank smoothing weights must contain three non-negative values")
    if sum(rank_weights) <= 0:
        raise ValueError("rank smoothing weights must have a positive sum")
    current_weight, history3_weight, history5_weight = rank_weights
    values = pd.DataFrame(index=current.index)
    values["current"] = current
    for index, series in enumerate(historical, start=1):
        values[f"source{index}"] = series.reindex(values.index)
    components = [("current", current_weight)]
    if historical:
        history_columns = [column for column in values if column.startswith("source")]
        values["history3"] = values[history_columns[-3:]].mean(axis=1)
        values["history5"] = values[history_columns[-5:]].mean(axis=1)
        components.extend(
            (("history3", history3_weight), ("history5", history5_weight))
        )
    weighted = pd.Series(0.0, index=values.index)
    weights = pd.Series(0.0, index=values.index)
    for column, weight in components:
        available = values[column].notna()
        weighted.loc[available] += values.loc[available, column] * weight
        weights.loc[available] += weight
    return weighted / weights.where(weights.gt(0))
# AI_GENERATE_END -
