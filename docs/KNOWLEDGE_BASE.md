# Knowledge Base（知识库）基于开源项目的二次开发方案

> 核心思路：**底层文档解析、向量存储、RRF 混合重排与知识图谱全部交给成熟开源项目**；`hermes-wx` 只负责**「选型适配器 + 作用域隔离（Namespace）+ 微信动态记忆喂料 + 溯源展示」**。

---

## 1. 推荐开源知识库底座选型对比

| 开源项目 | 定位与核心能力 | 对接方式 | 推荐场景 |
|---|---|---|---|
| **[`tobi/qmd`](https://github.com/tobi/qmd)**（⭐ Mac 本地首选） | 单文件 SQLite（`FTS5` + `sqlite-vec`）混合检索引擎，内置 Query 扩展、BM25+向量 RRF 融合与本地 LLM 重排 | 原生 `qmd mcp`（`stdio` / `--http`）或 CLI | 个人 Markdown 笔记（思源/Obsidian）、FAQ、日常文档，**零 Docker 极轻量** |
| **[`HKUDS/LightRAG`](https://github.com/HKUDS/LightRAG)** | 实体-关系**知识图谱 + 向量**双层检索（支持 `local`/`global`/`hybrid`/`mix` 模式），增量更新图谱 | `lightrag-server` FastAPI + `lightrag-mcp` | 客户/项目/人物关系复杂的长程聊天记忆与跨文档关联推理 |
| **[`Mintplex-Labs/anything-llm`](https://github.com/Mintplex-Labs/anything-llm)** | 桌面端/Docker 一体化 RAG，自带美观 UI、Workspace 多空间隔离与 PDF/Word 解析 | 内置 MCP Server + REST API | 想直接用现成桌面 UI 拖拽传文件、按客户建 Workspace |
| **[`infiniflow/ragflow`](https://github.com/infiniflow/ragflow)** | DeepDoc 高精度版面/复杂表格/扫描件 PDF 解析 + 精确原文引用 | REST API / MCP | 大量合同、报价单、带复杂表格的 PDF 说明书场景 |

> **建议组合**：个人与日常开发先用 **`qmd`**（或直接把 `SiYuanWorkspace` 导出目录喂给 `qmd`）+ 本项目内置轻量 BM25 作冷启动兜底；需要复杂人脉与项目关系网时再叠加 **`LightRAG`**。

---

## 2. 基于开源底座的二次开发重点（4 件事）

### 2.1 统一知识库适配器（`KBAdapter`）
在当前 [kb.py](../src/hermes_wx/kb.py) 基础上抽象一层标准检索接口，配置 `kb.backend` 即可无缝切换：
- `local`：当前内置的零依赖 SQLite BM25（开箱即用，无外部依赖时兜底）；
- `qmd`：直接调用 `qmd query --json` 或连 `qmd mcp --http`（按 `collection` 参数隔离命名空间）；
- `lightrag`：调用 `http://127.0.0.1:9621/query` 与 `/documents/text`（支持增量把微信摘要写入图谱）；
- `http_generic`：通用 RAG HTTP 接口（方便对接 AnythingLLM / RAGFlow / Dify）。

### 2.2 微信场景刚需二开：Namespace 防串台隔离
开源知识库默认多为「单人全库检索」，直接接微信容易**把内部报价/私人笔记发给外部客户**。二次开发必须在调用层强制做作用域映射：
- 在 `hermes-wx` 的会话策略 `policy` 中维护 `kb_collections` / `kb_namespaces`（例如：`客户群` → 仅查 `["public", "sales_faq"]`；`filehelper` → 允许查 `["all"]`）。
- 检索前把允许的 `collection` / `workspace` 白名单显式传给 `qmd` / `AnythingLLM` / `LightRAG` 的隔离参数。

### 2.3 微信动态记忆抽取管道（Chat → KB 自动喂料）
开源 RAG 擅长吞文档，但不懂微信数据结构。由 `hermes-wx` 定期做增量提炼后写入开源 KB：
1. 定时从 `:8779` 的 `/api/chats`、`/api/messages` 拉取当天新增对话（或直接读 `wechat-macos-reverse` 汇总库）；
2. 用 Hermes 提炼为结构化 Markdown 记忆文档（如 `memories/contacts/<wxid>.md`、`memories/rooms/<room>.md`），记录**人脉关系、约定时间、待办事项**；
3. 自动触发 `qmd update` 或 `LightRAG /documents/text` 增量建索引。

### 2.4 引用溯源回填（Citations → 审批台）
无论是 `qmd` 还是 `RAGFlow`/`LightRAG` 返回的命中片段与得分，统一标准化存入草稿 `kb_refs`，在 `:9000` 审批台直观高亮来源文件和片段，审核人 1 秒确认 AI 没瞎编。
