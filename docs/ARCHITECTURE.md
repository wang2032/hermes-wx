# Hermes-WX 系统架构设计（基于成熟开源项目二次开发）

## 1. 核心原则：不重复造轮子，聚焦「胶水编排 + 微信风控审批」

`hermes-wx` 不自己从零重写 RAG 向量引擎或 Agent Runtime，而是**基于成熟的开源项目做二次开发与编排集成**：

| 层级 | 采用的开源底座 | 本项目（`hermes-wx`）二次开发职责 |
|---|---|---|
| **微信通道层** | `wechat-macos-reverse`（`:8779` + `wxr mcp`） | 保持不动，提供 macOS 微信 `4.2.x` 实时收包、发送与协议 API |
| **Agent Harness 层** | **`NousResearch/hermes-agent`**（本机已安装 `~/.hermes/`） | 1. 参考官方 `~/.hermes/plugins/weixin` 规范接入或复用 `hermes` Gateway/Session/Cron/MCP<br>2. **重点二开**：微信 3.5s 防抖聚合、会话级 `ignore/draft/auto` 分级风控、人工审批工作流 |
| **知识库（KB）层** | **`tobi/qmd`**（轻量首选）或 **`HKUDS/LightRAG`** / **`RAGFlow`** / **`AnythingLLM`** | 1. 通过统一 KB Adapter（MCP / REST）对接开源知识库<br>2. **重点二开**：按联系人/群做 `namespace` 防串台隔离、微信聊天记忆定时抽取喂给开源 KB |

---

## 2. 总体集成拓扑

```text
  [底层通道] wechat-macos-reverse (:8779 + wxr mcp)
                   │  Webhook POST (HMAC)            ▲  HTTP / MCP 执行动作
                   ▼                                 │
  ┌─────────────────────────────────────────────────────────────────────┐
  │                 hermes-wx（:9000 · 二次开发控制中枢）                │
  │  · Ingress 验签/去重/3.5s防抖 · 策略路由 · 草稿审批箱 · 微信记忆同步 │
  └───────────────┬──────────────────────────────────┬──────────────────┘
                  │ 调用 / 挂载 MCP                  │ 检索 / 增量入库
                  ▼                                  ▼
  ┌─────────────────────────────┐    ┌──────────────────────────────────┐
  │  [开源 Harness] hermes-agent │    │  [开源知识库] qmd / LightRAG /    │
  │  · 多模型 / Fallback / 记忆 │    │              AnythingLLM / RAGFlow│
  │  · Session 持久化 (--resume) │    │  · 向量 + BM25 + 图谱 + PDF解析 │
  │  · Skills / Cron / 外部 MCP │    │  · 原生提供 MCP / HTTP API       │
  └─────────────────────────────┘    └──────────────────────────────────┘
```

---

## 3. 详细子系统二开文档

- **知识库开源选型与二开方案**：[`docs/KNOWLEDGE_BASE.md`](KNOWLEDGE_BASE.md)
- **Hermes Harness 二开与插件化方案**：[`docs/HARNESS.md`](HARNESS.md)
- **分阶段二开排期路线图**：[`docs/ROADMAP.md`](ROADMAP.md)
