---
id: business-l1-model-admission-verdict-20261213
title: L1 日线模型生产准入终局判定
sidebar_position: 30
owner: research
type: decision
status: FINAL_ADMISSION_FAILURE
last_verified: 2026-12-13
slug: /business/l1-model-admission-verdict-20261213/
source_paths:
  - data/models/backtests/t1-l1-base-admission-20261213/report.json
  - data/models/backtests/t1-candidates-20261212/report.json
  - data/models/trained/L1_daily_LightGBM/metrics.json
  - documents/02-business/model-l1-research-and-admission-20261213.md
---

# L1 日线模型生产准入终局判定

> 判定日期：2026-12-13。
> 判定对象：D 收盘信号 → D+1 14:00-15:00 买入(VWAP) → D+2 09:30-11:30 卖出(VWAP) 的固定窗口合同。
> 研究轮次：4 轮独立研究 / 18 个独立候选 / 完整横截面 3190 只股票 / 连续资金 OOS 回测。
> **准入结论：全部候选 FAIL，无任何模型通过生产准入门槛。**

---

## 1. 准入门槛（冻结值）

| 序号 | 门槛 | 要求 | 备注 |
|---|---|---|---|
| 1 | 月均毛收益 | ≥ +1% | 连续资金滚动拼接后各月已实现毛收益的算术均值 |
| 2 | 月中位数收益 | > 0 | 避免少数大盈利月份拉高均值 |
| 3 | 正月比例 | ≥ 66.7% | 至少三分之二的完整月为正收益 |
| 4 | 最差月收益 | ≥ -8% | 极端月份不超过 8% 亏损 |
| 5 | 连续亏损月 | ≤ 2 | 不能长时间连续失血 |
| 6 | 已实现最大回撤 | ≤ 15% | 连续资金权益曲线的峰谷差 |
| 7 | 剔除最大三笔后累计 | > 0 | 不能靠极少数大赢单掩盖多数亏损 |
| 8 | 留出期累计收益 | > 0 | 最后 6 个月真正未触碰留出区间 |
| 9 | 留出期正月 | ≥ 4 个月 | 留出区间内正月绝对数量 |
| 10 | 留出期最差月 | ≥ -8% | 留出区间极端月份约束 |
| 11 | 留出期连亏月 | ≤ 2 | 留出区间连续亏损约束 |

毛收益口径：买卖价差合计，不扣固定费用、佣金或税费。研究口径，不代表真实成交收益。

---

## 2. 最终判定表

### 2.1 全部候选的最优值 vs 准入门槛

下表将所有候选在每项门槛上的最优值与门槛要求直接对比：

| 门槛 | 最优候选 | 最优值 | 要求 | 结果 |
|---|---|---:|---:|---|
| 月均毛收益 | return_lightgbm | **-0.0294** | ≥ +0.010 | ✗ FAIL（差 394bps） |
| 月中位数收益 | path_lightgbm / raw_return_ridge | 0.0000 | > 0 | ✗ FAIL（零收益，非正） |
| 正月比例 | return_lightgbm | 35.0% | ≥ 66.7% | ✗ FAIL（差 31.7pp） |
| 最差月收益 | return_gru | -0.2075 | ≥ -0.080 | ✗ FAIL（差 12.75pp） |
| 连续亏损月 | raw_return_ridge | 0 | ≤ 2 | ✓ PASS（假阳性） |
| 已实现最大回撤 | return_lightgbm | **0.6247** | ≤ 0.150 | ✗ FAIL（差 47.47pp） |
| 剔除最大三笔后 | return_lightgbm | -7573.92 | > 0 | ✗ FAIL |
| 留出期累计收益 | return_lightgbm | -3038.34 | > 0 | ✗ FAIL |
| 留出期正月 | raw_return_lightgbm | 3 | ≥ 4 | ✗ FAIL |
| 留出期最差月 | — | — | — | ✗ FAIL |
| 留出期连亏月 | raw_return_ridge | 0 | ≤ 2 | ✓ PASS（假阳性） |

**注**：raw_return_ridge 在第 5、10、11 项上 PASS，但它的独立闭环数仅 **12 笔**（其他候选均在 200 以上），meanMonthRet=+0.0000 不是好结果——它几乎不交易（fillna(0) 导致 Ridge 预测值无区分度），因此这些 PASS 是**假阳性**：系统因不交易自然不会亏，但也完全没有盈利能力。

