---
id: system-overview
title: 系统总览
sidebar_position: 10
owner: system
type: architecture
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /system/overview/
source_paths:
  - master@stock-core/pyproject.toml
  - master@stock-core/src/stock_trading/config.py
  - master@stock-core/src/stock_trading/runtime/operations.py
  - master@stock-server/src/main/java/com/stock/console/command/CommandController.java
  - master@stock-web/src/App.tsx
  - master@stock-desktop/src-tauri/src/main.rs
---

# 系统总览

## 业务目标

项目验证一条可审计的 A 股 T+1 链路：采集行情，形成可复现的研究样本与模型，生成完整横截面排名，使用确定性规则下单，再按券商成交事实匹配买卖并评价已实现收益。

模型只负责评分和排序，不直接生成任意委托。交易日期、权限、资金、数量、实时五档、报价、撤单与恢复由 Python 实现；券商决定订单是否接受，以及成交和撤单的最终状态。排名靠前不等于能够成交，更不等于已经获利。

## 单仓四模块

当前统一维护来源是 `master`，不是分别维护 Python 与 Web 两个产品分支。

| 模块 | 职责 | 边界 |
|---|---|---|
| `stock-core` | Python 业务核心：行情、研究、排名、交易、结算、任务与模型交付 | 唯一业务状态写入方，不内置调度框架 |
| `stock-server` | Java 17 认证、只读查询、固定业务命令和模型包调用 | 不重写交易规则，不写 Python SQLite，不调用任意 Shell |
| `stock-web` | React Web 控制台、PC/移动端页面、共享研究界面与文档工作台 | 不直接访问券商或宿主机文件 |
| `stock-desktop` | Windows Tauri 薄壳，复用研究界面，通过受限进程调用同一 Python 核心 | 不启动 Java 或本地 HTTP 服务，不承担线上交易 |

不恢复历史 Java 交易引擎、Quartz、MySQL、MongoDB，也不增加第二套状态库或模型服务。线上 Web 可以提交受限任务，因此不能再把它描述为“绝无写操作的旧只读页面”；但交易事实仍只由 Python 写入。

## 主业务链路

```text
BaoStock → raw Parquet → derived 数据 → Qlib / 特征与标签
         → 本地训练、毛收益回测与导出模型包
         → 服务器导入模型、增量数据与完整排名
         → 确定性卖出 / 买入 → 券商委托与成交事实
         → FIFO 匹配已成交数量 → 已实现收益 → 复盘与重训请求
```

- `data-collect`、`data-generate`、`model-prepare` 分别负责原始采集、派生和模型样本准备，不能跳过中间层后假定研究数据完整。
- 本地负责训练、回测、比较研究和导出选定模型；服务器固定命令目录不开放训练或回测。
- 线上 `stock` 命令提交给 Python 执行器。收到任务并不表示任务完成，更不表示券商已经成交。
- Cron 只负责按时调用入口；任务执行、串行化和状态恢复在 Python 中完成。

## 当前 T+1 合同

默认激活模型为 `L1_daily_LightGBM`。L1/L2 主合同是 D 日收盘后生成信号，D+1 交易日 14:00–15:00 买入，再下一交易日 09:30–11:30 卖出，持仓策略为 `FIXED_NEXT_TRADING_DAY`。

源码还保留分钟级模型、其他算法与 L3 研究合同，不能把全项目描述为只支持一个模型。L3 具有不同的信号、卖出窗口和退出政策，不等于默认线上合同；持仓的退出还须沿来源买入批次合同，不能因激活模型切换而改写旧仓规则。详见 [T+1 交易闭环](../02-business/t1-trading-loop.md)。

## 运行根与数据目录

`STOCK_TRADING_HOME` 显式指定运行根；省略时 Windows 使用源码根，Linux 使用 `$HOME/stock-trading`。容器将运行根设为 `/runtime`，宿主机 `data/` 挂载到 `/runtime/data`。

| 位置 | 内容 |
|---|---|
| `data/market/raw/` | 采集得到的原始行情事实 |
| `data/market/derived/` | 可复用派生数据 |
| `data/models/prepared/` | 模型使用的 Qlib 数据与合同 |
| `data/models/trained/` | 本地训练制品、指标与研究证据 |
| `data/models/backtests/` | 历史毛收益回测制品 |
| `data/packages/`、`data/releases/` | 已上传模型包和导入后的版本化内容 |
| `data/state/trading.db` | 模型、任务、排名、订单、成交匹配和评估等业务状态 |
| `data/logs/` | 业务日志与任务脱敏日志 |

模型包激活后，模型及准备数据目录可指向 `data/releases/<packageId>/`，不应继续假定所有线上模型都在 `data/models/trained/`。

根目录 `*.env` 按文件名排序加载，后读同名值覆盖先读值。账号、密码、Token、签名等不得写入文档、日志、SQLite 或仓库；研究目录和线上运行目录应分开，不能上传本地 SQLite 覆盖线上事实。

## 观察与验证边界

- 账户权益、持仓市值和入出金不是策略盈利；未卖出的买入仍是待闭环交易。
- 研究比较使用不扣固定费用、不叠加假设滑点的毛收益。真实已实现净收益的目标口径是实际成交和真实费用；当前代码在券商费用缺失时仍有固定费用回退，不能据此声称全部税费已完成真实核验。
- 当前模型复盘有数据时输出 `REVIEW`，无闭环数据时输出 `WARMUP`；没有可信策略本金和资金流登记时，累计收益率与回撤不生成。旧文档中的自动 `KEEP/RETRAIN` 阈值不是当前已落实能力。
- 页面健康、构建成功、任务成功与真实交易成功是不同证据层级。生产配置关闭运营 Agent 和 GitHub 开发 Agent；页面入口存在不等于服务已启用。

本页于 2026-12-12 按源码核对；不据此宣称测试、生产运行或真实交易已通过。继续阅读 [运行架构](runtime-architecture.md) 与 [数据流与事实边界](data-flow.md)。
