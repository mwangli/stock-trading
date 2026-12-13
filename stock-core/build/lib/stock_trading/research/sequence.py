# AI_GENERATE_START---

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


class GRUReturnRegressor:
    """在 CPU 上使用连续交易日特征窗口预测原始收益率."""

    def __init__(
        self,
        sequence_length: int = 20,
        hidden_size: int = 32,
        epochs: int = 10,
        batch_size: int = 2048,
        patience: int = 3,
        max_train_samples: int = 250000,
        random_state: int = 20261212,
        n_jobs: int = 2,
    ) -> None:
        settings = (
            sequence_length, hidden_size, epochs, batch_size, patience,
            max_train_samples, n_jobs,
        )
        if any(not isinstance(value, int) or value < 1 for value in settings):
            raise ValueError("GRU 窗口、维度、轮数、批量、耐心、样本上限和线程数必须为正整数")
        self.sequence_length = sequence_length
        self.hidden_size = hidden_size
        self.epochs = epochs
        self.batch_size = batch_size
        self.patience = patience
        self.max_train_samples = max_train_samples
        self.random_state = random_state
        self.n_jobs = n_jobs

    def fit(
        self,
        train_features: pd.DataFrame,
        train_target: pd.Series,
        valid_features: pd.DataFrame,
        valid_target: pd.Series,
        *,
        calendar: pd.DatetimeIndex,
    ) -> GRUReturnRegressor:
        """保留无标签历史，仅用训练块拟合标准化参数并按完整验证集早停."""
        import torch

        train = self._check_features(train_features)
        valid = self._check_features(valid_features, columns=train.columns)
        if train.empty or valid.empty:
            raise ValueError("GRU 训练和验证特征均不能为空")
        if train.index.get_level_values("datetime").max() >= valid.index.get_level_values("datetime").min():
            raise ValueError("GRU 训练块必须严格早于验证块")
        calendar = pd.DatetimeIndex(calendar).copy()
        if calendar.empty or calendar.hasnans or not calendar.is_unique or not calendar.is_monotonic_increasing:
            raise ValueError("GRU 交易日历必须非空、无缺失、唯一且递增")
        train_y = self._target_values(train_target, train.index)
        valid_y = self._target_values(valid_target, valid.index)
        finite_y = train_y[np.isfinite(train_y)]
        if not len(finite_y):
            raise ValueError("GRU 训练块没有有效目标")

        self.feature_names_in_ = train.columns.copy()
        self.n_features_in_ = len(train.columns)
        self.calendar_ = calendar
        train_values = train.to_numpy(dtype=np.float64, na_value=np.nan)
        finite = np.isfinite(train_values)
        counts = finite.sum(axis=0)
        self.feature_mean_ = np.divide(
            np.where(finite, train_values, 0.0).sum(axis=0),
            counts,
            out=np.zeros(self.n_features_in_, dtype=np.float64),
            where=counts > 0,
        )
        train_values = np.where(finite, train_values, self.feature_mean_)
        self.feature_scale_ = train_values.std(axis=0)
        self.feature_scale_[self.feature_scale_ == 0.0] = 1.0
        self.target_mean_ = float(finite_y.mean())
        self.target_scale_ = float(finite_y.std()) or 1.0
        del train_values, finite

        frame = pd.concat([train, valid]).sort_index(level=["instrument", "datetime"])
        values = self._standardize(frame)
        eligible = self._window_mask(frame.index)
        aligned_train = pd.Series(train_y, index=train.index).reindex(frame.index).to_numpy()
        aligned_valid = pd.Series(valid_y, index=valid.index).reindex(frame.index).to_numpy()
        train_ends = np.flatnonzero(eligible & np.isfinite(aligned_train))
        valid_ends = np.flatnonzero(eligible & np.isfinite(aligned_valid))
        if not len(train_ends) or not len(valid_ends):
            raise ValueError("GRU 训练和验证块均需包含有标签且交易日连续的完整窗口")
        rng = np.random.default_rng(self.random_state)
        if len(train_ends) > self.max_train_samples:
            train_ends = np.sort(rng.choice(train_ends, self.max_train_samples, replace=False))
        self.training_index_ = frame.index[train_ends].copy()
        self.training_rows_ = len(train_ends)
        self.validation_rows_ = len(valid_ends)
        targets = np.where(np.isfinite(aligned_train), aligned_train, aligned_valid)
        targets = ((targets - self.target_mean_) / self.target_scale_).astype(np.float32)
        offsets = np.arange(self.sequence_length - 1, -1, -1)
        self.training_history_: list[dict[str, int | float]] = []
        best_loss = float("inf")
        stale_epochs = 0
        torch.set_num_threads(self.n_jobs)
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(self.random_state)
            network = self._new_network(torch)
            optimizer = torch.optim.Adam(network.parameters(), lr=1e-3)
            for epoch in range(1, self.epochs + 1):
                network.train()
                total_loss = 0.0
                order = rng.permutation(train_ends)
                for start in range(0, len(order), self.batch_size):
                    ends = order[start:start + self.batch_size]
                    inputs = torch.from_numpy(values[ends[:, None] - offsets])
                    expected = torch.from_numpy(targets[ends])
                    optimizer.zero_grad(set_to_none=True)
                    loss = torch.nn.functional.mse_loss(self._forward(network, inputs), expected)
                    loss.backward()
                    optimizer.step()
                    total_loss += float(loss.detach().item()) * len(ends)
                network.eval()
                validation_loss = 0.0
                with torch.inference_mode():
                    for start in range(0, len(valid_ends), self.batch_size):
                        ends = valid_ends[start:start + self.batch_size]
                        inputs = torch.from_numpy(values[ends[:, None] - offsets])
                        expected = torch.from_numpy(targets[ends])
                        loss = torch.nn.functional.mse_loss(self._forward(network, inputs), expected)
                        validation_loss += float(loss.item()) * len(ends)
                train_loss = total_loss / len(train_ends)
                validation_loss /= len(valid_ends)
                if not np.isfinite(train_loss) or not np.isfinite(validation_loss):
                    raise ValueError("GRU 训练产生非有限损失")
                self.training_history_.append({
                    "epoch": epoch, "train_loss": train_loss, "valid_loss": validation_loss,
                })
                if validation_loss < best_loss:
                    best_loss = validation_loss
                    self.best_epoch_ = epoch
                    self.state_dict_ = {
                        name: tensor.detach().cpu().numpy().copy()
                        for name, tensor in network.state_dict().items()
                    }
                    stale_epochs = 0
                else:
                    stale_epochs += 1
                    if stale_epochs >= self.patience:
                        break
        history_rows = self.sequence_length - 1
        self.history_ = (
            frame.groupby(level="instrument", sort=False).tail(history_rows).copy()
            if history_rows else frame.iloc[:0].copy()
        )
        return self

    def predict(
        self,
        features: pd.DataFrame,
        *,
        history: pd.DataFrame | None = None,
    ) -> np.ndarray:
        """按输入行序预测；历史不足或跨股票、缺失交易日的窗口返回 NaN."""
        if not hasattr(self, "state_dict_"):
            raise ValueError("GRU 尚未拟合")
        features = self._check_features(features, columns=self.feature_names_in_)
        context = self.history_ if history is None else self._check_features(
            history, columns=self.feature_names_in_,
        )
        frame = pd.concat([context, features])
        frame = frame.loc[~frame.index.duplicated(keep="last")].sort_index(
            level=["instrument", "datetime"],
        )
        positions = frame.index.get_indexer(features.index)
        eligible = self._window_mask(frame.index)[positions]
        result = np.full(len(features), np.nan, dtype=np.float64)
        if not eligible.any():
            return result

        import torch

        torch.set_num_threads(self.n_jobs)
        with torch.random.fork_rng(devices=[]):
            torch.manual_seed(self.random_state)
            network = self._new_network(torch)
        network.load_state_dict({
            name: torch.from_numpy(value) for name, value in self.state_dict_.items()
        })
        network.eval()
        values = self._standardize(frame)
        ends = positions[eligible]
        output_rows = np.flatnonzero(eligible)
        offsets = np.arange(self.sequence_length - 1, -1, -1)
        with torch.inference_mode():
            for start in range(0, len(ends), self.batch_size):
                batch_ends = ends[start:start + self.batch_size]
                inputs = torch.from_numpy(values[batch_ends[:, None] - offsets])
                predictions = self._forward(network, inputs).numpy().astype(np.float64)
                result[output_rows[start:start + self.batch_size]] = (
                    predictions * self.target_scale_ + self.target_mean_
                )
        return result

    @staticmethod
    def _check_features(
        frame: pd.DataFrame,
        *,
        columns: pd.Index | None = None,
    ) -> pd.DataFrame:
        if not isinstance(frame.index, pd.MultiIndex) or list(frame.index.names) != ["datetime", "instrument"]:
            raise ValueError("GRU 特征索引必须为 MultiIndex('datetime', 'instrument')")
        if not frame.index.is_unique or frame.index.to_frame(index=False).isna().any().any():
            raise ValueError("GRU 特征索引必须唯一且无缺失")
        if not pd.api.types.is_datetime64_any_dtype(frame.index.get_level_values("datetime")):
            raise ValueError("GRU datetime 索引必须为日期时间类型")
        if frame.columns.empty or not frame.columns.is_unique:
            raise ValueError("GRU 特征列必须非空且唯一")
        if columns is not None and not frame.columns.equals(columns):
            raise ValueError("GRU 特征列及顺序必须与训练时一致")
        if not all(pd.api.types.is_numeric_dtype(dtype) for dtype in frame.dtypes):
            raise ValueError("GRU 特征必须为数值")
        return frame

    @staticmethod
    def _target_values(target: pd.Series, index: pd.MultiIndex) -> np.ndarray:
        if not isinstance(target, pd.Series) or not target.index.is_unique:
            raise ValueError("GRU 目标必须为索引唯一的 Series")
        return target.reindex(index).to_numpy(dtype=np.float64, na_value=np.nan)

    def _standardize(self, frame: pd.DataFrame) -> np.ndarray:
        values = frame.to_numpy(dtype=np.float64, na_value=np.nan)
        values = np.where(np.isfinite(values), values, self.feature_mean_)
        return ((values - self.feature_mean_) / self.feature_scale_).astype(np.float32)

    def _window_mask(self, index: pd.MultiIndex) -> np.ndarray:
        """为按股票、日期排序的行一次性计算连续窗口终点，不物化全部窗口."""
        rows = np.arange(len(index))
        if not len(rows):
            return np.zeros(0, dtype=bool)
        days = self.calendar_.get_indexer(index.get_level_values("datetime"))
        instruments = index.get_level_values("instrument").to_numpy()
        breaks = np.ones(len(rows), dtype=bool)
        breaks[1:] = (
            (instruments[1:] != instruments[:-1])
            | (days[1:] != days[:-1] + 1)
            | (days[:-1] < 0)
        )
        run_start = np.maximum.accumulate(np.where(breaks, rows, 0))
        return (days >= 0) & (rows - run_start >= self.sequence_length - 1)

    def _new_network(self, torch: Any) -> Any:
        return torch.nn.ModuleDict({
            "gru": torch.nn.GRU(
                self.n_features_in_, self.hidden_size, batch_first=True,
                device="cpu", dtype=torch.float32,
            ),
            "output": torch.nn.Linear(
                self.hidden_size, 1, device="cpu", dtype=torch.float32,
            ),
        })

    @staticmethod
    def _forward(network: Any, inputs: Any) -> Any:
        sequence, _ = network["gru"](inputs)
        return network["output"](sequence[:, -1, :]).squeeze(-1)

# AI_GENERATE_END---
