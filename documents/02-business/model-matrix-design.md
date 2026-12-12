---
id: business-model-matrix-design
title: 模型矩阵与策略标签设计
sidebar_position: 25
owner: business
type: design
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /business/model-matrix-design/
source_paths:
  - master@stock-core/src/stock_trading/research/config.py
  - master@stock-core/src/stock_trading/research/model.py
  - master@stock-core/src/stock_trading/research/backtest.py
  - master@stock-core/src/stock_trading/trading/orchestrator.py
  - master@stock-web/src/desktop/pages/modelInfo
---

<!-- AI_GENERATE_START ------ -->

# 模型矩阵与策略标签设计

## 当前定义与历史方案

本文按 2026-12-12 的 `master` 源码更新，不再将 2026-11 的“首阶段 2×2、L3 仅规划、L1 全天日均价、Rank5/Rank15 保留持仓”当成现行规则。

模型是“数据能力、算法目标和交易时间合同”的组合。排名能力可以研究比较，但生产交易只使用已选定模型及其合同；不引入独立模型服务、路由框架或人工交易准入门禁。

## 数据能力矩阵

| 等级 | 特征能力 | 信号时点 | 当前模型示例 |
|---|---|---|---|
| L1 | 日线、基础指标、复权及 Alpha158 类特征 | D 收盘后 | `L1_daily_LightGBM`、`L1_daily_XGBoost`、`L1_daily_LightGBMRank`、`L1_daily_Ensemble` |
| L2 | L1 能力加完整 5 分钟路径特征 | D 收盘后 | `L2_minute5_LightGBM`、`L2_minute5_XGBoost`、`L2_minute5_LightGBMRank`、`L2_minute5_Ensemble` |
| L2 两阶段 | 分钟特征、盈利成交概率与条件收益目标 | D 收盘后 | `L2_minute5_TradabilityLightGBM`、`L2_minute5_TradabilityDownsideLightGBM` |
| L3 | 滞后日线与当日上午 1 分钟特征 | D 午间 | `L3_minute1_morning_LightGBM`、`L3_minute1_morning_XGBoost` |

表中模型均可在 `MODEL_SPECS` 中找到定义，但定义存在不等于本机已经具备训练数据、制品或上线结果。默认激活模型仍是 `L1_daily_LightGBM`。

L1 不使用分钟路径作为训练特征，但其当前买卖窗口标签依赖分钟价格；因此“L1 完全不需要任何分钟数据”的旧推论不成立。实时五档属于执行事实，各模型在下单时均可读取，它不是允许提前窥视未来行情的训练特征。

## L1 与 L2：统一固定 T+1 合同

L1、L2 当前均绑定：

```text
strategyId: T1_AM_SELL_PM_BUY
signalTiming: after-close
executionDateOffset: 1
buyWindow: 14:00–15:00
sellWindow: 09:30–11:30
priceBenchmark: window-vwap
holdingPolicy: FIXED_NEXT_TRADING_DAY
label(D): sell_vwap(D+2,09:30–11:30) / buy_vwap(D+1,14:00–15:00) - 1
```

这是 D 收盘信号、D+1 下午买入、D+2 上午卖出的合同，而不是 D+1 上午先卖掉“刚买的股票”。默认持仓下一交易日退出，不因排名仍高而主动延长为五天或七天。

回测配置中仍存在保留排名、宽限日和最大持仓日字段；它们不能覆盖 `FIXED_NEXT_TRADING_DAY` 的业务含义。旧报告中的可变退出合同结果不得用于证明这一固定合同已盈利。

## L3：午间分钟研究合同

```text
strategyId: T1_PM_SELL_PM_BUY
signalTiming: after-noon-rank
executionDateOffset: 0
buyWindow: 14:00–15:00
sellWindow: 13:00–14:00
holdingPolicy: RANK_EXIT_OR_MAX_HOLD
label(D): sell_vwap(D+1,13:00–14:00) / buy_vwap(D,14:00–15:00) - 1
```

