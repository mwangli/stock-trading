---
id: business-t1-loop
title: T+1 交易闭环
sidebar_position: 30
owner: business
type: design
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /business/t1-trading-loop/
source_paths:
  - master@.github/config/stock-trading.cron
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@stock-core/src/stock_trading/runtime/operations.py
  - master@stock-core/src/stock_trading/trading/orchestrator.py
  - master@stock-core/src/stock_trading/trading/execution.py
  - master@stock-core/src/stock_trading/trading/strategy.py
  - master@stock-core/src/stock_trading/trading/post_trade.py
---

# T+1 交易闭环

## 默认时间合同

当前 L1、L2 的主合同为固定 T+1：D 收盘形成信号，D+1 下午买入，D+2 上午卖出。`D+1`、`D+2` 是交易日，不是自然日。

```text
D 收盘数据与排名
→ D+1 14:00–15:00 依次筛选买入
→ D+2 09:30–11:30 按来源批次卖出
→ 券商成交事实回写
→ FIFO 匹配数量和已实现收益
```

`FIXED_NEXT_TRADING_DAY` 不以 Rank15 保留持仓，也不将七天最大持仓或排名宽限日作为默认退出条件。L3 午间分钟模型另有下午卖出和排名退出合同，不代表默认 cron 已覆盖 L3 完整日内链路。

## 当前调度入口

操作系统 cron 只负责按时调用固定命令，Python 是唯一交易业务核心。当前模板使用 `Asia/Shanghai`：

| 时间 | 命令 | 职责 |
|---|---|---|
| 工作日 09:30 | `stock trade-sell` | 处理当天来源合同允许的可卖持仓 |
| 工作日 14:00 | `stock trade-buy` | 按当天完整横截面排名依次筛选并尝试买入 |
| 工作日 16:10 | `stock after-close` | 串行采集、派生、准备和排名 |
| 工作日 20:20 | `stock order-review` | 同步券商事实，再评价已实现收益 |
| 周日 03:00 | `stock system-clean` | 清理过期运行数据 |

工作日 cron 不代替交易日历判断；休市日不应产生真实交易。交易入口只处理上海时区当天，不接受历史日期重演实盘委托。

服务器设置 `STOCK_CORE_MODE=server` 后，`stock` 将命令提交到 Python 执行器。必须区分“提交任务成功”和“任务执行成功”，并查看任务终态与错误；不因 cron 退出码或页面显示已提交而宣称交易已完成。

## 买入筛选与数量

模型提供完整排名，确定性执行层按排名顺序检查候选：

- 检查允许前缀和已确认的权限事实，不猜测券商市场或账户字段。
- 检查可交易性、价格范围、实时五档与可用资金；候选不可执行时继续后续候选或结束本次执行。
- 不设置置信度、预期收益阈值或主动空仓规则，也不限制只扫描 Top5。
- 每次提交前重新读取五档，买入按实时可用资金和委托价格计算整手数量；不以“有其他持仓”为全局禁止买入的条件。
- 当天已卖股票、恢复中的目标及当前活动委托按现有确定性规则处理，避免把重启解释为新的重复提交机会。

券商对交易时间、资金、权限、委托价格与合法性作最终判断。页面或本地模型评分不能证明订单将被券商接受。

## 卖出遵守来源批次

卖出先读取实时可卖持仓，再核对未闭环买入批次。与模型版本绑定的批次按来源 `timeContract` 确定卖出窗口和退出规则；当前激活模型切换不能改写旧仓的时间合同。

当天买入批次不能绕过 T+1。部分成交或部分卖出后，只对最新可卖且仍需处理的数量生成后续目标，不能复用上一轮数量。无归属的可卖持仓在源码中有单独处理分支，不应伪造其模型版本和买入成本。

## 报价、撤单与重挂

执行窗口内按经过时间调整主动性：前段偏向被动档位，中段靠近本方一档，末段采用对手档提高成交概率。当前参数为被动阶段前 50%、常规阶段至 85%，最多 12 次报价尝试；默认 L1/L2 不是旧版“统一 15 分钟窗口”。

每次尝试都重新读取五档。买入重新读取资金，卖出重新读取可卖持仓及当日已卖数量。提交后按券商事实轮询；仍需重挂时先撤单，只有确认可继续的终态后才以新的事实重新计算。

当前配置中的订单观察最长 60 秒、轮询间隔 5 秒、撤单确认 30 秒，是状态观察参数，不代表超时即可认定未成交。

## 状态与幂等

| 状态 | 含义 |
|---|---|
| `SUBMITTED` | 券商已返回委托号，尚不能等同于成交 |
| `REJECTED` | 券商明确拒绝 |
| `UNKNOWN` | 提交、查询或撤单结果不确定，不能当作拒单或零成交 |
| `PARTIAL` | 已确认部分成交，需要按最新事实处理余量 |
| `FILLED` / `CANCELLED` | 已确认的成交或撤单终态 |

每次业务运行使用稳定 `businessDate`，每次报价尝试使用独立 `clientOrderId`。SQLite 保存恢复、幂等和审计所需流水，不替代券商实时账户、持仓和订单事实。

进程恢复时先同步和处理已有活动委托，不能对同一尝试重复提交。撤单已受理但终态未确认时，不凭等待超时直接新挂一笔可能重复成交的订单。

## 权限探测不是只读健康检查

`stock broker-check` 当前会通过高价合法数量请求探测券商权限，属于会接触真实委托协议的业务操作，不是纯粹读取权限字段的无副作用命令。不能将它放入文档页面验收、发布健康检查或未获授权的自动巡检。

普通部署验收应使用容器健康状态和只读接口；本页描述权限能力不构成执行权限探测或真实交易的授权。

## 成交、结算与复盘

`stock broker-sync` 同步账户与成交事实；FIFO 按数量形成已实现交易，未卖买入继续待闭环。`stock order-review` 串行同步和评价，不在服务器训练模型。

预测、委托尝试、券商订单、已实现交易是四层不同事实。只有成交闭环才能确认对应数量的收益；未成交订单、未卖持仓市值和账户资金变化不能替代收益。当前费用缺失回退与线上 `REVIEW/WARMUP` 边界见[收益与模型评估](./performance-evaluation.md)。

## 源码与验证状态

调度时刻见 `.github/config/stock-trading.cron`；固定任务目录和编排见 `runtime/catalog.py`、`runtime/operations.py`；目标选择、来源批次退出和实时下单分别见 `trading/orchestrator.py`、`trading/execution.py`；同步结算见 `trading/post_trade.py`。

本页于 2026-12-12 完成源码核对，没有调用券商、权限探测、买卖或撤单。本次文档发布不能作为真实交易闭环已通过的证据。
