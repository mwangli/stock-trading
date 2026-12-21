# AI_GENERATE_START --

from __future__ import annotations

import pandas as pd


def rank_prediction_history(frame: pd.DataFrame) -> pd.DataFrame:
    """按交易日和模型分数生成完整横截面排名。"""
    ordered = frame.sort_values(
        ["datetime", "score", "instrument"],
        ascending=[True, False, True],
    ).reset_index(drop=True)
    ordered["model_rank"] = ordered.groupby("datetime", sort=True).cumcount() + 1
    return ordered


def model_ranks_valid(frame: pd.DataFrame) -> bool:
    required = ["datetime", "instrument", "score", "model_rank"]
    if frame.empty or not set(required).issubset(frame.columns):
        return False
    if frame[required].isna().any().any() or frame.duplicated(["datetime", "instrument"]).any():
        return False
    ordered = frame.sort_values(["datetime", "score", "instrument"], ascending=[True, False, True])
    expected = ordered.groupby("datetime", sort=False).cumcount() + 1
    return bool(ordered["model_rank"].eq(expected).all())


# AI_GENERATE_END --
