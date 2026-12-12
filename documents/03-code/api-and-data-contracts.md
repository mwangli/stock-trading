---
id: code-api-contracts
title: Web API 与数据契约
sidebar_position: 30
owner: code
type: reference
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /code/api-contracts/
source_paths:
  - master@stock-server/src/main/java/com/stock/console/auth/AuthController.java
  - master@stock-server/src/main/java/com/stock/console/auth/AuthInterceptor.java
  - master@stock-server/src/main/java/com/stock/console/command/CommandController.java
  - master@stock-server/src/main/java/com/stock/console/command/CoreCommandService.java
  - master@stock-server/src/main/java/com/stock/console/documents/DocumentController.java
  - master@stock-web/src/utils/request.ts
  - master@stock-web/src/commands/transport.ts
  - master@stock-core/src/stock_trading/runtime/server.py
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@stock-core/src/stock_trading/runtime/jobs.py
---

# Web API 与数据契约

本页按统一 `master` 的 Controller、Python 内网适配器和前端 transport 核对，不修改现有协议。Java 对外使用 `/api`，Python 对内使用 `/internal`；浏览器不得直接使用 Python Token 或拼接任意核心动作。

## 认证与统一响应

Java 普通 JSON 响应为 `ApiResponse<T>`：

```json
{
  "success": true,
  "data": {},
  "message": null
}
```

错误响应通常为 `success=false`、`data=null` 和中文 `message`；HTTP 状态和业务 `success` 都应检查。SSE 日志流不是上述普通 JSON 对象。

| 方法与路径 | 请求 / 返回要点 |
|---|---|
| `POST /api/auth/login` | JSON `username/password`，校验同源 `Origin` 与 BCrypt 哈希；建立新 Session |
| `GET /api/auth/me` | 返回当前用户和该 Session 的 `csrfToken` |
| `POST /api/auth/logout` | 退出并清理 Session，需要写请求 CSRF 校验 |
| `GET /api/system/health` | 返回 `status/time/trading/market`，数据源可用性与服务 UP 分开解释 |

登录与系统健康不经过通用 Session 拦截，其余 `/api/**` 请求需要登录；非 GET/HEAD/OPTIONS 请求需要 `X-CSRF-Token`。登录缺少或不匹配同源 `Origin` 返回 403，凭据不匹配返回 401。前端请求层统一携带会话，401 触发会话失效处理，不在页面硬编码密码或 Token。

## 只读业务接口

| 领域 | 方法与路径 | 主要参数与含义 |
|---|---|---|
| 总览 | `GET /api/dashboard/overview` | 账户快照、闭环绩效与数据状态聚合 |
| 行情 | `GET /api/market/status` | Parquet 数据源状态 |
| 行情 | `GET /api/market/instruments` | `keyword`、`limit`，股票搜索 |
| 行情 | `GET /api/market/active-instruments` | `keyword/page/pageSize`，活跃股票分页 |
| 行情 | `GET /api/market/bars` | `code/interval/limit`，日线或分钟线；默认 `interval=day` |
| 行情 | `GET /api/market/statistics` | 最新交易日统计 |
| 行情 | `GET /api/market/daily-ranking` | `limit`，日行情排名，不是模型预测排名 |
| 交易 | `GET /api/trading/status` | SQLite 交易事实源状态 |
| 交易 | `GET /api/trading/orders` | `limit`，委托与尝试查询 |
| 交易 | `GET /api/trading/fills` | `limit`，成交摘要 |
| 交易 | `GET /api/trading/trades` | `limit`，已匹配买卖的闭环交易 |
| 交易 | `GET /api/trading/positions` | `limit`，由同步成交减去已匹配数量推导的展示持仓 |
| 模型 | `GET /api/models/overview` | 模型版本、预测和已实现交易表现 |
| 模型 | `GET /api/models/predictions` | `limit`，读取 `prediction_rank` |
| 模型 | `GET /api/models/evaluations` | `limit`，核心已保存的评价 |
| 运维 | `GET /api/operations/status` | 数据与日志状态 |
| 运维 | `GET /api/operations/logs` | `lines`，默认 500 行日志快照，不是分页游标接口 |
| 运维 | `GET /api/operations/logs/stream` | `text/event-stream` 日志流 |
| 通知 | `GET /api/notifications` | `afterId/seenId/limit`，通知读取 |
| 文档 | `GET /api/documents` | 后端已索引文档列表 |
| 文档 | `GET /api/documents/content` | `id`，后端文档内容 |
| 文档 | `GET /api/documents/search` | `query/limit`，简单全文搜索 |

行情与交易接口包含动态字段，具体列名以当前查询 SQL 的别名及前端类型为准，不以历史数据库的字段猜测。展示持仓不是券商实时可卖持仓；净收益字段也不证明券商费用已完整返回。研究毛收益、真实成交毛收益和实际费用后的净收益应明确区分。

## 固定命令接口

| 方法与路径 | 含义 |
|---|---|
| `GET /api/command/catalog` | Python server 目录及参数定义 |
| `POST /api/command/submit` | 提交目录内的固定动作 |
| `GET /api/commandRun/list?limit=50` | 最近任务，limit 介于 1 与 200 |
| `GET /api/commandRun/byRequestId/{requestId}` | 按原请求幂等键查任务 |
| `GET /api/commandRun/{runId}` | 单任务详情 |
| `GET /api/commandRun/{runId}/logs` | 脱敏日志 `lines` |
| `POST /api/modelPackage/upload` | multipart 文件字段 `file`，最大 512 MiB |

