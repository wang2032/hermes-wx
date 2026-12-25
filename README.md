# hermes-wx

**基于 Hermes Agent + 本地知识库的微信智能助手中枢（运行在 `:9000`，对接 `wechat-macos-reverse` `:8779`）。**

- **通道解耦**：通过 `POST /wechat-hook`（含 `X-WXR-Signature` HMAC-SHA256 验签）接收 `wxr sendapi (:8779)` 的 `newsync` 实时消息，回调用 `:8779` HTTP API 或挂载 `wxr mcp` 干活。
- **消息防抖聚合**：同一会话连续发来多条消息时，自动在时间窗（默认 `3.5s`）内合并为一轮上下文再触发 Hermes。
- **安全分级风控**：支持会话级策略 `ignore`（静默存档）/ `draft`（默认，生成拟稿进审批箱）/ `auto`（白名单自动回复），自带冷却时间与每小时上限。
- **本地知识库 RAG**：零第三方依赖的 Markdown/TXT/JSON 切片检索，与聊天上下文一起喂给 Hermes。
- **独立管理台 UI**：`http://127.0.0.1:9000/` 提供待审批草稿箱、会话策略管理、知识库文档导入检索与实时事件日志。

---

## 项目设计文档

- **系统总览与双核架构**：[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- **知识库详细设计（静态文档 + 动态记忆 + 命名空间隔离）**：[`docs/KNOWLEDGE_BASE.md`](docs/KNOWLEDGE_BASE.md)
- **Hermes Harness 详细设计（双模式 + 工具挂载 + 审批与主动任务）**：[`docs/HARNESS.md`](docs/HARNESS.md)
- **分阶段开发排期与路线图**：[`docs/ROADMAP.md`](docs/ROADMAP.md)

---

## 快速启动

### 1. 确保微信通道 `:8779` 已启动
在 `../wechat-macos-reverse` 目录确认 `:8779` 在跑（`curl -s http://127.0.0.1:8779/health`）。

### 2. 启动 `hermes-wx`（默认 `:9000`）
```bash
cd /Users/joey/10x_warehome/hermes-wx

# 导入示例知识库（或你自己的资料目录）
./hermes-wx kb ingest ./knowledge

# 启动服务并自动向 :8779 注册 Webhook（默认 secret=123456）
./hermes-wx serve --bind-webhook
```

打开浏览器访问：`http://127.0.0.1:9000/`

### 3. 测试一条模拟或实时 Webhook
```bash
# 方式 A：让 :8779 发一条测试 Webhook 验证连通性与 HMAC 验签
curl -s -X POST http://127.0.0.1:8779/api/webhook/test

# 方式 B：在管理台「审批草稿箱」或用 CLI 查看/批准草稿
./hermes-wx drafts
./hermes-wx approve <draft_id>
```

---

## CLI 常用命令

| 命令 | 说明 |
|---|---|
| `./hermes-wx serve [--port 9000] [--bind-webhook]` | 启动 `:9000` Webhook + 管理台服务 |
| `./hermes-wx kb ingest <路径>` | 导入 `.md`/`.txt`/`.json` 文件或目录到知识库 |
| `./hermes-wx kb search "<关键词>"` | 本地检索知识库命中片段 |
| `./hermes-wx policy set <chat> <ignore\|draft\|auto>` | 设置指定会话的自动化策略 |
| `./hermes-wx drafts` | 查看待审批草稿 |
| `./hermes-wx approve <id>` / `./hermes-wx reject <id>` | 批准发送或拒绝草稿 |
| `./hermes-wx status` | 检查 `:8779` 连通性、Hermes CLI、知识库与队列状态 |