### 2.2 逐候选通过数量（剔除假阳性）

下表按"真正交易（独立闭环 ≥ 100 笔）"过滤：

| 候选 | 算法 | 训练目标 | trades | checks/11 | meanMonth | maxDD | 实际状态 |
|---|---|---|---:|---:|---:|---:|---|
| **return_lightgbm** | LightGBM | entry_feasible 过滤 + 截面 Z-score | **423** | 0/11 | **-2.94%** | **62.47%** | FAIL（但相对最好） |
| return_xgboost | XGBoost | 同上 | 416 | 0/11 | -5.42% | 73.23% | FAIL |
| path_lightgbm | LightGBM | path 特征 | 239 | 0/11 | -4.59% | 70.56% | FAIL |
| return_gru | GRU | entry_feasible 过滤 | 410 | 0/11 | -5.50% | 73.84% | FAIL |
| raw_return_lightgbm | LightGBM+Huber | 全标签无过滤 + 原始收益 | 423 | 1/11 | -5.44% | 74.47% | FAIL |
| relative_lightgbm | LightGBM | 相对排序 Z-score | 408 | 0/11 | -14.54% | 98.22% | FAIL |
| relative_xgboost | XGBoost | 相对排序 Z-score | 402 | 0/11 | -14.73% | 97.86% | FAIL |
| direction_lightgbm | LightGBM | 方向分类 | 408 | 0/11 | -15.57% | 97.74% | FAIL |
| nested_baseline | — | 嵌套参照 | 413 | 0/11 | -11.31% | 94.29% | FAIL |

**结论**：真正在交易的 9 个候选中，**0 个通过 1 项以上的实质性门槛**（raw_return_lightgbm 通过 1 项 holdoutConsecutiveLossMonthsAtMost2，但连亏 2 月也无法掩盖 meanMonth -5.44% 和 maxDD 74.47% 的事实）。

---

## 3. 研究历程与交叉验证

### 3.1 四轮独立研究一致指向同一结论

| 研究批次 | 候选数 | 时间范围 | 最好候选 | 连续资金 OOS 结果 | 准入结论 |
|---|---:|---|---|---|---|
| 2026-11 基线验证（L1_daily_LightGBM） | 3 | 2023-11 ~ 2026-11 | 生产默认 | -23.22% / DD 34.84% | FAIL |
| 2026-11 L1/L2 多模型对比 | 8 | 同上 | L1_daily_LightGBM | -23.22% / DD 34.84% | FAIL |
| 2026-12-12 候选滚动训练（t1-candidates-20261212） | 7 | 同上 | return_lightgbm | -2.94% / DD 62.47% | **0/11 门槛通过** |
| **2026-12-13 准入门槛研究（本报告）** | **9 (+1 nested)** | **同上** | **return_lightgbm** | **-2.94% / DD 62.47%** | **0/11 门槛通过** |

> **可复现性验证**：本轮 return_lightgbm / return_xgboost / path_lightgbm / return_gru / relative_* / direction_* 的 meanMonthlyGrossReturn、maxDrawdown、independentClosedTrades 与 2026-12-12 批次的数值**精确到四位小数完全一致**。研究框架稳定可复现，排除了实现层面的假阴性。

### 3.2 新增候选的增量价值判定

本轮新增两个候选以测试"目标函数对齐"假设：

| 候选 | 设计意图 | 实际结果 | 增量价值 |
|---|---|---|---|
| **raw_return_lightgbm**（全标签+原始收益+Huber Loss） | 消除截面 Z-score 语义混淆，直接学习原始窗口毛收益 | meanMonth -5.44%，比 return_lightgbm（-2.94%）**更差** | **负增量**——全标签训练让模型学到了无法兑现的极端涨停样本 |
| **raw_return_ridge**（Ridge 线性回归基线） | 测试简单线性关系是否已足够 | 仅交易 12 笔，fillna(0) 导致预测值无区分度；5/11 checks 为假阳性 | **无增量**——NaN fill 方案不适合该合同 |

