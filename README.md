<!-- AI_GENERATE_START------------------------------------------------------------------------------------------------------------------- -->

# stock-trading

**A 股 T+1 研究与交易验证项目：一个 Python 业务核心，四个独立构建模块。**

[文档工作台](documents/index.md) · [项目源码](https://github.com/mwangli/stock-trading/tree/master) · [版本发布](https://github.com/mwangli/stock-trading/releases)

## 项目组成

| 模块 | 职责 |
|---|---|
| `stock-core` | Python 3.11–3.12：行情、研究、完整排名、交易执行、券商事实、SQLite 与受限任务执行器 |
| `stock-server` | Java 17：认证、只读查询、受限 Python 命令调用与模型包上传，不重写交易规则 |
| `stock-web` | React：服务器操作台、PC/移动端查询、共享研究界面与文档工作台 |
| `stock-desktop` | Windows Tauri 薄壳：复用研究界面，通过受限进程调用本地 Python，不运行 Java 或本地 HTTP 服务 |

统一维护与发布分支为 `master`。Python 可以独立使用；标准服务器部署使用 Web、Java、Python 三个容器，不再维护旧双分支、双数据库或 Java 交易引擎。

## 数据与交易主线

```text
BaoStock → raw Parquet → derived → Qlib / Alpha158 → 模型训练与回测
→ 完整横截面排名 → 确定性买卖 → 券商订单/成交事实 → SQLite 已实现收益 → 复盘
```

- 本地负责研究、训练、回测和导出选定模型；服务器负责增量数据、推理、交易、事实同步和复盘，不开放远程训练、回测。
- 默认研究切分为交易日顺序的 `70:15:15`，并按标签跨度隔离段尾样本，不是随机切分。
- L1/L2 默认合同：D 日收盘信号，D+1 交易日 14:00–15:00 买入，D+2 交易日 09:30–11:30 卖出。L3 是另一研究合同，不能套用上午卖出的默认调度。
- 模型只输出完整排名；交易逐个检查前缀、券商权限、实时五档、价格和资金。不设置信度阈值、固定 Top5 上限或主动空仓规则。
- 每次报价尝试有独立 `clientOrderId`；`SUBMITTED`、`REJECTED`、`UNKNOWN` 不可混用，通信不确定不代表拒单或成交。

详细规则见 [模型与排名](documents/02-business/model-and-ranking.md)、[T+1 交易闭环](documents/02-business/t1-trading-loop.md)。

## 收益与证据边界

研究评价使用**不扣固定买卖费用、不叠加假设滑点的毛收益与毛回撤**。真实交易收益只按券商成交数量 FIFO 匹配买入成本与卖出事实，未卖出部分、浮盈、入金和出金不算已实现策略收益。

当前源码在券商费用缺失时仍有 `trading_order_fee` 回退，因此不能把所有净收益称为“真实税费已完整核验”。当前线上模型复盘返回 `WARMUP` 或 `REVIEW`，未登记可信策略本金与资金流时不生成策略收益率、回撤或据此自动触发重训；历史回测的百分比不能代替现行合同的结果。

见 [收益核算与模型评价](documents/02-business/performance-evaluation.md)、[历史组合回测报告](documents/02-business/model-combination-backtest-report.md)。

## 本地快速开始

在仓库根目录准备 Python 环境，依赖事实源为 `stock-core/pyproject.toml`：

```powershell
uv python install 3.12
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ./stock-core
```

Windows 无需激活虚拟环境即可查询帮助：

```powershell
.venv/Scripts/stock.exe --help
```

Linux 的 Python 和命令路径对应 `.venv/bin/python`、`.venv/bin/stock`。`STOCK_TRADING_HOME` 可显式指定运行根；默认 Windows 使用源码根目录，Linux 使用 `$HOME/stock-trading`。凭据只放运行根 `*.env`，不得写日志、文档、SQLite 或版本库。

## 当前命令入口

| 场景 | 入口 |
|---|---|
| 行情与数据 | `stock data-collect`、`stock data-generate`、`stock model-prepare` |
| 本地研究 | `stock model-train`、`stock model-backtests`、`stock model-stability`、`stock model-research` |
| 排名与评价 | `stock model-rank`、`stock model-evaluate` |
| 交易与事实 | `stock trade-buy`、`stock trade-sell`、`stock broker-sync` |
| 权限探测 | `stock broker-check`，涉及真实券商委托探测，不作为页面或部署验收步骤 |
| 运维 | `stock system-clean`、`stock system-pull`、`stock system-push` |
| 结构化受限运行时 | `stock-core-task`、`stock-core-serve`；可用动作以 `runtime/catalog.py` 为准 |

桌面“新建完整研究”的结构化参数不是 `stock model-research` 的 CLI 参数，后者通过 `--config`、`--list`、`--show`、`--compare` 等管理研究记录。不要将两种接口混写。服务器 `STOCK_CORE_MODE=server` 下的 `stock` 负责提交固定目录任务，提交成功不等于任务执行成功。

## 发布与日常调度

沿 `.github/workflows/ci-cd.yml` 构建；推送 `master` 只检查和生成制品，正式部署需要手工触发并设置 `deploy=true`，按 `modules` 选择服务。页面修改不要求重启交易容器，不使用本地构建上传的旁路替代 CI/CD。

操作系统 Cron 使用上海时区：09:30 `trade-sell`，14:00 `trade-buy`，16:10 `after-close`，20:20 `order-review`，周日 03:00 `system-clean`。交易入口可能提交真实委托，不应为验证文档而执行。

- [快速部署手册](documents/04-operations/quick-deployment-guide.md)
- [发布、容器与数据挂载](documents/04-operations/deployment-and-data-mounts.md)
- [本地开发与源码验证](documents/04-operations/local-development.md)

## 文档与验证状态

文档工作台源为 `documents/`：系统、业务、代码、运维、架构决策和设计演进六类；README 保留总览，不替代完整文档。2026-12-12 从历史 `703378ae` 恢复 24 篇主题并按四模块代码更新，历史研究单独标记。

`SOURCE_VERIFIED` 仅表示按源码核对；构建、测试、页面运行、服务器容器和真实交易必须分别举证。本次文档恢复不包含模型训练、回测重跑或真实交易验证，不构成投资建议。

<!-- AI_GENERATE_END------------------------------------------------------------------------------------------------------------------- -->
