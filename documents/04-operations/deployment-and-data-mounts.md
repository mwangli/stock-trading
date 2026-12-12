---
id: operations-deployment
title: 部署、发布与数据挂载
sidebar_position: 20
owner: operations
type: runbook
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /operations/deployment/
source_paths:
  - master@.github/workflows/ci-cd.yml
  - master@.github/script/deploy-images.sh
  - master@.github/script/scheduler.sh
  - master@.github/config/stock-trading.cron
  - master@stock-core/Dockerfile
  - master@stock-server/Dockerfile
  - master@stock-web/Dockerfile
  - master@docker-compose.yml
---

# 部署、发布与数据挂载

## 三容器拓扑

| 服务 | 角色 | 边界 |
|---|---|---|
| `stock-web` | Nginx 静态 Web、`/api` 和 `/ws` 反向代理 | 不直接读写 SQLite、不持有券商协议 |
| `stock-server` | Java 认证、只读数据查询、受限任务和模型包转发 | 只能通过 Python 内网调用，不执行任意 Shell |
| `stock-core` | Python 固定命令执行器，内网默认 8765 | 唯一业务状态写入者，生产不开放训练回测 |

Compose 的 `console` 网络连接前后端，`core` 为内部网络连接 Java 与 Python，`market` 为 Python 外部数据访问。默认 Web 绑定 `127.0.0.1:8088`，生产对外入口取决于根环境中的 `STOCK_WEB_BIND`、`STOCK_WEB_PORT` 或宿主代理，不能仅凭默认文件猜测公网端口。

## 单仓 CI/CD

`master` 是唯一主维护与发布来源。`ci-cd.yml` 在 push/PR 时运行四模块检查；部署只在 `workflow_dispatch`、`deploy=true`、`refs/heads/master` 条件下进行。

镜像模块由输入 `modules` 选择，当前选择是 `all` 或单一服务。镜像发布依赖 Python、Server、Web 检查；桌面检查另行观察，不能因为 deploy 成功就省略其结论。

部署步骤：

1. 在 GitHub Runner 构建并推送带完整提交 SHA 的镜像。
2. 向 `$HOME/stock-trading/releases/<SHA>` 上传 Compose、部署和调度配置。
3. 独立临时 Docker 登录配置，避免凭据留在常规配置。
4. 备份根环境、Compose、Cron；SQLite 存在时通过只读源连接备份。
5. 只更新选中服务的镜像变量，拉取镜像，`up --no-build --no-deps --wait`。
6. 仅 Core 发布安装调度；打印实际容器镜像、Created、status 和 health。

这条链路不运行模型训练、回测或手工交易。服务启动后既有 Cron 仍会按原计划工作，发布本身不是停用自动交易的开关。

## 发布边界与恢复

只发布所改服务，Web 改动不必重启 Core。文档源改变时：Web 制品需要重新打包 Markdown，Server 镜像也需要带入新的文档索引源，不能只上传一个静态目录就声称两端已同步。

当前脚本的备份目录为发布路径下 `previous`，重复部署相同 SHA 时会因已有目录而报错；重新执行前须查明实际状态，不擅自删除备份或跳过检查。两个服务分开发布时应使用可追溯的发布提交，不修改镜像标签含义。

失败时脚本恢复上一份根环境、Cron、Compose 并尝试恢复选中服务；数据库备份保留，不自动覆盖在线数据库。恢复动作也必须查实际容器，不能把“执行过回滚”当作“业务已经恢复”。

## 挂载与凭据

| 来源 | 容器目标 | 权限 / 用途 |
|---|---|---|
| `${STOCK_DATA_DIR:-./data}` | Core `/runtime/data` | 可写，唯一业务权威 |
| 同一数据源 | Server `/runtime/data` | 只读，SQLite / Parquet / 日志查询 |
| 根 `.env` 或 `STOCK_ENV_FILE` | Core 运行环境 | 券商及内网参数；不挂给前端 |
| 镜像内 README 和 `documents/` | Server `/app/documents` | 文档 API 和检索源，不包含环境文件 |
| 前端构建制品 | Nginx `/usr/share/nginx/html` | Markdown 已编译到资源，不依赖运行时读取宿主文档 |

`STOCK_CORE_TOKEN` 为至少 32 字符的独立凭据，仅内网核心调用使用；Web 写接口仍须登录与 CSRF。Java 不获得券商凭据，生产 SQLite 不挂为可写。`STOCK_TRADING_HOME=/runtime` 是容器内部运行根，不是宿主机源码目录。

## Cron 和异步任务

Cron 模板声明 `CRON_TZ=Asia/Shanghai`，09:30 卖、14:00 买、16:10 `after-close`、20:20 `order-review`、周日 03:00 清理。调度器经 `docker compose exec -T stock-core` 提交命令，错误输出追加到 `data/logs/stock-trading.log`。

服务器 CLI 返回的是任务提交结果。真正的采集/交易/复盘在执行器中完成，必须核对任务终态和日志；不再把旧 Shell `flock`、旧 Wheel 安装路径或 09:35 / 13:05 调度描述为当前实现。

## 验收证据

- 源码层：路径、镜像 COPY、目录加载、只读权限和命令目录一致。
- CI 层：记录具体提交及构建、测试、镜像、部署各 job 的结论。
- 容器层：实际 `docker ps` / `inspect` 的镜像 SHA、创建时间、健康与挂载；旧容器不得仍占服务入口。
- 访问层：健康接口、有效登录、文档数量、内容、搜索、内部链接与控制台错误。
- 业务层：相应任务终态及数据制品，而非仅 HTTP 200。
- 真实交易层：另行授权后的券商事实；不能由以上任一层代替。
