---
id: operations-local
title: 本地开发与源码验证
sidebar_position: 10
owner: operations
type: runbook
status: SOURCE_VERIFIED
last_verified: 2026-12-12
slug: /operations/local-development/
source_paths:
  - master@stock-core/pyproject.toml
  - master@stock-core/src/stock_trading/config.py
  - master@stock-core/src/stock_trading/runtime/catalog.py
  - master@stock-server/src/main/resources/application.yml
  - master@stock-web/vite.config.ts
  - master@AGENTS.md
---

# 本地开发与源码验证

## 一个分支，三个模块

`master` 是统一维护分支，模块为 `stock-core`、`stock-server`、`stock-web`。各模块独立构建，页面变更不自动重启交易服务。

## Python 环境与运行根

在源码根目录准备 Python 3.12.0；依赖以 `stock-core/pyproject.toml` 为准：

```powershell
uv python install 3.12.0
uv venv --python 3.12.0 .venv
uv pip install --python .venv/Scripts/python.exe -e './stock-core[local]'
.venv/Scripts/stock.exe --help
```

Linux 将解释器、命令路径换为 `.venv/bin/python`、`.venv/bin/stock`。本地研究安装 `local` extra 以包含 XGBoost；只安装基础依赖不包含该模型库。不要沿用仓库根 `-e .`：Python 包已经位于 `stock-core/`。

`STOCK_TRADING_HOME` 显式指定运行根；未指定时 Windows 使用源码根目录，Linux 使用 `$HOME/stock-trading`。运行根保存 `data/` 和根 `*.env`；日志是 `data/logs/stock-trading.log`，不再是 `logs/run.log`。

应用按文件名顺序读取根 `*.env`，支持 UTF-8 / UTF-8 BOM，后读取项覆盖先读取项及同名进程环境。研究根与生产根必须分开；不要把真实券商凭据或服务器 SQLite 当成本地示例数据。

## 本地研究与浏览器开发

| 方式 | 入口 | 特点 |
|---|---|---|
| Web 开发 | `npm --prefix stock-web run dev` | Vite 默认 5173，`/api` 与 `/ws` 代理到 Java 8080 |
| Python 本地研究 | `stock model-research --help` | 查询研究命令；训练和回测须明确授权 |
| Java 查询服务 | `mvn -f stock-server/pom.xml spring-boot:run` | Web 服务，不是 Python 本地研究运行前提 |

依赖安装、构建和启动须有当前任务授权。项目 Node 版本以 `.nvmrc` 为准。Java 默认数据目录为相对 `data`，日志为 `data/logs/stock-trading.log`；其他位置通过 `STOCK_TRADING_DATA_DIR` 和 `STOCK_TASK_LOG` 指定。服务运行目录影响相对路径，必须核对实际路径，不能把空目录当作真实空数据。

文档由 Vite 从根 `documents/` 编译；Java 本地文档根默认为 `README.md,documents`。Front Matter 必须从首行 `---` 开始，不能在其前插入注释。

## 研究入口不能混写

本地 `stock model-research` 是配置执行、查询和比较入口，使用 `--config`、`--list`、`--show`、`--compare` 等；研究前应核对本地数据与具体命令的参数。

Web 页面渲染成功不等于 Python 训练或数据预览能力验证。研究后应检查任务结果、Parquet、模型和研究记录。

## 研究档案

服务器 Web 的“研究记录”是共享档案查询入口；本地 CLI 的列表和搜索只查询本地 SQLite，不能代表服务器已有的全部档案。导入前可执行 `stock model-research --history-export <新文件路径>`，只读盘点已支持的历史报告和本地登记的独立档案并生成元数据文件；该命令不覆盖已有文件。检查文件中的 `records` 和 `errors` 后，可在研究记录页面选择该文件，确认后分批导入服务器。只上传摘要，不上传原始数据或模型；同一 ID 和内容重复导入会复用，不同内容会报冲突，不覆盖原有记录。历史证据未知时保留 UNKNOWN，导入不是重新训练或回测。

研究优先复用已有档案：`stock model-research --search <关键词>` 检索主题、假设、模型、结论及档案内容，`--show <研究ID>` 查看详情，`--compare <ID1,ID2>` 并排查看配置、摘要和分段结果；`--limit` 可限制列表与搜索数量。关键词按完整子串匹配，中文按原文匹配。

独立研究不需要改造成固定训练流程。由研究者在独立制品目录中编写 UTF-8 JSON 档案，再执行 `stock model-research --archive <档案路径>` 登记；该命令只读取档案并写入本地 SQLite，不执行训练、回测或激活。每次登记生成新的研究 ID，原始数据和制品不会被移动或复制。只有 `topic` 必填；其他字段可按已知事实填写，未知值使用 `null`。登记时会拒绝脱敏规则识别到的敏感字段或内容，但不能保证识别所有凭据；不要填写账号、Token、密码、Cookie 或其他密钥。示例结构：

```json
{
  "topic": "方向标签研究",
  "researchDate": "研究实际日期或未知",
  "hypothesis": "研究假设",
  "changedVariable": "相对基线改变的内容",
  "baselineResearchId": null,
  "parentResearchId": null,
  "modelId": null,
  "label": "标签定义和未来跨度",
  "timeContract": "信号时点、买卖时间及价格口径",
  "data": {"source": "数据来源", "range": "研究区间", "split": "实际切分"},
  "code": {"revision": "提交或版本", "changes": "未提交差异的位置或说明"},
  "method": "研究方法与参数",
  "evidenceLevel": "合成测试、训练、样本外回测或真实交易等实际证据",
  "summary": {"metrics": {}, "backtest": null},
  "conclusion": "结论及适用范围",
  "artifacts": ["本地报告或制品路径"]
}
```

档案的完整 JSON 会作为快照保存；`artifact_path` 和 `artifact_hash` 指向并校验登记时的 JSON 文件，而非其中引用的数据或模型。被引用文件移动、修改或缺失不会自动更新档案，代码和数据未冻结时不保证复现。已有 `--import-history` 仅导入其支持的报告格式，并会写 SQLite，不能视为所有历史研究的自动发现；导入前先确认范围。

## 默认检查边界

默认只修改源码并做引用扫描、语法人工检查、差异、编码与敏感信息扫描。未经当前请求授权，不运行测试、构建、启动、安装依赖、训练、回测或券商写接口。临时检查脚本放根 `.tmp/`，结束后删除，不新增 Python 正式测试目录。

验证分层记录：源码 → 构建 → 测试 → 页面/进程运行 → 服务器部署 → 真实交易。前一层不证明后一层；尤其不要为了验收文档执行 `broker-check` 或买卖命令。
