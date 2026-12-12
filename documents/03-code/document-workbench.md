---
id: code-document-workbench
title: 文档工作台实现
sidebar_position: 40
owner: code
type: implementation
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /code/document-workbench/
source_paths:
  - master@documents/index.md
  - master@stock-web/src/desktop/pages/documentation/index.tsx
  - master@stock-web/src/desktop/pages/documentation/documentRegistry.ts
  - master@stock-web/src/desktop/pages/documentation/MarkdownDocument.tsx
  - master@stock-web/src/desktop/pages/documentation/MermaidDiagram.tsx
  - master@stock-web/Dockerfile
  - master@stock-server/src/main/java/com/stock/console/documents/DocumentService.java
---

# 文档工作台实现

## 内容来源与路由

文档工作台位于 PC Web 的 `/docs/*`，由根 `documents/` 的 Markdown 和根 `README.md` 在前端构建期打包。浏览文章不依赖后端文档 API；正常打开工作台仍需 Web 登录会话，因为它位于 PC 受保护布局内。

恢复后的目录保留历史 24 篇文档主题，并增加 README 阅读入口，共 **25 篇**：

| 来源 | 路由 | 用途 |
|---|---|---|
| `documents/index.md` | `/docs` | 文档中心与分类导航 |
| 其余 23 篇分类 Markdown | Front Matter 的 `slug`，统一位于 `/docs/` 下 | 系统、业务、代码、运维、决策与历史 |
| 根 `README.md` | `/docs/readme` | 项目总览，不与首页抢占 `/docs` |

`documentRegistry.ts` 使用 `import.meta.glob` 读取根 `documents/**/*.md`，解析 Front Matter、生成路由和搜索文本。根 README 单独导入；不能再将注册表缩减成只加载 README，否则目录与搜索都会只剩一篇。

## Front Matter 约定

分类文档第一行必须是 `---`，至少提供 `id` 与 `title`；`slug` 和 `id` 应唯一，已有路由尽量保持稳定。示例仅说明格式，不是额外文档：

```yaml
---
id: unique-document-id
title: 文档标题
sidebar_position: 10
owner: system
type: architecture
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /system/example/
source_paths:
  - master@stock-core/src/stock_trading/config.py
---
```

字段含义：

- `sidebar_position`：同分类排序；目录级顺序由注册表定义。
- `owner`、`type`：领域和文档类型。
- `status`、`last_verified`：证据状态与最近核对日期，不是生产发布或真实交易通过的证明。
- `source_paths`：仓库内源码引用，可显式使用 `master@path`；未写分支时也应使用当前 `master`，不能继续默认旧 `stock-web` 分支。
- `slug`：文档稳定地址，末尾斜杠在查找时统一处理。

Front Matter 前不要加入空行、HTML 注释或 AI 标记。README 没有 Front Matter 时使用总览默认元数据，不必为适配工作台改变 README 的常规格式。

## 导航与搜索

`index.tsx` 根据 `sourcePath` 构建分类树，目录标签对应系统架构、业务设计、代码说明、运行运维、架构决策和设计演进。左侧展示文档数量、目录与搜索结果，正文底部有上一篇/下一篇。

搜索在浏览器中对标题、领域与清理后的正文执行规范化匹配，不是远程语义检索；代码块会从正文搜索文本中剔除。未匹配时应显示空结果，不能回退到某一篇冒充命中。

左、右侧栏宽度支持拖动、键盘调整与本地保存。右侧从 Markdown 二至四级标题生成章节导航，按正文滚动更新高亮；URL Hash 支持章节直达，同名标题通过后缀区分。

## Markdown 渲染与链接

`MarkdownDocument.tsx` 使用 `react-markdown`、GFM 与换行插件，支持表格、代码高亮、复制、相邻文章和文档内链接。HTML 被跳过，不将文档当作可执行页面。

相对 Markdown 链接先按源文件目录归一化，再匹配已注册文档；匹配成功走内部路由，源码等其他仓库路径跳到 GitHub `master`。章节链接继续保留 Hash，因此改标题时也需检查已有章节引用。

Mermaid 代码块由 `MermaidDiagram.tsx` 延迟加载并以 `securityLevel: strict` 渲染；图表源码过期或语法无效时应修正文档，不能通过浏览器临时改 DOM 来掩盖。代码、表格或章节在源码存在不等于已经做过浏览器验收。

## 后端运行期索引

`DocumentService` 根据 `STOCK_DOCUMENT_ROOTS` 在启动时递归读取分类 Markdown，并可单独索引 README，提供：

- `GET /api/documents`：已索引文档的 `id/title/path`。
- `GET /api/documents/content?id=...`：对应内容。
- `GET /api/documents/search?query=...`：标题加权的简单全文匹配。

后端 ID 按配置根顺序和相对文件路径生成，不等于 Front Matter 的 `id`，也不等于前端 `/docs/...` 路由。前后端共用源 Markdown，但前端是构建期快照、后端是启动期文件索引；两者需要分别检查，不能以 API 列表正常证明页面已更新。

## 打包与防止再次丢失

1. `documents/` 与 README 必须提交到统一 `master`，不能只存在旧分支或开发机。
2. 前端 Docker 构建必须在 Vite 构建前复制根 `documents/` 与 README，否则工作台无法发现分类文件。
3. 后端镜像同样复制文档，并使 `STOCK_DOCUMENT_ROOTS` 包含实际分类目录和 README。
4. 改名、删文档或调整 `slug` 时检查首页、相对链接、搜索、路由唯一性和源码链接。
5. 经既有 GitHub CI/CD 替换实际前后端容器后，再检查目录数量、文章内容、内部跳转、章节和搜索；只构建成功不算页面上线。

本轮恢复基线为旧文档分支的 `703378ae`，但正文按当前单仓四模块实现更新。历史报告必须保留历史标识，不能因日期或源码链接更新就把旧研究结果变成当前回测证据。

本页状态表示源码级核对，不预先声称构建、服务器访问或真实交易已经验证。
