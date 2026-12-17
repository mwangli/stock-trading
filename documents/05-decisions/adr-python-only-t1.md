---
id: adr-python-only-t1
title: ADR：Python 交易主线为唯一业务权威
sidebar_position: 10
owner: decisions
type: decision
status: ACCEPTED
last_verified: 2026-12-12
slug: /decisions/python-only-t1/
source_paths:
  - master@stock-core/src/stock_trading
  - master@stock-core/pyproject.toml
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@stock-server/src/main/java/com/stock/console
  - master@docker-compose.yml
---

# ADR：Python 交易主线为唯一业务权威

> 历史说明：本文的 Python 权威决策仍适用；其中 Tauri 桌面研究应用与四模块边界已过时，现为三模块，本地研究通过 Python CLI 进行。

## 背景

旧系统同时维护 Java 交易后台、MySQL/MongoDB、Quartz、模型和 Agent 平台，多条路径解释同一交易事实，部署与验证成本过高。2026-12-11 收敛为 `master` 单仓四模块后，仍须防止“增加控制台操作”变成恢复第二套交易引擎。

## 当前决策

`stock-core` 是唯一 Python 业务核心：

- `market` 管理 BaoStock 与不可变原始事实、Parquet 和派生数据。
- `research` 管理 Qlib、Alpha158、模型、回测和完整排名。
- `trading` 管理确定性订单、实时券商事实、幂等恢复、FIFO 结算与评价。
- `state` 通过 SQLite 持久化任务、模型、预测、订单尝试、成交与绩效。
- `runtime` 管理固定命令目录、执行器、模型交付与环境边界。

模型负责排序，券商决定委托是否接受及其终态；SQLite 不是实时账户、资金、持仓和五档的替代来源。L1/L2 使用固定下一交易日退出，不沿用旧 Rank5/Rank15 可变持仓规则；旧批次卖出仍尊重其来源合同。

## 三模块调用边界

Java 读取只读 SQLite / Parquet / 日志，负责认证、CSRF 和受限业务命令转发。**旧版“Java 绝不能调用 Python”已调整为“只能调用固定命令内网接口”**，不得执行任意 Shell、直接调用券商或写交易库。

Web PC 与移动端呈现操作和结果；独立 Tauri 桌面应用已移除，本地研究通过 Python CLI 调用核心。服务器不提供训练、回测目录，本地研究制品可通过模型包交付；模型包本身不包含 SQLite，数据和状态同步另由同步命令处理。

## 保留原则

- 单一事实源，少组件，不增加消息队列、数据库服务或独立模型服务。
- 数据、模型、信号、订单尝试和成交事实可追溯，不把网络未知伪装成成功或拒单。
- 每次报价尝试独立 `clientOrderId`；恢复与重挂按实时券商事实重新计算。
- 研究用无固定费用、无假设滑点的毛收益；真实收益只确认成交匹配部分，费用缺口如实标记。
- Cron 只按时提交幂等命令，任务执行和成交终态分别验证。

## 被替代方案与后果

不恢复 Java 交易引擎、Quartz、MySQL/MongoDB 主链、Redis Pub/Sub、独立 RAG 服务或可写交易 Agent。单仓降低跨分支契约漂移，但模块独立构建与只读挂载仍是实际边界，不能因目录放在一起就允许跨层写入。

本决策按源码和配置核对，`ACCEPTED` 不代表训练、回测或真实交易已通过。参见 [运行架构](../01-system/runtime-architecture.md) 与 [API 与数据契约](../03-code/api-and-data-contracts.md)。