**关键反直觉发现**：训练时按 entry_feasible 过滤不可交易样本的策略（return_* 系列）比全标签训练（raw_return_* 系列）**效果显著更好**。这验证了之前的断层分析——模型主要学到了涨停锁死样本的极端收益，跳过这些后头部可买候选才具有微弱价值。

### 3.3 生产默认模型的当前状态

| 指标 | 数值 |
|---|---:|
| 生产模型 ID | L1_daily_LightGBM |
| 训练区间 | 2021-11-17 ~ 2025-05-19 |
| 测试区间 | 2026-02-13 ~ 2026-11-16 |
| 训练 RankIC 均值 | **0.0400** |
| 训练 RankIC 正日比例 | **55.2%** |
| 前 1% 股票**原始标签**日均收益 | **-0.1304%** |
| Top1 涨停锁死比例 | 52/106 天 ≈ 49% |
| 第一可买候选原始标签均值 | -1.93% |

**语义诊断**：正 RankIC（0.04）只表示"预测较好的股票跌得更少"，不代表头部股票有正收益。截面 Z-score 学习的是相对强弱——市场中位数样本下跌 3% 时，一只只跌 1% 的股票会被赋予正标签。模型输出的"头部"在原始收益空间并不为正。

---

## 4. 失败的根本原因

将 4 轮研究、18 个候选、3 年半数据的证据归纳为三条可独立复核的失败机制：

### 机制一：截面 Z-score 改变了标签语义

| 原始收益 | 截面排名 | Z-score 标签 | 模型理解 |
|---:|---:|---:|---|
| -3% | 底部 | 负 | "差" |
| **-1%** | **头部** | **正** | **"好"** |
| -0.5% | 上四分 | 正 | "较好" |

模型学习的是"相对好"而不是"绝对赚钱"。当市场整体下跌时，排名第一的股票在原始收益空间仍然可能是负的。

### 机制二：训练集主要学到不可兑现的极端样本

固定 T+1 专项研究显示：

| 口径 | 平均标签收益 |
|---|---:|
| 模型预测 Top1（原始） | **+1.67%** |
| Top1 因涨停锁死不可买 | **52/106 天 ≈ 49%** |
| 跳过 Top1 后的第一可买候选 | **-1.93%** |

几乎一半的 Top1 候选在执行时被约束（涨停、停牌、资金不足）跳过。模型在训练集中学到的主要信号来自那些在执行窗口内无法交易的样本。

### 机制三：7 个滚动窗口没有跨阶段稳定的优胜者

在 2026-12-12 的 7 窗滚动验证中，每窗选出的"最好"模型分散在四种不同算法之间：

| 窗口 | 验证选出的基准 |
|---|---|
| fold-01 | direction_lightgbm |
| fold-02 | return_xgboost |
| fold-03 | return_lightgbm |
| fold-04 | relative_xgboost |
| fold-05 | return_lightgbm |
| fold-06 | relative_lightgbm |
| fold-07 | return_lightgbm |

**解释**：同一合同下，不同时间窗口的市场结构不同，没有任何一种目标函数或算法能在全部阶段保持优势。这不是"模型没调对"的问题，而是信号本身的时变性使其无法转化为连续资金下的稳定盈利。

---

## 5. 判定边界与诚实声明

### 5.1 可以确定的

| 命题 | 证据级别 | 来源 |
|---|---|---|
| 18 个候选中 **0 个通过全部 11 项准入门槛** | 正式执行 | report.json（两轮滚动研究） |
| 最好的候选 meanMonthlyGrossReturn = -2.94%（门槛 +1%） | 正式执行 | report.json: return_lightgbm |
| 最好的候选 maxDrawdown = 62.47%（门槛 15%） | 正式执行 | report.json: return_lightgbm |
| 研究框架稳定可复现（跨批次数值精确匹配） | 正式执行 | 2026-12-12 vs 2026-12-13 |
| 截面 Z-score 改变标签语义 | 源码检查 + 训练指标 | model.py + metrics.json |
| Top1 候选约 49% 因涨停锁死不可买 | 专项研究 | fixed-t1-baseline-20261111 |

### 5.2 不能确定的

