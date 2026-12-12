---
id: history-version-history
title: 历史版本与设计演进
sidebar_position: 10
owner: history
type: history
status: HISTORICAL
last_verified: 2026-12-12
slug: /history/version-history/
source_paths:
  - master@README.md
  - master@stock-core/pyproject.toml
  - master@stock-core/src/stock_trading/research/config.py
  - master@stock-core/src/stock_trading/trading/post_trade.py
  - master@.github/workflows/ci-cd.yml
  - master@documents/02-business/model-combination-backtest-report.md
---

# 历史版本与设计演进

本页保留旧文档的重要时间线，并补充四模块单仓迁移与文档恢复。**历史标签、收益、类名和部署方法只解释当时背景，不是当前操作指南。** 2026-12-12 核对的是现行源码与恢复来源，没有重新构建旧版本、训练模型或复跑历史回测。

## 版本编号与基线

历史普通标签 `v5.1.1` 至 `v5.3.1` 属于旧 Java / Agent / Frontend 阶段；后来的 `stock-trading/v5.4.1` 与 `stock-web/v5.4.1` 是旧双分支基线。均作为历史证据保留，不移动、复用或覆盖。

现行开发和部署以 `master` 提交 SHA 追溯，不能把旧双分支 V5.4.1 宣称为本轮生产版本。Python 包版本为独立包版本，具体数值以 `stock-core/pyproject.toml` 为准，不等于所有模块的统一产品版本。

## 历史版本时间线

以下早期阶段摘要来自恢复基线 `703378ae` 的原历史文档，说明技术方向，未在本次重新验收旧制品：

| 阶段 | 时期 | 当时方向 |
|---|---|---|
| V1 原型 | 2023-03 | 基金交易管理概念，建立数据、决策与交易记录的工程方向 |
| V2 单体自动交易 | 2023-04 至 2024-04 | Java 单体、券商接入、Quartz、LSTM 与多数据库 |
| V3 前后端平台化 | 2024-05 至 2026-03 | 模型训练与评分任务化，升级 Java 17、Spring Boot 3、React / Vite |
| V4 智能交易平台 | 2026-10 | 新闻、情绪、Agent、模型与交易任务集中到平台 |
| 旧 V5 三模块 | 2026-10-23 至 27 | `stock-backend`、`stock-agent`、`stock-frontend` 与独立镜像 |
| 纯 Python 重建 | 2026-10-30 起 | BaoStock、Parquet、Qlib / Alpha158、LightGBM、SQLite 与独立 CLI |
| Web 只读化与双分支 | 2026-11 | Java 读取 Python 事实，React PC / 手机分层、内置文档工作台 |
| 四模块单仓 | 2026-12-11 起 | `master` 上 Core / Server / Web / Desktop，受限 Python 执行器与本地研究 |

### 单体与平台阶段留下的经验

V2 将数据、模型、调度、券商执行集中于 Java，迭代直接但业务耦合高。V3 引入独立前端、模型制品和任务状态，强化工程化。V4 和旧 V5 进一步扩展智能解释、多模型和分模块交付，却也增加了数据库、原生模型依赖、Agent、调度与多镜像协调成本。

现行项目保留单一职责、任务可追溯、成交事实和模块独立构建的价值，不恢复旧 Java 交易引擎、MySQL/MongoDB 主链、Redis Pub/Sub、Quartz 或独立 RAG 服务。

### Python 重建与旧双分支阶段

Python 重建把行情、研究、交易、事实同步、结算和绩效重新收束为单一业务实现；Web 保留只读查询与可视化。期间先有 Rank5 / Rank15、可变持仓退出和旧 `stock-*` 多命令，再逐步转向完整排名与受限运行入口。

这些旧术语用于解释演进，不能从本页复制成现行配置。当前默认 L1/L2 使用固定 T+1 合同；买入从完整排名依次筛选，不是只看 Top5。

## 研究记录与现行合同

### 2026-11-13 历史组合实验

原 [模型矩阵组合回测报告](../02-business/model-combination-backtest-report.md) 保留 36 个唯一实验的汇总结论，包括曾记录的 `188.85%` 毛收益与 `-36.99%` 毛回撤。它使用旧可变退出合同，不能证明当前固定下一交易日退出同样有效；未带入原始数据和制品重新运行，就不能将数字写成当前验收结果。

### 迁移前的研究优化记录

迁移提交还移除了根 `RESEARCH_OPTIMIZATION.md`；恢复取材来源为 `1bff7f9b:RESEARCH_OPTIMIZATION.md`。本轮不恢复另一份易漂移的根报告，而将当前仍有效的原则纳入模型、收益和交易文档：

- 比较研究时固定数据、时间切分、标签、执行窗口与本金口径。
- 毛收益不扣单次固定买卖费、不叠加假设滑点。
- 信号时间、买入时间、卖出时间和来源批次合同要一致。
- 未闭环持仓、浮盈和资金进出不能作为已实现策略盈利。
- 源码中存在的研究路径不等于已实测有效，不以历史优化建议代替新实验。

## 四模块迁移与本次恢复

| 提交 / 来源 | 事实与影响 |
|---|---|
| `056e301b`、`1bff7f9b` | 固定 T+1 合同、来源持仓退出与零费用研究口径的近期收束 |
| `5b91c32a` | 2026-12-11 收敛单仓四模块；文档页面迁入，但 `documents/` 未迁入，注册表仅载 README |
| `6de40a56` | 完善本地研究与三模块 CI/CD，发布来源收束至 `master` |
| `81f6f330` | 股票目录空状态及桌面 CI 资源修复 |
| `703378ae` / `5ea543e6` | 旧 `stock-web` 分支完整 24 篇文档的可恢复来源，两个节点的文档树相同 |
| 2026-12-12 恢复 | 恢复全部主题，更新源码链接、交易与研究合同、命令、发布、打包和索引 |

## 现在不能再沿用的说明

| 旧描述 | 当前边界 |
|---|---|
| 两个分支共同维护当前产品 | `master` 四模块单仓，历史分支只用于追溯 |
| Java 永不调用 Python | Java 只调用受限业务内网接口，不写 SQLite、不调用券商 |
| Wheel 标签是唯一服务器部署 | GitHub CI/CD 按模块构建镜像，服务器拉取并验收容器 |
| `stock-trading`、`stock-order`、`stock-review` | `stock` 固定动作及 `after-close` / `order-review` 运行时目录 |
| 09:35 / 13:05、旧 15 分钟执行窗 | L1/L2 上午卖 09:30–11:30、下午买 14:00–15:00 |
| Rank5 / Rank15 作为默认持仓轮换 | 完整排名筛选，L1/L2 固定次一交易日退出 |
| 已自动按总收益率 / 回撤触发线上重训 | 当前没有可信策略本金时仅 `WARMUP` / `REVIEW`，收益率与回撤不填 |
| 净收益都已用真实税费核验 | 当前券商费用缺失仍有配置费用回退，需要区分证据 |

## 后续维护原则

当前功能以源码为准，历史研究标明日期与合同。迁移须同时保留文档目录、前端加载、镜像 COPY 与后端索引。每次发布记录实际提交和容器证据，不修改历史标签，不把源码、构建、页面或真实交易的验证层级互相替代。
