---
id: business-agent
title: 可选控制台 Agent 与证据
sidebar_position: 50
owner: business
type: design
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /business/agent-conversation/
source_paths:
  - master@stock-server/src/main/java/com/stock/console/agent/AgentController.java
  - master@stock-server/src/main/java/com/stock/console/agent/AgentService.java
  - master@stock-server/src/main/java/com/stock/console/agent/AgentReadTools.java
  - master@stock-server/src/main/java/com/stock/console/agent/DevelopmentTaskService.java
  - master@stock-web/src/desktop/pages/agentConversation/index.tsx
  - master@docker-compose.yml
---

# 可选控制台 Agent 与证据

## 当前部署状态

Agent 的源码保留在当前 `master` 单仓的 `stock-server` 与 `stock-web`，不再是另一条 `stock-web` 分支的独立系统。**当前三容器部署配置显式设置 `AGENT_ENABLED=false`、`GITHUB_AGENT_ENABLED=false`，不会默认调用外部模型或自动修改仓库。**

Python 数据、模型排名、交易、结算与任务执行均不依赖 Agent，不由对话模型决定委托。文档恢复不启用 Agent、不更改模型配置，也不增加新的外部服务。

## 保留的两类能力

| 类别 | 源码职责 | 当前边界 |
|---|---|---|
| 运营对话 | Markdown 检索、只读业务工具、中文回答与证据引用 | 解释已记录事实，不生成真实订单 |
| 受限开发任务 | 对显式配置的 GitHub 仓库执行开发流程，查看 Actions 结果 | 独立配置且默认关闭，不接触券商业务写操作 |

普通 Java 控制台可调用 Python 固定命令目录，这不意味着 Agent 具备任意命令调用权限。受限业务命令、Agent 只读工具和受限开发任务是不同接口，不能混为“对话即可交易”。

## 证据如何形成

运营对话的源码流程为：

```text
用户问题
→ 规范化与长度检查
→ 检索 Markdown 文档
→ 读取确定性业务工具事实
→ 形成回答与 evidenceRefs
→ 脱敏后保存进程内会话消息
```

`AgentService` 在 Agent 未启用、Provider 未配置或调用失败时使用本地只读摘要；出现这类回答不表示外部模型已经启用或验证成功。会话和开发任务状态保存在 JVM 内存，不应当作跨重启的业务权威数据库。

文档检索命中仅表示找到了文字，不证明文档内容已经经过对应运行验收。回答的证据应区分 `document:` 文档来源、只读工具数据与 SQLite 记录，并同时注意数据更新时间、任务终态、费用来源和未知字段。

## 不可越过的业务边界

- 模型分数、预测排名和对话意见都不等于券商成交。
- Agent 不新增买入候选、不改写排名、不猜测券商字段，不调用真实委托或撤单。
- 工具不接受任意 SQL、任意服务器文件路径或任意 Shell。
- 未配置服务的本地摘要不得假装已经完成外部研究或实时市场核验。
- 账号、Token、密码、签名、股东账号、Cookie 和委托标识不进入回答、文档或原始日志粘贴。
- 受限开发任务即便启用，也不能据此获取交易数据库、券商凭据或任意生产命令权限。

对收益问题必须先区分研究毛收益与真实已实现净收益；费用回退、未匹配成交和缺失策略本金都应明确说明，见[收益与模型评估](./performance-evaluation.md)。

## 文档与部署核对

文档工作台由仓库 Markdown 生成，后端只读文档索引用于检索。前端可阅读文档，不代表后端索引已包含同样文件；发布时应分别核对文档打包和索引范围。

部署 Agent 不是行情、推理、交易或文档阅读的前提。当前不恢复历史向量库、长期记忆、交易计划审批、独立 Agent 服务或可写交易工具。

## 源码与验证状态

运营接口和回答编排见 `AgentController.java`、`AgentService.java`，工具边界见 `AgentReadTools.java`，开发任务见 `DevelopmentTaskService.java`，部署默认开关见根 `docker-compose.yml`。

本页于 2026-12-12 完成源码核对。本次没有调用外部模型、运营 Agent、开发任务、券商接口或真实交易；源码保留能力不等于这些能力已经在当前服务器启用或通过验收。
