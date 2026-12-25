# Hermes Harness（智能执行引擎）基于 `hermes-agent` 的二次开发方案

> 核心思路：**直接站在本机已安装的开源 [`NousResearch/hermes-agent`](https://github.com/NousResearch/hermes-agent)（`~/.hermes/`）肩膀上做二次开发**，不重造 Agent 循环、模型路由、Skills、Cron 和 MCP 生态。

---

## 1. 现状盘点：本机 `hermes-agent` 已有现成底座

检查本机 `~/.hermes/` 后，可以直接复用的成熟能力包括：
1. **核心 Agent 循环与多模型路由**：`hermes chat`（支持 `--oneshot`、`--resume <session_id>`、`--format stream-json`、`-t TOOLSETS`、`-s SKILLS`、多 Provider 与 Fallback）。
2. **Gateway 平台插件规范**（见 `~/.hermes/hermes-agent/gateway/platforms/ADDING_A_PLATFORM.md` 与官方示例 `~/.hermes/plugins/weixin/`）：
   - 官方 `weixin` 插件走的是腾讯 `iLink Bot API`（受限于官方 Bot 权限，无法读取个人历史消息、无法直接管理微信好友/群/朋友圈）。
   - 而我们的 `wechat-macos-reverse`（`:8779` + `wxr mcp`）拥有完整的个人微信客户端读写与协议能力——因此存在**两条互补的二开路线**。
3. **内置生态能力**：`hermes cron`（定时任务）、`hermes gateway`、Skills 体系、以及 MCP Client 挂载能力。

---

## 2. 两条基于 `hermes-agent` 的二次开发路线

### 路线 1（当前主线，推荐渐进演进）：`hermes-wx` 中枢编排 + 调用 `hermes` CLI/Gateway
- **架构**：`hermes-wx`（`:9000`）作为独立控制面，负责微信特有的**防抖聚合、限流熔断、`ignore/draft/auto` 分级审批 UI**；推理与干活阶段通过子进程或本地 API 调用 `hermes`。
- **优势**：哪怕只用 `hermes chat --resume --format stream-json`，也能立刻拥有独立的「草稿审批台 UI」和极其严格的微信防封风控，不会因为 `hermes` 升级插件 API 而受损。

### 路线 2（深度融合形态）：开发 `hermes-agent` 的 `wxr-wechat` Gateway Platform Plugin
- **架构**：仿照 `~/.hermes/plugins/weixin/`（实现 `BasePlatformAdapter` + `ctx.register_platform`），写一个安装进 `~/.hermes/plugins/wxr_wechat/` 的 Hermes 官方规范插件：
  - **入站**：在插件内订阅 `:8779` SSE `/api/events?mode=sync`（或收 `:9000` 转发来的防抖后事件），转换为 Hermes 标准 `MessageEvent`；
  - **出站**：覆写 `send()` 直接调 `:8779` `POST /api/send`；
  - **风控复用**：直接复用 `hermes-agent` 自带的 `OwnAccessPolicyMixin`、`MessageDeduplicator` 与 `gateway` 权限审批。
- **优势**：一次接入即可直接用 `hermes gateway`、统一 Session、统一 Cron `deliver=wxr_wechat` 和 Hermes 全部现有 Skills。

---

## 3. 基于 `hermes-agent` 的重点二开模块清单

1. **Per-Chat 会话映射与 `--resume` 持久化**
   - 在 `hermes_wx` SQLite 中新增 `sessions` 表（`chat -> hermes_session_id`），每次调用 `hermes chat --resume <sid> --format stream-json`，保留上下文并解析工具调用轨迹存入 `runs` 表。
2. **双 Profile 工具权限隔离（复用 `wxr mcp`）**
   - **对外回复模式**：只给 Hermes 挂载 `wxr mcp --profile readonly` + 开源 KB MCP（如 `qmd mcp`）。**严禁模型直接调发送工具**，生成的文本统一回流到 `hermes-wx` 决定进 `draft` 审批箱还是 `auto` 发出。
   - **主人指令模式**（`filehelper` / 专属控制群）：挂载 `wxr mcp --profile assistant` + 外部干活工具（日历、文档、脚本、浏览器），让 Hermes 在微信里直接替你查群、整理文档、跨系统干活。
3. **微信端远程审批与快捷指令**
   - 待审批草稿同步推摘要到 `filehelper`（带编号 `#12`）；主人在手机回 `批准 12` / `改 12: 新文案` / `/reset` 即可远程控制 Harness。
4. **高危工具审批闸门（Tool Approval Gate）**
   - 对接 Hermes 工具回调或包装层：凡涉及「群发消息、踢人/建群、发朋友圈、删除本地文件」动作，先挂起写入 `:9000` 审批队列，主人确认后再放行。
5. **非文本消息预处理**
   - 联动 `wechat-macos-reverse` 后续的媒体解码能力，把图片本地路径直接通过 `hermes chat --image <path>` 喂给多模态模型。
