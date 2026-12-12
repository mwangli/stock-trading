---
id: code-java-console
title: Java 查询与受限命令控制台
sidebar_position: 10
owner: code
type: implementation
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /code/java-readonly-console/
source_paths:
  - master@stock-server/src/main/java/com/stock/console/config/ConsoleProperties.java
  - master@stock-server/src/main/java/com/stock/console/facts/TradingFacts.java
  - master@stock-server/src/main/java/com/stock/console/market/MarketRepository.java
  - master@stock-server/src/main/java/com/stock/console/command/CoreCommandService.java
  - master@stock-server/src/main/java/com/stock/console/auth/AuthInterceptor.java
  - master@stock-server/src/main/java/com/stock/console/web/ApiResponse.java
  - master@docker-compose.yml
---

# Java 查询与受限命令控制台

## 当前职责

`stock-server` 是 Java 17 / Spring Boot 控制台，承担登录、只读查询、文档索引及对 Python 固定命令的受限调用。它不是交易引擎，也不再符合旧文档“永不调用 Python、绝不触发任务”的描述。

业务状态、订单意图、券商事实与模型激活仍只由 Python 写入 SQLite。Java 不直接下券商订单、不运行任意 Shell、不改写 Python 业务规则或数据库 Schema。

## 包结构

| 包 | 责任 |
|---|---|
| `auth`、`config` | 登录会话、CSRF 与配置 |
| `dashboard`、`facts` | SQLite 事实与收益聚合 |
| `market` | Parquet 股票、日线、分钟及统计查询 |
| `trading`、`model` | 委托、闭环交易、推导持仓与模型查询 |
| `command` | Python 命令目录、提交、查询、日志和模型包上传 |
| `operations`、`notification` | 数据源状态、日志/SSE 与通知读取 |
| `documents` | Markdown 索引与搜索 |
| `agent` | 可选运营问答与受限 GitHub 开发功能 |
| `web` | `ApiResponse` 与异常响应 |

生产 Compose 将 `AGENT_ENABLED` 和 `GITHUB_AGENT_ENABLED` 设为 `false`。代码或页面中保留 Agent 入口不代表生产服务已启用；Agent 也不是交易执行路径。

## 只读数据访问

`TradingFacts` 在 DuckDB 连接中以 `TYPE sqlite, READ_ONLY` 附加 Python 的 `data/state/trading.db`，读取 `prediction_rank`、`model_version`、`account_snapshot`、`broker_order`、`realized_trade` 等事实。没有 JPA 交易实体，也不通过 Java 维护另一份交易数据库。

`MarketRepository` 使用 DuckDB `read_parquet` 读取原始和派生行情，路径来自受限仓库逻辑，参数由 PreparedStatement 绑定。源码保留部分旧行情位置读取支持，但新文档和新数据应以 `market/raw/`、`market/derived/` 为主，不能重建旧双轨数据源。

Compose 设置 `STOCK_TRADING_DATA_DIR=/runtime/data`，将宿主机 `${STOCK_DATA_DIR:-./data}` 挂载为只读卷；本地默认是相对工作目录的 `data/`，其他目录显式配置该环境变量。日志由 `STOCK_TASK_LOG` 指定。

### 展示字段的事实含义

- 收益聚合以 `realized_trade` 的已匹配交易为来源，不按账户权益差额计算盈利。
- `positions` 是根据同步买入数量扣除已匹配卖出数量推导的展示持仓，不是券商此刻可卖数量；交易前 Python 仍须实时查询券商。
- `account_snapshot` 是已保存的资金快照，不是持续刷新中的实时账户。
- 毛收益与净收益字段不能混用；券商费用缺失时核心仍有固定费用回退，读取净收益不等于已完成真实税费核验。

## 受限 Python 调用

`CommandController` 接收目录、任务查询和受认证的命令提交，`CoreCommandService` 只转发到配置的 Python 源地址，不提供任意 URL 或 Shell 参数。

1. Web 读取 `/api/command/catalog`，以 Python server 目录展示可用命令和参数。
2. 提交 `requestId`、`action`、`parameters`，Java 从当前 Session 取操作用户并加入来源 `WEB`。
3. Java 使用独立 Bearer Token 调用 `/internal/command/submit`。
4. Python 校验目录、登记任务并启动 worker；Web 再按 `runId` 查询状态和日志。

模型包上传由 Java 以文件流转发给 Python，最大 512 MiB；上传只登记包，激活仍通过固定 `model-import` 命令执行。服务器不提供训练或回测任务。

调用超时时 Java 返回“结果尚不确定”，应按相同 `requestId` 查询或重试，不用新请求重复执行。接口 HTTP 成功和任务 `SUCCEEDED` 都不等于券商订单已经成交。

## 登录与安全边界

- `/api/auth/login` 使用用户名和 BCrypt 密码哈希校验，要求同源 `Origin`；成功后重建 Session 并返回 CSRF Token。
- `/api/system/health` 与登录入口不经过通用 Session 拦截；其余 `/api/**` 请求需要有效登录。
- 非 GET/HEAD/OPTIONS 请求还需匹配 Session 的 `X-CSRF-Token`。
- Python 内网接口使用独立 `STOCK_CORE_TOKEN`，不得发送到浏览器、写入文档或日志。
- Session、Token、账号、股东号、Cookie、券商委托号和原始签名参数不能粘贴到用户报告。

## 文档索引与错误解释

`DocumentService` 在启动时按 `STOCK_DOCUMENT_ROOTS` 读取 README 与分类 Markdown，提供列表、内容和搜索。它是只读运行期索引，与前端构建期打包的工作台不是同一加载过程；更新镜像后应分别核对两者。

查询可能返回空集合、`available=false` 或错误响应。此类结果不应解释为“券商确实没有订单”或“上游数据已修好”。日志、数据文件不可读与真实业务为空必须分开，数据 Schema 的维护和迁移仍由 Python 负责。

## 维护与验证

新增展示字段时同时核对 Python 表定义、SQL 别名、Controller 响应和前端类型；新增业务动作应先进入 Python 固定目录，不能直接在 Java 实现交易规则。数据源异常不得通过删除 `trading.db` 或重新创建历史库规避。

本页为 2026-12-12 的源码核对，不是编译、接口运行、容器发布或真实交易验证。接口清单见 [Web API 与数据契约](api-and-data-contracts.md)。
