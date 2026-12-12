---
id: documentation-home
title: 项目文档中心
sidebar_position: 1
owner: system
type: overview
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /
source_paths:
  - master@README.md
  - master@stock-core/src/stock_trading
  - master@stock-server/src/main/java/com/stock/console
  - master@stock-web/src/desktop/pages/documentation
  - master@stock-desktop/src-tauri/src/main.rs
---

# 股票交易项目文档中心

本工作台解释当前代码、研究合同、运行边界和设计演进。统一事实来源为 `master` 上的四模块代码，不再把旧 `stock-trading` / `stock-web` 双分支当作现行部署结构。

## 四模块与单一权威

| 模块 | 职责 | 不负责 |
|---|---|---|
| `stock-core` | BaoStock、Parquet、Qlib、研究、完整排名、Python 交易、SQLite 与执行器 | Java 交易或第二套状态库 |
| `stock-server` | 登录认证、只读查询、受限业务命令与模型包上传 | 训练、回测、直接写 SQLite 或自行制定交易规则 |
| `stock-web` | PC/移动查询、操作台、共享研究界面、文档工作台 | 券商协议和交易状态写入 |
| `stock-desktop` | Tauri 本地研究薄壳、Python 进程调用 | 本地 Java、HTTP 服务或生产 SQLite 上传 |

数据链为 BaoStock → 原始 Parquet → 派生数据 → Qlib / Alpha158 → 研究训练 / 完整排名 → 确定性订单 → 券商成交事实 → FIFO 已实现收益与复盘。

## 推荐阅读路径

| 目标 | 文档 |
|---|---|
| 十分钟理解现行项目 | [系统总览](01-system/system-overview.md)、[运行架构](01-system/runtime-architecture.md)、[README 总览](../README.md) |
| 理解行情和事实 | [数据流与事实边界](01-system/data-flow.md)、[市场数据与质量](02-business/market-data.md) |
| 理解研究与排名 | [模型与完整排名](02-business/model-and-ranking.md)、[模型矩阵设计](02-business/model-matrix-design.md) |
| 理解真实交易与收益 | [T+1 交易闭环](02-business/t1-trading-loop.md)、[收益核算与模型评价](02-business/performance-evaluation.md) |
| 阅读历史研究 | [历史组合回测报告](02-business/model-combination-backtest-report.md)，不可当作现行固定 T+1 实测 |
| 找到实现与协议 | [Python 核心](03-code/python-core-implementation.md)、[Java 控制台](03-code/java-readonly-console.md)、[API 与数据契约](03-code/api-and-data-contracts.md) |
| 理解多端与文档 | [前端分层](03-code/frontend-dual-platform.md)、[文档工作台](03-code/document-workbench.md)、[Agent 边界](02-business/agent-conversation.md) |
| 开发与部署 | [本地开发](04-operations/local-development.md)、[快速部署](04-operations/quick-deployment-guide.md)、[发布与挂载](04-operations/deployment-and-data-mounts.md)、[日志与观测](04-operations/logging-and-observability.md) |
| 理解取舍与演进 | [Python 权威 ADR](05-decisions/adr-python-only-t1.md)、[文档工作台 ADR](05-decisions/adr-document-workbench.md)、[多端隔离 ADR](05-decisions/adr-desktop-mobile-isolation.md)、[历史版本](06-history/version-history.md) |

## 当前最重要的业务边界

- 本地研究、服务器推理与交易；服务器固定命令目录不开放训练和回测。
- L1/L2 默认固定 T+1：D 收盘生成信号，D+1 下午买入，D+2 上午卖出；L3 属另一研究合同。
- 买入使用完整排名逐个筛选，不把旧 Rank5 / Rank15 或七日退出作为当前默认。
- 研究毛收益不扣固定费用、不叠加假设滑点；真实收益按券商成交匹配数量，未闭环仓位、浮盈和资金进出不计入。
- 当前费用缺失仍存在配置费用回退；线上复盘没有可信策略本金时仅输出 `WARMUP` / `REVIEW`，不能宣称已实现全自动收益率重训判断。
- 页面、文档 API、任务提交成功和真实交易成功是不同层级。

## 恢复来源与证据等级

2026-12-12 从 `703378ae` 恢复完整 24 篇主题；迁移提交 `5b91c32a` 未带入目录且注册表仅导入 README，是工作台变为一篇的原因。恢复后工作台包含本目录 24 篇及 README，共 25 篇。

- `SOURCE_VERIFIED`：按当前源码、配置、调用关系核对，不等于测试或实际运行成功。
- `ACCEPTED`：仍采用的决策；其中历史约束若已调整，会在正文解释。
- `HISTORICAL`：保留来源与当时合同，不作为当前模型效果或真实交易证明。
- 构建检查、浏览器运行、服务器镜像验收和真实交易分别报告。本轮恢复不训练、不回测、不提交券商订单。
