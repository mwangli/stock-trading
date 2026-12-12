---
id: code-python-core
title: Python 核心实现
sidebar_position: 5
owner: code
type: implementation
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /code/python-core/
source_paths:
  - master@stock-core/pyproject.toml
  - master@stock-core/src/stock_trading/commands.py
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@stock-core/src/stock_trading/runtime/operations.py
  - master@stock-core/src/stock_trading/runtime/jobs.py
  - master@stock-core/src/stock_trading/state/database.py
  - master@stock-core/src/stock_trading/trading/post_trade.py
---

# Python 核心实现

## 目录职责

```text
stock-core/src/stock_trading/
├── market/       # BaoStock、Parquet、派生、质量与交易日历
├── research/     # Qlib、特征标签、模型、完整排名、回测与研究登记
├── broker/       # 已验证券商协议、DTO、解析与客户端
├── trading/      # 确定性编排、报价执行、事实同步和结算复盘
├── state/        # SQLite Schema、事务、迁移、模型交付与数据同步
├── runtime/      # 固定目录、任务、内网接口、桌面研究与模型包
├── utils/        # 日志、通知和通用辅助
├── config.py     # 运行根、环境配置和固定参数
└── commands.py   # stock 命令与参数入口
```

旧 `src/stock_trading/cli.py`、`shortcuts.py` 和独立 `stock-*` 安装入口已不是本仓库当前结构。Python 依赖以 `stock-core/pyproject.toml` 为准，支持 Python 3.11–3.12；容器按 `stock-core/uv.lock` 安装。

## 三种程序入口

| 入口 | 实现 | 责任 |
|---|---|---|
| `stock` | `commands:main` | 命令行参数与业务入口；server 模式提交固定任务 |
| `stock-core-task` | `runtime.cli:main` | JSON 任务接口，以及 local 研究快照、扫描和预览 |
| `stock-core-serve` | `runtime.server:main` | 内网 HTTP 适配；只提供 server 目录命令 |

公开 CLI、结构化任务与 HTTP 适配最终复用核心领域实现，但参数界面不一定相同。例如桌面的 `model-research` 接收 `name/model/date/split/capital/collect/force`；本地 `stock model-research` 使用配置、查询、比较等命令行选项，不能把桌面参数直接写成同名 CLI flags。

## 固定命令目录

`runtime/catalog.py` 按环境定义命令与允许参数，`validate()` 拒绝目录外动作、额外字段及无效参数。Java 不维护另一套业务命令定义，客户端先读取实际目录。

| 环境 | 主要动作 |
|---|---|
| local 与 server 共用 | `data-collect`、`data-generate`、`model-prepare`、`model-rank` |
| local 研究 | `model-train`、`model-backtests`、`model-stability`、`model-research-list`、`model-research`、`model-export` |
| server 运行 | `trade-buy`、`trade-sell`、`broker-check`、`broker-sync`、`model-evaluate`、`after-close`、`order-review`、`system-clean`、`model-import` |

结构化 local `model-research` 依次执行可选采集、派生、准备、训练和回测。`date` 必须显式提供开始与结束日期；`split` 默认 `70:15:15`，三段为正整数且合计 100；默认研究本金 10000。训练按交易日时间顺序切分，并按标签跨度剔除分段边界样本，避免未来标签跨段污染。

`runtime.operations` 的研究回测固定传入零费率、零假设滑点。服务器收盘流程不训练：`after-close` 依次更新数据、准备推理上下文并排名；`order-review` 同步券商事实后再评价。

## 任务与幂等层

`JobStore` 将任务写入 `data/state/trading.db` 的 `command_run`。`requestId` 是 UUID 幂等键；同一 ID 只能对应同一动作、参数与环境，重试返回已登记任务。`runId` 用于详情和日志查询。

worker 以受限 Python 模块启动并持有执行锁，任务状态为 `PENDING`、`RUNNING`、`SUCCEEDED`、`PARTIAL`、`FAILED` 或 `INTERRUPTED`。恢复识别中断交易任务后不自动重放，应先查询券商事实。任务日志输出经过脱敏；任务成功也必须与订单 `SUBMITTED/REJECTED/UNKNOWN` 等业务状态分开理解。

服务器 `stock` 的提交退出成功不是执行成功。遇到通信不确定，按原 `requestId` 查询或重试，不生成新的业务尝试来掩盖未知状态。

## 模型、排名与交易分层

- `research/config.py` 定义数据级别、算法、标签与策略合同；默认激活模型是 `L1_daily_LightGBM`，并非源码只支持这一个模型。
- L1/L2 为收盘信号、次日下午买入、再下一交易日上午卖出的固定合同；L3 保留另一研究合同，不能全局套用旧可变持仓策略。
- 研究输出完整横截面排名，交易层再按实时事实依次筛选，不以预测收益阈值主动空仓。
- `trading/orchestrator.py` 负责当天交易与来源持仓合同，`execution.py` 负责实时报价、数量、轮询、撤单确认和重挂。
- 每个报价尝试独立 `clientOrderId`；真实订单终态由券商决定，通信不确定保持 `UNKNOWN`。

## SQLite 状态库

`state/database.py` 当前 Schema 版本为 **14**。迁移只应由 Python 负责，Java 查询端不能通过删表或修改数据“兼容”新版本。

| 表或表组 | 作用 |
|---|---|
| `task_run` | 核心业务任务记录 |
| `command_run` / `runtime_model` | 结构化任务与激活模型，来自 runtime 层初始化 |
| `model_version` / `prediction_rank` | 模型版本与完整预测排名 |
| `model_research` / `model_research_result` / `backtest_run` | 研究配置、结果和回测登记 |
| `order_attempt` | 委托尝试、恢复与幂等状态 |
| `broker_order` / `broker_order_fee` | 券商订单、成交数量与费用 |
| `realized_trade` | FIFO 已匹配数量对应的闭环收益 |
| `model_evaluation` / `training_request` | 复盘状态与重训请求 |
| `broker_permission` / `broker_stock_permission` | 已确认的券商权限事实 |
| `account_snapshot` / `notify_msg` | 账户快照与通知记录 |

收益只按已卖出且匹配的数量确认，未闭环持仓和入出金不进入策略盈利。当前券商费用缺失时仍有固定费用回退，净收益字段不等于完整真实税费已验证；研究比较则使用毛收益，不以固定费用后的净利润选模型。

当前模型复盘有数据时为 `REVIEW`，无数据为 `WARMUP`，没有可信策略本金与资金流时不计算累计收益率和回撤。旧 `KEEP/RETRAIN` 自动阈值不能当作当前实现。

## 模型包与运行边界

`runtime/packages.py` 只接收不超过 512 MiB 的模型包，核对路径、文件清单、哈希、源码、依赖以及模型/交易/研究合同。模型包不包含本地 SQLite 或券商密钥；线上行情只补缺，已有关联不覆盖，模型导入后要求新排名。

`STOCK_TRADING_HOME` 指定运行根；本地研究与线上运行分别使用自己的数据。扩展功能优先修改现有领域和固定命令，不增加第二套数据库、调度器、任意 Shell 或 Java 交易执行逻辑。

本页仅于 2026-12-12 核对源码，未运行测试、训练、回测或真实交易。