提交 JSON 的字段如下，不包含任意 Shell、工作目录或可执行文件：

| 字段 | 约束 |
|---|---|
| `requestId` | 必填 UUID，同一次任务的查询与重试使用相同值 |
| `action` | 必填固定动作名，Java 格式为 `[a-z][a-z0-9-]{0,63}`，Python 继续校验目录 |
| `parameters` | 必填对象，只允许该动作目录中定义的参数 |

Java 由当前会话补充 `source=WEB` 和 `requestedBy`，再以独立 Bearer Token 转发。Python 按 server 目录校验，不开放 local 的训练、回测、完整研究和本地文件扫描。

返回任务包含 `runId/requestId/action/parameters/environment/source/requestedBy/businessDate/status/createdAt/startedAt/finishedAt/result/error`。任务列表返回 `{runs:[...]}`，列表中的 `result` 置空，完整结果到详情读取。`businessDate` 按上海时区在登记时确定，不能用前端浏览器本地日期覆盖。

`status` 为 `PENDING`、`RUNNING`、`SUCCEEDED`、`PARTIAL`、`FAILED`、`INTERRUPTED`。HTTP 202 只表示任务已被接受；`SUCCEEDED` 只表示动作完成，不等于真实订单成交。

同一 `requestId` 对应不同动作、参数或环境时拒绝；有其他活动任务时返回冲突。提交超时或网络错误属于结果不确定，应先按原 ID 查询，不自动生成新 ID 重复执行。任务 `requestId` 与每次报价的 `clientOrderId` 是不同层次的幂等键。

### 模型包

上传后返回 `packageId/modelId/modelArtifactHash`，仅表示包已被验证并存储，**没有激活模型**。随后提交 `model-import`，参数为该 `packageId`，由 Python 校验源码、依赖、文件哈希及模型合同并切换激活记录。成功结果带 `requiresFreshRanking=true`，必须再生成当前模型排名。

包不上传本地 SQLite、券商凭据或任意文件；已存在线上行情不被覆盖。512 MiB 限制同时覆盖接收与解压后大小，不能只检查浏览器文件体积。

## Python 内网接口

`runtime/server.py` 默认监听 `0.0.0.0:8765`，Compose 不映射宿主机端口。除健康接口外，使用至少 32 字符的独立 `STOCK_CORE_TOKEN`，通过 `Authorization: Bearer ...` 校验。

| 方法与路径 | 对应能力 |
|---|---|
| `GET /health` | `{status: UP}`，不校验 Token |
| `GET /internal/command/catalog` | server 固定命令目录 |
| `POST /internal/command/submit` | 接受 JSON 任务，返回 202 |
| `GET /internal/commandRun/list` | 最近任务 |
| `GET /internal/commandRun/byRequestId/{requestId}` | 按幂等键查询 |
| `GET /internal/commandRun/{runId}` | 任务详情 |
| `GET /internal/commandRun/{runId}/logs` | 脱敏日志 |
| `POST /internal/modelPackage/upload` | 原始 ZIP 文件体，声明 `Content-Length` |

Python 内网成功结果直接返回 JSON，不套 Java `ApiResponse`；Java 适配成功后才包装。核心错误包括认证 401、参数 400、不存在 404、活动任务冲突 409、包过大 413、文件或状态暂不可用 503。通用任务 JSON 上限 1 MiB；接口不接受分块传输替代声明的长度。

## Tauri 本地进程契约

本地研究通过 `localCommandTransport` 的 Tauri `invoke` 调用 `core_catalog/core_submit/core_runs/core_run/core_logs` 等受限原生命令，再以 JSON stdin/stdout 调用 `stock-core-task --environment local`。不经过 Java，也不启动本地 HTTP。

`research-snapshot/research-files/research-file-metadata/research-preview` 只允许 local，不能当作服务器接口。普通浏览器没有 Tauri bridge；共用 React 类型不等于共用所有环境权限。

## 可选 Agent 接口

当前代码保留以下路径；生产 Compose 关闭运营和 GitHub 开发 Agent，不能把接口存在描述为已启用：

- `GET /api/agent/status`、`GET/POST /api/agent/sessions`。
- `GET /api/agent/sessions/{sessionId}/history`、`POST /api/agent/chat`。
- `GET /api/agent/development/status`。
- `POST /api/agent/development/tasks`、`GET /api/agent/development/tasks/{taskId}`。
- `POST /api/agent/development/tasks/{taskId}/cancel`、`GET /api/agent/development/tasks/recent`。

问答不是交易委托接口，GitHub 开发功能也不写交易数据库。所有受保护写路径仍遵循 Session 与 CSRF 约束。

## 契约维护和验证等级

数据字段变动应一起核对 Python Schema、Java SQL 别名、Controller、前端类型及文档。Python 当前 Schema 由核心迁移，Java 不能删库或改表迁就查询。文档接口的后端 ID 与 Front Matter ID、页面路由不同，不应混用。

本页于 2026-12-12 做源码级核对，没有执行接口请求、测试、容器部署或真实交易验证；运行可用性和成交事实须另行取证。
