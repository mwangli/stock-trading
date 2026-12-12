---
id: adr-document-workbench
title: ADR：内置 Markdown 文档工作台
sidebar_position: 20
owner: decisions
type: decision
status: ACCEPTED
last_verified: 2026-12-12
slug: /decisions/document-workbench/
source_paths:
  - master@stock-web/src/desktop/pages/documentation
  - master@stock-web/Dockerfile
  - master@stock-server/Dockerfile
  - master@documents
  - master@AGENTS.md
---

# ADR：内置 Markdown 文档工作台

## 背景与本次恢复

原工作台在旧 `stock-web` 分支维护 24 篇文档。2026-12-11 单仓迁移提交 `5b91c32a` 带入页面却未迁入 `documents/`，注册表改为只导入 README，导致分类目录和全部主题消失。完整来源仍可由 `703378ae` 读取。

只恢复旧文字会让已过时的双分支部署、旧命令、可变持仓规则和历史回测结果看起来仍然有效；只保留 README 又不足以解释系统和研究证据。2026-12-12 恢复主题并按当前四模块代码更新。

## 决策

README 保留项目总览，根 `documents/` 是工作台分类文档源。`documents/index.md` 对应 `/docs`，README 对应 `/docs/readme`，原分类页 slug 保持不变，避免历史工作台链接失效。Front Matter 的 `source_paths` 使用 `master@path` 或当前仓库路径，不再默认指向旧分支。

工作台沿用目录树、全文搜索、章节锚点、代码复制、源码链接、图表渲染和相邻文档导航，不为文档恢复重做 UI 或引入另一个文档框架。PC 文档页不意味着移动端自动加载同一组件树。

## 打包与索引一致性

- Vite 使用构建期 `import.meta.glob` 导入全部 Markdown，再加入 README；页面内容来自前端制品，不依赖 Java API 动态取文档。
- Web Docker 构建必须 COPY `documents/`，仅改本地注册表不能证明生产镜像含有文档。
- Server 镜像同时复制 README 与分类文档到 `/app/documents`，生产 `STOCK_DOCUMENT_ROOTS` 指向整个目录。
- 本地 Java 默认 `README.md,documents`；其文档列表 / 搜索是独立只读索引，不应与前端页面注册表混为一谈。

## 内容治理

现行源码优先；历史结果保留日期、来源和当时合同，不用旧收益率证明现行策略。`SOURCE_VERIFIED`、`ACCEPTED`、`HISTORICAL` 分别表示源码核对、采用的决策、历史记录，均不是当前生产或真实交易证明。

Front Matter 必须在文件开头，不能插入首行注释。内部 Markdown 链接和 `source_paths` 必须检查；GitHub 默认源码分支为 `master`。迁移时需一起检查目录、注册表、镜像 COPY 和后端索引，防止再次只剩 README。

## 代价与验收

Markdown 变更需要重新构建相关前后端制品，不能只复制到运行容器。验收检查文档总数、六类导航、搜索、空结果、深链接刷新、章节锚点、相邻页面和服务器镜像；HTTP 200 只表示 SPA 壳可达，不足以证明文档内容存在。
