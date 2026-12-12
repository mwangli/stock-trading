---
id: business-market-data
title: 市场数据与质量
sidebar_position: 10
owner: business
type: design
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /business/market-data/
source_paths:
  - master@stock-core/src/stock_trading/market/sources.py
  - master@stock-core/src/stock_trading/market/storage.py
  - master@stock-core/src/stock_trading/market/workflows.py
  - master@stock-core/src/stock_trading/market/quality.py
  - master@stock-core/src/stock_trading/market/transform.py
---

# 市场数据与质量

## 数据链路与权威来源

市场数据由 `stock-core` 的 Python 链路采集和派生。当前 `master` 单仓包含 Python 核心、Java 控制台、React Web 和 Tauri 桌面薄壳；不再依赖两个分支分别维护业务和页面。

```text
外部行情 → raw Parquet → derived 数据 → Qlib → 特征/标签/模型
券商实时账户、持仓与五档 → 当次委托决策
```

历史 Parquet 服务于研究、标签和排名，不替代真实委托前的五档。SQLite 保存任务、制品登记、预测和交易事实，不替代 Parquet 存放原始行情。

## 三个阶段与采集等级

| 阶段 | 当前入口 | 职责 |
|---|---|---|
| 采集 | `stock data-collect` | 检查股票清单，补齐指定范围的外部原始行情 |
| 派生 | `stock data-generate` | 从 raw 生成基础指标、累计复权因子和分钟聚合 |
| 模型准备 | `stock model-prepare` | 按模型数据合同读取可用数据并准备 Qlib |

采集参数 `level` 表示本次要采集的类型，不是“一次获取所有低等级数据”的承诺：

| level | 主要数据 | 当前提供方 |
|---|---|---|
| `1` | 日线，另按需检查股票基础信息 | BaoStock |
| `2` | 5 分钟历史 | BaoStock |
| `3` | 1 分钟历史 | 已适配的券商行情协议 |

`runtime/operations.py` 的完整研究和收盘编排会按所需等级顺序调用采集；直接调用单个等级时，不应假定其他等级已准备完成。研究回填必须显式指定日期范围；每日增量与全量回填应分别执行。

## 当前目录

以下路径相对运行根目录，实际根由 `STOCK_TRADING_HOME` 决定：

| 路径 | 内容 |
|---|---|
| `data/market/raw/stock/stocks.parquet` | 股票清单、生命周期与快照信息 |
| `data/market/raw/daily/code=<code>/bars.parquet` | 单股日线原始事实 |
| `data/market/raw/minute5/code=<code>/bars.parquet` | 单股 5 分钟行情 |
| `data/market/raw/minute1/code=<code>/...` | 按月分区的 1 分钟行情 |
| `data/market/derived/basic/code=<code>/indicators.parquet` | 从日线生成的基础指标 |
| `data/market/derived/factor/code=<code>/factors.parquet` | 累计复权因子 |
| `data/market/derived/minute5_summary/code=<code>/windows.parquet` | 全日特征和买卖窗口 VWAP |
| `data/market/derived/minute1_morning_summary/code=<code>/features.parquet` | 午间可知的上午分钟特征 |

股票代码由 `market/domain.py` 统一转换。`sh.600000`、研究使用的标准证券代码和券商六位代码属于不同边界，不能跳过转换直接混用。

## 当前 T+1 价格窗口

L1、L2 现在使用相同的交易时间合同：`D` 收盘形成信号，`D+1` 的 `14:00–15:00` 买入，`D+2` 的 `09:30–11:30` 卖出。即使 L1 不使用分钟特征，其窗口标签和回测价格仍依赖对应的分钟价格事实。

`transform.py` 按 5 分钟 K 线的起止时间聚合窗口：上午卖出窗口目标为 24 根、下午买入窗口目标为 12 根。当前完整性判断分别接受至少 22 根和 11 根，并检查窗口首尾时间及正成交量；不能把“存在几根分钟线”当成有效标签。

L3 使用午间特征和 `13:00–14:00` 卖出窗口，是另一研究合同。当前 1 分钟上午特征检查精确时间点集合，不能用相邻交易日或未来下午数据补齐上午特征。具体标签边界见[模型矩阵与策略标签设计](./model-matrix-design.md)。

## 质量、失败与保留

- 覆盖率阈值由 `STOCK_TRADING_DATA_QUALITY_MIN_RATIO` 控制，默认 `0.8`；股票生命周期、字段质量和模型必需数据仍分别检查，覆盖率不是对坏数据的豁免。
- 股票基础信息异常时，不应将空响应误报为“全市场没有股票”；采集结果可能是 `PARTIAL`，需要继续查看 `errors` 和各子阶段状态。
- 当前配置的默认历史范围为 1825 个自然日，分钟历史保留常量为 `366 × 5` 天；旧版“原始 5 分钟只保留 90 天”的说明不再适用。
- 准备数据的失败与采集失败是不同阶段：原始行情存在，不代表 derived、Qlib、标签或目标执行日期排名已经可用。
- 数据源账号、Token、签名和密码只放运行根的 `*.env`，不进入文档、版本库或示例数据。

## 页面与桌面查看边界

Web 的行情查询读取已落盘数据，不在普通页面读取请求中临时抓取 BaoStock。桌面本地研究提供数据发现和 Parquet 预览；本地研究数据与服务器状态必须分开，不上传本地 SQLite 覆盖生产。

遇到空数据，先区分运行根不一致、文件缺失、研究区间无数据、派生阶段未完成和真实业务为空。检查任务状态、文件更新时间、数据层及模型所需字段，而不是仅凭页面空表判断采集成功或失败。

## 源码与验证状态

采集入口见 `market/workflows.py`，外部适配见 `market/sources.py`，路径与写入见 `market/storage.py`，质量判断见 `market/quality.py`，窗口及特征见 `market/transform.py`。

本页于 2026-12-12 按当前源码核对；没有执行行情采集、质量任务、训练、回测或真实交易。具体环境的数据覆盖率和数据源连通性必须另行验证。