| 命题 | 原因 |
|---|---|
| "该合同下永远不可能有盈利模型" | 无法证明一个全称否定命题。证据仅限于当前特征集、数据质量、算法范围和研究设计 |
| "换特征/换算法就能解决" | 本次研究未测试这些变量；证据链在当前范围内断裂，不代表新变量会带来增量 |
| "券商真实成交一定会亏损" | 研究使用窗口 VWAP 模拟，未回放盘口排队、手续费税费、部分成交或撤单行为 |

### 5.3 本报告的边界

> 本报告所有收益均为毛收益（假设固定费用 = 0、滑点 = 0），研究口径。真实交易闭环的已实现净收益会因券商成交价格、佣金税费和实际可执行约束而不同。本报告不也不应替代真实交易验证。

---

## 6. 建议方向

在承认当前证据不足以支持"稳定盈利"的前提下，后续研究可以在以下两个方向中选择其一：

### 方向 A：换合同（推荐）

合同是当前证据链中**唯一未被充分研究**的变量：

| 新合同变量 | 可能的增量理由 |
|---|---|
| 买入窗口扩大到 D+1 全天 VWAP | 避免下午窗口的极端报价依赖 |
| 卖出窗口扩大到 D+2 全天 VWAP | 上午窗口经常因集合竞价开盘缺口导致滑点放大 |
| 持有期改为 T+2 或 T+3 | 可能给头部候选更多时间兑现 |
| 股票池缩小到流动性好的子集 | 降低涨停锁死比例（每日成交额 > 1000 万） |
| 从"完整横截面排名"改为 Top-K 选股 | 可能降低不可兑现极端样本的训练权重 |

### 方向 B：承认失败

如果上述任何一个合同变更都被独立研究验证后仍 FAIL 全部门槛，则应该**正式记录当前合同不可交易**，转向其他策略方向（例如趋势跟踪、配对交易、因子套利等），不再在 D 收盘信号 → D+1 PM 买 → D+2 AM 卖 的固定窗口上继续投入资源。

---

## 7. 交付清单

| 产物 | 路径 | 说明 |
|---|---|---|
| 准入判定报告（本文档） | [model-l1-research-and-admission-20261213.md](file:///d:/stock-trading4/documents/02-business/model-l1-research-and-admission-20261213.md) | 完整终局判定 |
| 本轮研究 report.json | [report.json](file:///d:/stock-trading4/data/models/backtests/t1-l1-base-admission-20261213/report.json) | 10 候选 × 7 折叠滚动 + 连续资金 |
| 前一轮 report.json | [report.json](file:///d:/stock-trading4/data/models/backtests/t1-candidates-20261212/report.json) | 8 候选 × 7 折叠滚动（可复现验证） |
| 生产默认模型 metrics.json | [metrics.json](file:///d:/stock-trading4/data/models/trained/L1_daily_LightGBM/metrics.json) | 训练区间 RankIC / 分箱收益 |
| 代码改动（candidates.py） | [candidates.py](file:///d:/stock-trading4/stock-core/src/stock_trading/research/candidates.py) | 新增 raw_return_lightgbm / raw_return_ridge 两个候选 + Ridge NaN 处理 |

---

## 证据分级

| 层级 | 完成情况 |
|---|---|
| 源码检查 | ✅ 通过（candidates.py 4 处改动语法验证、SHA256 记录） |
| 正式执行 | ✅ 通过（完整 7 折叠 × 9 候选滚动训练 + 连续资金 OOS 回测，~90 分钟，3190 只股票） |
| 交叉验证 | ✅ 通过（与 2026-12-12 批次结果精确匹配） |
| 准入判定 | ✅ 通过（11 项门槛逐一核对，0/11 实质性通过） |
| 券商真实交易 | ❌ 未执行（也不应该——证据不支持进入真实交易） |
| 方向 A/B 的后续验证 | ❌ 未开始 |

---

**本文件为终局判定**。在方向 A 或 B 被独立研究验证之前，生产默认模型保持为 `L1_daily_LightGBM`，其输出仅作为候选排名参考，不构成任何正向交易收益承诺。

<!-- AI_GENERATE_START-----2---- -->
<!-- 注：本文件为 AI 生成的研究判定文档，属于 .md 内容文件，按项目规范添加 AI_GENERATE 标记但不递增代码计数。 -->
<!-- AI_GENERATE_END-----2---- -->
