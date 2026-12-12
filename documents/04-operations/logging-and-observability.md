---
id: operations-observability
title: 日志与可观测性
sidebar_position: 30
owner: operations
type: runbook
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /operations/observability/
source_paths:
  - master@stock-core/src/stock_trading/utils/logging_utils.py
  - master@stock-core/src/stock_trading/utils/notifications.py
  - master@stock-core/src/stock_trading/runtime/jobs.py
  - master@.github/script/scheduler.sh
  - master@stock-server/src/main/java/com/stock/console/operations/OperationsService.java
  - master@stock-web/src/desktop/pages/logs/index.tsx
---

# 日志与可观测性

## Python 日志

统一业务日志包含时间、级别、`task`、`step`、`progress` 和 `target`。交互终端写 stderr，可通过 `NO_COLOR` 禁用颜色；结构化任务结果与普通日志分离，避免破坏 JSON 协议。

当前文件为运行根 `data/logs/stock-trading.log`。`TimedRotatingFileHandler` 按午夜日期轮转，保留 30 份；不是旧 `logs/run.log`、20 MB / 14 份或依赖外部 logrotate 的方案。`STOCK_TRADING_LOG_LEVEL` 默认为 `INFO`；非交互进程不重复输出普通控制台日志。

Cron 调度器会把 stderr 追加到同一日志文件，stdout 不作为业务成功依据。容器 Docker 日志采用 local 驱动限制大小与数量，它与 Python 文件日志是两套观测来源，不要混称为同一个轮转机制。

## 任务状态比提交结果更重要

服务器 `stock` 命令提交固定目录任务，由执行器执行。诊断至少核对：动作、业务日期、任务标识、开始结束时间、最终状态与脱敏错误。收到任务 ID 不意味着已完成，更不意味着已成交。

桌面桥接使用受限 Python 进程，前端按任务进度刷新；界面进度或日志消失时，应分清进程退出、执行失败、仍在工作和前端显示问题，不能仅凭动画判断成功。

## 控制台观测

`/api/system/health` 用于查看服务与数据来源可用性；`/healthz` 只说明 Nginx 存活。SQLite、Parquet、日志与任务接口分别核对。日志页面通过已有读取 / SSE 接口呈现信息，Java 只读挂载数据，不通过“修复查询”写入交易状态。

Agent Provider 在标准生产 Compose 中默认关闭，关闭状态不等于交易服务故障。模型复盘的 `WARMUP` / `REVIEW` 也不能直接当作服务不健康或自动重训已执行。

## 敏感信息与推送

账号、股东账号、密码、Token、Cookie、验证码、签名和委托号不得出现在原始验收输出中。券商日志需脱敏，不能通过展示完整响应来“证明”调用成功。

配置 `DEVICE_KEY` 可发送交易结果和异常通知；通知失败只记录警告，不改变原任务结果。移动通知不是券商事实、任务终态或收益结算凭证。

## 故障排查顺序

1. 分清故障层：页面、Java 查询、Python 执行器、行情源还是券商接口。
2. 核对实际服务镜像 SHA、创建时间和健康，而非仅看 CI 绿色。
3. 核对运行根、容器实际挂载、目标文件与更新时间，不只看 Compose 字面值。
4. 核对同一任务 / 业务日期的最终状态、日志和输出制品。
5. 涉及成交时核对券商事实和待闭环数量；通信不确定不能当作拒单后盲目重试。
6. 说明结论属于源码、构建、测试、运行、部署还是另行授权的真实交易验证。

页面空不一定是交易失败，日志无新行不一定是任务未执行；需结合路径、时刻、任务和事实判断，保持最少组件，不为文档验收新增监控服务。