L3 使用当天上午已知的信息，不能把当天全日或未来上午数据混入午间特征。源码已包含相应模型定义和研究路径，因此不再统一标为“仅设计、未实现”；但当前生产 cron 的上午卖出、收盘排名时刻并不等于完整的 L3 午间生产编排，不能仅凭模型存在宣称其已被调度覆盖。

## 模型编号、制品与合同

模型 ID 是稳定研究身份，如 `L1_daily_LightGBM`。数据范围、训练参数、特征与标签合同、训练运行和制品版本是一次研究的属性，不应仅依赖模型名判断两个制品是否可直接替换。

`strategy_contract` 包含以下关键字段：

- 数据等级、特征频率和信号时点。
- 交易日偏移、买卖窗口和价格基准。
- `holdingPolicy`、标签公式和完整排名来源。
- 顺序可执行候选选择及适用的持仓规则。

`strategy_contract_hash` 将规范化合同编码为哈希。模型包校验与运行边界应使用实际合同，不能仅改页面标签就声称研究与执行一致。

卖出依据来源买入批次绑定的模型版本与时间合同，而不盲从当前新激活模型。新模型选择不能回写已有订单、持仓或已实现交易的来源关系。

## 从排名到委托

模型产生完整横截面分数，交易层按照完整顺序筛选候选。不设固定 Top5 上限、置信度阈值或为了等待“高胜率信号”的主动空仓规则。

筛选与委托分属两个时刻：候选阶段检查前缀、已确认权限、可交易性、价格与资金；真实提交前再读取五档，买入按实时可用资金计算数量，卖出按实时可卖数量计算。部分成交、撤单确认后重挂或进程恢复都必须以更新后的券商事实计算，不复用历史委托数量和报价。

每次报价尝试有独立 `clientOrderId`。券商受理、明确拒绝、结果不确定分别记录 `SUBMITTED`、`REJECTED`、`UNKNOWN`；模型分数不能将通信不确定的订单解释成未成交后立即重下。

## 研究比较口径

同一范围、同一时间合同、同一资金和相同价格数据下比较算法，才可尽量隔离算法差异。跨 L1/L2 比较需要说明特征不同；跨 L3 比较还必须说明信号时点、标签、退出规则和窗口不同。

研究默认使用毛利润、毛收益率与毛回撤，不扣每笔固定买卖费用，也不叠加假设滑点。成交数量、交易闭环数量、不可交易原因和数据覆盖率需同时阅读，不能只按累计收益挑选模型。

桌面结构化完整研究默认时间占比为 `70:15:15`、本金为 `10000`，按交易日顺序切分并剔除标签跨界样本。训练和研究在本地进行，服务器只导入选定模型包、维护增量数据、推理和交易；不能将本地研究入口当成远程任意执行器。

## 历史组合回测的保留方式

[模型矩阵组合回测报告](./model-combination-backtest-report.md)保留了 2026-11-13 的 36 组历史实验数据，包括最高历史毛收益 `188.85%`、对应最大毛回撤 `-36.99%`。这些是恢复的旧记录，本次未重新运行，也未核验旧本地制品仍完整存在。

旧实验采用日均价标签和可变排名退出、宽限日、最大持仓等合同，不等于当前 L1/L2 固定 T+1 窗口策略。不能把旧报告的最高组合直接作为当前默认参数、实盘启用条件或未来收益承诺。

## 源码与验证状态

模型规格与合同见 `research/config.py`，训练目标与标签隔离见 `research/model.py`，回测执行见 `research/backtest.py`，真实来源批次退出见 `trading/orchestrator.py`，Web 模型展示见 `stock-web/src/desktop/pages/modelInfo`。

本页仅完成源码核对与历史文档恢复；没有执行训练、回测、模型导入或真实交易。页面能够展示模型不等于该模型通过运行和真实成交验证。

<!-- AI_GENERATE_END ------ -->
