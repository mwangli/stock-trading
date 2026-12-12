---
id: business-model-ranking
title: 模型、预测与完整排名
sidebar_position: 20
owner: business
type: design
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /business/model-ranking/
source_paths:
  - master@stock-core/src/stock_trading/research/config.py
  - master@stock-core/src/stock_trading/research/model.py
  - master@stock-core/src/stock_trading/research/ranking.py
  - master@stock-core/src/stock_trading/research/workflows.py
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@stock-core/src/stock_trading/runtime/operations.py
---

# 模型、预测与完整排名

## 模型的职责

模型只输出候选的相对分数与完整横截面排名，不输出券商订单，也不承诺成交或盈利。Python 确定性交易逻辑依据当日排名、实时资金、权限、价格和 T+1 规则生成可执行订单。

初始默认模型为 `L1_daily_LightGBM`，`STOCK_TRADING_ACTIVE_MODEL` 提供初始默认值；存在模型包导入后的 SQLite `runtime_model` 激活记录时，以该记录及其制品目录为准，单改环境变量不会切换已经登记的激活模型。源码还包含 XGBoost、LightGBM 排序目标、排名集成、L2 两阶段研究和 L3 分钟级模型；“只维护一个 LightGBM 模型”的旧描述已不准确。模型的完整定义以 `research/config.py` 的 `MODEL_SPECS` 为准。

训练、回测或模型定义存在，只说明具备相应研究路径，不代表每个模型已有完整数据、有效制品或生产验证。

## 本地研究流程

```text
指定模型与研究范围
→ 可选采集所需行情
→ 生成派生数据
→ 准备 Qlib
→ 按时间切分训练
→ 毛收益回测
→ 记录研究结果
→ 选择模型并导出交付包
```

桌面调用 Python 固定命令目录中的结构化 `model-research`，参数如下：

| 参数 | 含义 |
|---|---|
| `name` | 可见实验名称，必填 |
| `model` | 已配置的完整模型 ID，必填 |
| `date` | 显式 `开始日期:结束日期`，必填 |
| `split` | 训练:验证:测试比例，默认 `70:15:15`，均为正整数且合计 100 |
| `capital` | 研究本金，默认 `10000` |
| `collect` | 是否先采集所需行情，默认 `false` |
| `force` | 是否重新生成，默认 `false` |

这不是 `stock model-research` 的 CLI 参数表。本地 CLI 使用 `--config` 执行研究配置，并提供 `--list`、`--show`、`--compare`、`--import-history`、`--force` 和 `--limit`；不要自行拼出 `stock model-research --date ... --split ...`。

独立入口 `stock model-prepare`、`stock model-train`、`stock model-backtests`、`stock model-rank`、`stock model-stability` 的职责不同。回测入口只评估已训练制品，不隐式补做训练。查看参数时应以当前 `commands.py` 或命令帮助为准。

## 时间切分与防泄漏

训练、验证和测试按既有交易日历顺序切分，不随机打乱日期。默认比例为 `70:15:15`；自定义比例不改变时间先后顺序。

`research/model.py` 按标签跨度剔除各段尾部尚不成熟的样本，防止买卖标签窗口跨入后续区间。样本数不足时应明确失败，不能通过随机拆分或复用未来数据“凑齐”训练。

L1、L2 的当前时间合同为：

```text
特征日 D 收盘后形成信号
买入基准：D+1 14:00–15:00
卖出基准：D+2 09:30–11:30
label(D) = sell_vwap(D+2) / buy_vwap(D+1) - 1
holdingPolicy = FIXED_NEXT_TRADING_DAY
```

`D+1`、`D+2` 均指交易日。L3 午间分钟研究使用另一标签和卖出窗口，不应套用 L1/L2 的日历偏移，也不应据此声称默认 cron 已覆盖全部研究模型。

## 三层排名

| 字段 | 含义 | 不代表什么 |
|---|---|---|
| `modelRank` | 当日模型分数排序 | 不代表可买或成交 |
| `stableRank` | 只使用当日及此前交易日排名计算的排序 | 不引入未来排名 |
| `executableRank` | 执行层筛选后的可执行顺序 | 不是新的模型预测分数 |

当前排名平滑默认权重为 `(1.0, 0.0, 0.0)`，即默认由当日排名决定；不能笼统描述为“默认已混合近三日、近五日”。完整排名按交易日产生，并以确定性排序处理分数相同的股票。

交易层按完整排名逐个检查候选，不把预测制品截断成 Top5。每个允许买入的交易日都尝试筛选，不设置模型置信度、预期收益阈值或主动空仓规则。候选因权限、代码前缀、市场可交易性、价格或资金等原因不可执行时，记录原因并继续检查后续候选或结束执行。

买入数量按当次资金与新五档计算，不再使用“已有其他持仓就不买”的旧规则。固定 T+1 合同的卖出也不由 Rank15 或七天宽限日决定；卖出还必须遵守来源买入批次合同，见[T+1 交易闭环](./t1-trading-loop.md)。

## 制品与上线边界

准备数据、模型二进制、特征合同、训练区间、回测结果和预测排名是不同制品，不能以其中任一项推断其余均完成。合同与数据不满足时应直接报告失败，而不是自动换用另一个模型。

本地研究负责训练、回测和导出模型包。服务器固定目录不开放远程训练、回测；导入选定模型包后由服务器使用自己的增量行情准备推理与新排名，不复制本地 SQLite 覆盖线上订单和持仓关联。

研究评价统一看不扣固定买卖费、不叠加假设滑点的毛利润、毛收益率和毛回撤。真实闭环净收益另行核算，见[收益与模型评估](./performance-evaluation.md)。历史高回测收益不是当前模型或真实交易的收益证明。

## 源码与验证状态

模型规格和标签在 `research/config.py`，训练与时间切分在 `research/model.py`，排名在 `research/ranking.py`，独立工作流在 `research/workflows.py`，桌面结构化命令在 `runtime/catalog.py` 和 `runtime/operations.py`。

本页于 2026-12-12 完成源码核对；本次没有执行训练、回测、推理排名或模型切换，不据此确认任何模型当前有效或已通过真实交易验证。
