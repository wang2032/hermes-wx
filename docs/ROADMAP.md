# Hermes-WX 二次开发路线图（基于开源底座）

## 阶段总览

| 阶段 | 聚焦主题 | 依托开源项目 | 核心产出 | 状态 |
|---|---|---|---|---|
| **v0.1 · 中枢骨架** | 通道接入 + 防抖 + 审批闭环 | `wechat-macos-reverse` (`:8779`) + `hermes` CLI | `:9000` 服务、SQLite、BM25 兜底、草稿审批 UI | ✅ 已完成 |
| **v0.2 · 开源 KB 接入 + Hermes 深度桥接** | 替换兜底检索为专业 RAG；打通 Hermes 会话与轨迹 | **`tobi/qmd`**（或 `LightRAG`）+ **`hermes-agent`** | `KBAdapter`（`qmd`/`LightRAG`）+ Namespace 隔离 + `--resume` + `stream-json` 轨迹 | 🚧 下一步 |
| **v0.3 · `filehelper` 指挥中心 + Hermes 平台插件** | 真正帮干活；可选以原生 Plugin 形式融进 Hermes Gateway | **`hermes-agent` Plugin SDK** + **`wxr mcp`** | 主人指令模式、微信端 `批准 #12` 远程审批、`wxr_wechat` Gateway 插件 | 📋 规划中 |
| **v0.4 · 图谱记忆 + 多模态闭环** | 长期人脉/约定图谱 + 看图/听语音 | **`LightRAG`** + `:8779` 媒体解码 | 微信聊天记忆自动入图谱、图片 `--image` 传入 Hermes | 📋 规划中 |

---

## 下一步执行拆解（v0.2 → v0.3）

### 第一步（v0.2）：接入 `qmd`（知识库）+ 升级 `hermes chat` 调用方式
1. **知识库二开（`src/hermes_wx/kb_adapters/`）**
   - 新增 `qmd_adapter.py`：支持把知识目录（如 `knowledge/` 或思源导出的 Markdown）注册为 `qmd collection`，检索时传入策略绑定的 `collection` 白名单实现防串台隔离。
   - 保留现有内置 BM25 作为无 `qmd` 时的零依赖兜底。
2. **Harness 二开（`src/hermes_wx/brain.py`）**
   - 改用 `hermes chat --oneshot --format stream-json --resume <sid>`：记录每个会话的 `hermes_session_id`，解析并展示工具调用过程与 Token 消耗。
   - 为 `hermes` 挂载 `wxr mcp --profile readonly`（对外应答）和 `assistant`（`filehelper` 主人指令）。

### 第二步（v0.3）：封装 `hermes-agent` Gateway Platform 插件（可选深度集成）
1. 参考本机 `~/.hermes/plugins/weixin/adapter.py` 与 `ADDING_A_PLATFORM.md`，编写 `wxr_wechat` 平台适配器：
   - 接入 `:8779` 实时流 / `:9000` 网关，让 `hermes gateway` 与 `hermes cron` 原生支持 `deliver=wxr_wechat`。
2. 打通主人指令流与手机微信端 `批准 #id` / `拒绝 #id` 远程审批。
