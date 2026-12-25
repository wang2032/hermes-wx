const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const state = {
  tab: "drafts",
  status: null,
  drafts: [],
  approvals: [],
  sources: [],
  kbDocs: [],
  kbColFilter: "",
  kbSelectedDoc: null,
  kbDocChunks: [],
  kbIngestMode: "text",
  kbHits: [],
  kbSearchMeta: null,
  policies: [],
  sessions: [],
  runs: [],
  events: [],
};

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2200);
}

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  return await r.json();
}

function isUserEditing() {
  const a = document.activeElement;
  if (!a) return false;
  const main = document.getElementById("main");
  return Boolean(main && main.contains(a) && ["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName));
}

function updateStatusPills(st) {
  const wxOk = st.wechat && st.wechat.ok;
  document.getElementById("pill-wx").textContent = wxOk
    ? `:8779 已连 (微信 ${st.wechat.agent?.version || "?"})`
    : `:8779 未连`;
  const kbOk = st.kb_health && st.kb_health.ok;
  document.getElementById("pill-kb").textContent =
    `KB: ${st.kb_health?.backend || st.kb_backend || "local"} (${kbOk ? "✓" : "兜底"}) · ${st.stats?.kb_docs ?? 0}文/${st.stats?.kb_chunks ?? 0}片`;
  document.getElementById("pill-brain").textContent =
    `Brain: ${st.backend} (${st.hermes_available ? "Hermes ✓" : "Fallback"}) · 待审 ${st.stats?.pending_drafts ?? 0}`;
}

async function refreshAll(forceRender = false) {
  const [st, dr, ap, kb, kdocs, pol, sess, runs, ev] = await Promise.all([
    api("/api/status"),
    api("/api/drafts?limit=40"),
    api("/api/approvals?status=pending&limit=20"),
    api("/api/kb"),
    api("/api/kb/docs"),
    api("/api/policies"),
    api("/api/sessions"),
    api("/api/runs?limit=30"),
    api("/api/events?limit=60"),
  ]);
  state.status = st;
  state.drafts = dr.drafts || [];
  state.approvals = ap.approvals || [];
  state.sources = kb.sources || [];
  state.kbDocs = kdocs.documents || [];
  state.policies = pol.policies || [];
  state.sessions = sess.sessions || [];
  state.runs = runs.runs || [];
  state.events = ev.events || [];

  updateStatusPills(st);
  if (forceRender || !isUserEditing()) {
    render();
  }
}

function renderTrace(d) {
  const tr = d.trace || {};
  const parts = [];
  if (tr.kb_backend) parts.push(`kb=${tr.kb_backend}`);
  if (Array.isArray(tr.collections) && tr.collections.length) parts.push(`ns=[${tr.collections.join(",")}]`);
  if (tr.profile) parts.push(`profile=${tr.profile}`);
  if (tr.session_id) parts.push(`sid=${String(tr.session_id).slice(0, 12)}`);
  if (Array.isArray(tr.tool_calls) && tr.tool_calls.length) parts.push(`tools=${tr.tool_calls.length}`);
  if (tr.tokens && tr.tokens.total) parts.push(`tok=${tr.tokens.total}`);
  if (tr.duration_ms) parts.push(`${tr.duration_ms}ms`);
  if (tr.dry) parts.push(`dry`);
  const bar = parts.length ? `<div class="trace-bar">${parts.map((p) => `<span>${esc(p)}</span>`).join("")}</div>` : "";
  const errHtml = tr.error ? `<div class="err-note">降级原因: ${esc(tr.error)}</div>` : "";
  const refs = Array.isArray(d.kb_refs) ? d.kb_refs : [];
  const citeHtml = refs.length
    ? `<div class="cite-list">${refs
        .map(
          (r) =>
            `<div class="cite-item"><strong>[${esc(r.collection || "default")}]</strong> ${esc(r.title || r.source)} (score=${r.score}) — ${esc((r.content || "").slice(0, 100))}</div>`
        )
        .join("")}</div>`
    : "";
  return `${bar}${errHtml}${citeHtml}`;
}

function render() {
  const root = document.getElementById("main");
  if (state.tab === "drafts") {
    const apprCard = state.approvals.length
      ? `<div class="card">
          <div class="card-head"><span>高危动作审批闸门 (${state.approvals.length})</span></div>
          <div class="card-body">
            ${state.approvals
              .map(
                (a) => `
              <div class="draft-box">
                <div class="meta"><span>#A${a.id} · ${esc(a.tool_name)}</span><span>${esc(a.chat || "-")}</span></div>
                <div style="font-size:12px;margin-bottom:6px">${esc(a.reason || "")} <code>${esc(JSON.stringify(a.args || {}))}</code></div>
                <div class="row">
                  <button class="btn primary sm" data-appr-allow="${a.id}">放行</button>
                  <button class="btn danger sm" data-appr-deny="${a.id}">拦截</button>
                </div>
              </div>`
              )
              .join("")}
          </div>
        </div>`
      : "";
    root.innerHTML = `
      <div class="grid-2">
        <div>
        ${apprCard}
        <div class="card">
          <div class="card-head"><span>审批草稿箱 (${state.drafts.length})</span><button class="btn sm" id="btn-ref">刷新</button></div>
          <div class="card-body">
            ${
              state.drafts.length
                ? state.drafts
                    .map(
                      (d) => `
                <div class="draft-box">
                  <div class="meta">
                    <span>#${d.id} · ${esc(d.chat_name || d.chat)} (${esc(d.sender_name || d.chat)})</span>
                    <span>${esc(d.status)} · ${esc(d.backend)}</span>
                  </div>
                  <div class="quote">${esc(d.trigger_text)}</div>
                  <textarea class="textarea" data-draft-text="${d.id}">${esc(d.reply_text)}</textarea>
                  ${renderTrace(d)}
                  <div class="row" style="margin-top:8px">
                    ${
                      d.status === "pending"
                        ? `<button class="btn primary sm" data-approve="${d.id}">批准并发送</button>
                           <button class="btn sm" data-dry="${d.id}">干跑校验</button>
                           <button class="btn danger sm" data-reject="${d.id}">拒绝</button>`
                        : `<span style="color:var(--dim);font-size:11px">已处理 (${esc(d.status)})</span>`
                    }
                  </div>
                </div>`
                    )
                    .join("")
                : '<div style="color:var(--dim)">暂无草稿。可在右侧用「模拟来信测试」立即体验 Hermes + 知识库生成！</div>'
            }
          </div>
        </div>
        </div>
        <div class="card">
          <div class="card-head"><span>模拟来信测试（干跑，不发真消息）</span></div>
          <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
            <input id="sim-chat" class="input" value="filehelper" placeholder="会话 wxid / filehelper">
            <textarea id="sim-text" class="textarea" placeholder="模拟对方发来的消息，例如：你们周六什么时候有空打羽毛球？"></textarea>
            <button class="btn primary" id="btn-sim">触发知识库检索 + 生成草稿</button>
          </div>
        </div>
      </div>`;
    bindDrafts();
    return;
  }

  if (state.tab === "kb") {
    const docs = state.kbDocs.length ? state.kbDocs : state.sources;
    const allCols = [...new Set(docs.map((d) => d.collection || "default"))];
    const shownDocs = state.kbColFilter
      ? docs.filter((d) => (d.collection || "default") === state.kbColFilter)
      : docs;
    const mode = state.kbIngestMode || "text";
    root.innerHTML = `
      <div class="grid-2">
        <div>
          <div class="card">
            <div class="card-head">
              <span>知识库文档 (${shownDocs.length}/${docs.length}) · 引擎: ${esc(state.status?.kb_health?.backend || state.status?.kb_backend || "local")}</span>
              <button class="btn sm" id="btn-kb-reindex">重建索引</button>
            </div>
            <div class="card-body">
              <div class="row" style="margin-bottom:10px">
                <button class="btn sm ${state.kbColFilter === "" ? "primary" : ""}" data-kb-filter="">全部</button>
                ${allCols.map((c) => `<button class="btn sm ${state.kbColFilter === c ? "primary" : ""}" data-kb-filter="${esc(c)}">${esc(c)}</button>`).join("")}
              </div>
              <table class="table">
                <thead><tr><th>命名空间</th><th>类型</th><th>标题 / 来源</th><th>切片/字数</th><th>操作</th></tr></thead>
                <tbody>
                  ${shownDocs
                    .map(
                      (s) => `
                    <tr>
                      <td><span class="badge">${esc(s.collection || "default")}</span></td>
                      <td><code>${esc(s.doc_type || "md")}</code></td>
                      <td>
                        <div style="font-weight:600">${esc(s.title || s.source)}</div>
                        <div style="font-family:var(--mono);font-size:11px;color:var(--dim)">${esc(s.source)}</div>
                      </td>
                      <td style="font-family:var(--mono);font-size:11px">${s.chunk_count ?? s.chunks ?? 0}片 / ${s.char_count ?? 0}字</td>
                      <td class="row">
                        ${(s.id || s.doc_id) ? `<button class="btn sm" data-view-doc="${s.id || s.doc_id}" data-view-title="${esc(s.title || s.source)}">切片</button>` : ""}
                        <button class="btn danger sm" data-del-kb="${esc(s.source)}" data-del-col="${esc(s.collection || "default")}">删除</button>
                      </td>
                    </tr>`
                    )
                    .join("") || '<tr><td colspan="5" style="color:var(--dim)">暂无文档</td></tr>'}
                </tbody>
              </table>
            </div>
          </div>
          ${
            state.kbSelectedDoc
              ? `<div class="card">
                  <div class="card-head">
                    <span>切片预览：${esc(state.kbSelectedDoc.title)} (${state.kbDocChunks.length})</span>
                    <button class="btn sm" id="btn-kb-close-chunks">关闭</button>
                  </div>
                  <div class="card-body">
                    ${state.kbDocChunks
                      .map(
                        (ch) => `
                      <div class="draft-box">
                        <div class="meta"><span>#${ch.chunk_index} · ${esc(ch.heading_path || ch.title)}</span><span>${ch.token_count || 0} tok${ch.has_embedding ? " · vec✓" : ""}</span></div>
                        <div style="white-space:pre-wrap;font-size:12px">${esc(ch.content)}</div>
                      </div>`
                      )
                      .join("") || '<div style="color:var(--dim)">无切片</div>'}
                  </div>
                </div>`
              : ""
          }
        </div>
        <div>
          <div class="card">
            <div class="card-head">
              <span>知识入库与记忆同步</span>
              <div class="row">
                <button class="btn sm ${mode === "text" ? "primary" : ""}" data-kb-mode="text">文本</button>
                <button class="btn sm ${mode === "path" ? "primary" : ""}" data-kb-mode="path">目录/思源</button>
                <button class="btn sm ${mode === "chat" ? "primary" : ""}" data-kb-mode="chat">微信记忆</button>
              </div>
            </div>
            <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
              ${
                mode === "text"
                  ? `<div class="row">
                      <input id="kb-col" class="input" style="flex:1" placeholder="collection (默认 default)" value="default">
                      <input id="kb-src" class="input" style="flex:1.5" placeholder="文档名称，如 faq.md" value="notes.md">
                    </div>
                    <textarea id="kb-txt" class="textarea" placeholder="粘贴业务规则、FAQ、日程说明等文本…"></textarea>
                    <button class="btn primary" id="btn-kb-add">写入知识库</button>`
                  : mode === "path"
                  ? `<input id="kb-path-col" class="input" placeholder="目标 collection（如 public / siyuan）" value="default">
                    <input id="kb-path-val" class="input" placeholder="本地文件或目录路径（如 ./knowledge 或 ~/10x_warehome/SiYuanWorkspace/data）">
                    <button class="btn primary" id="btn-kb-ingest-path">扫描并增量导入 (.md/.txt/.json/.csv/.sy/.pdf)</button>`
                  : `<input id="kb-sync-chat" class="input" placeholder="微信会话 wxid / ...@chatroom / filehelper">
                    <input id="kb-sync-col" class="input" placeholder="写入 collection（默认 memory）" value="memory">
                    <button class="btn primary" id="btn-kb-sync-chat">调用 Hermes 提炼微信聊天记忆并入库</button>`
              }
            </div>
          </div>
          <div class="card">
            <div class="card-head"><span>混合检索调试器${state.kbSearchMeta ? ` (${esc(state.kbSearchMeta.backend)})` : ""}</span></div>
            <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
              <input id="kb-search-cols" class="input" placeholder="限定 collection，逗号分隔（留空查全部）">
              <div class="row">
                <input id="kb-q" class="input" style="flex:1" placeholder="输入问题关键词…">
                <button class="btn" id="btn-kb-search">检索</button>
              </div>
              ${state.kbSearchMeta?.error ? `<div class="err-note">${esc(state.kbSearchMeta.error)}</div>` : ""}
              ${state.kbHits
                .map(
                  (h) => `
                <div class="draft-box">
                  <div class="meta">
                    <span>[${esc(h.collection || "default")}] ${esc(h.heading_path || h.title || h.source)}</span>
                    <span>score=${h.score}${h.bm25_score ? ` · bm25=${h.bm25_score}` : ""}${h.vec_score ? ` · vec=${h.vec_score}` : ""}</span>
                  </div>
                  <div style="white-space:pre-wrap">${esc(h.content)}</div>
                </div>`
                )
                .join("")}
            </div>
          </div>
        </div>
      </div>`;
    bindKb();
    return;
  }

  if (state.tab === "policies") {
    root.innerHTML = `
      <div class="grid-2">
        <div>
          <div class="card">
            <div class="card-head"><span>会话策略与隔离白名单</span></div>
            <div class="card-body">
              <table class="table">
                <thead><tr><th>会话</th><th>模式</th><th>KB 白名单</th><th>Skills / 人设</th><th>Profile</th><th>备注</th><th>操作</th></tr></thead>
                <tbody>
                  ${state.policies
                    .map(
                      (p) => `
                    <tr>
                      <td style="font-family:var(--mono)">${esc(p.chat_name || p.chat)}</td>
                      <td><span class="badge">${esc(p.mode)}</span></td>
                      <td><code>${esc((p.kb_collections || []).join(",") || "不限")}</code></td>
                      <td style="max-width:220px">
                        <div style="font-family:var(--mono);font-size:11px">${esc(p.skills || "默认")}</div>
                        ${p.persona_prompt ? `<div style="font-size:11px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(p.persona_prompt)}">${esc(p.persona_prompt)}</div>` : ""}
                      </td>
                      <td><span class="badge">${esc(p.profile || "readonly")}</span></td>
                      <td>${esc(p.note)}</td>
                      <td style="display:flex;gap:4px">
                        <button class="btn sm" data-edit-pol="${esc(p.chat)}">编辑</button>
                        <button class="btn danger sm" data-del-pol="${esc(p.chat)}">删除</button>
                      </td>
                    </tr>`
                    )
                    .join("") || '<tr><td colspan="7" style="color:var(--dim)">暂无自定义规则（私聊默认 draft，群聊默认 ignore）</td></tr>'}
                </tbody>
              </table>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><span>Hermes 会话映射 (--resume, ${state.sessions.length})</span></div>
            <div class="card-body">
              <table class="table">
                <thead><tr><th>会话</th><th>Hermes Session ID</th><th>后端</th><th>操作</th></tr></thead>
                <tbody>
                  ${state.sessions
                    .map(
                      (s) => `
                    <tr>
                      <td style="font-family:var(--mono)">${esc(s.chat)}</td>
                      <td style="font-family:var(--mono);font-size:11px">${esc(s.hermes_session_id)}</td>
                      <td>${esc(s.backend)}</td>
                      <td><button class="btn danger sm" data-del-sess="${esc(s.chat)}">重置</button></td>
                    </tr>`
                    )
                    .join("") || '<tr><td colspan="4" style="color:var(--dim)">暂无持久化会话</td></tr>'}
                </tbody>
              </table>
            </div>
          </div>
        </div>
        <div class="card">
          <div class="card-head"><span>新增 / 修改会话策略</span></div>
          <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
            <input id="pol-chat" class="input" placeholder="wxid / ...@chatroom / 群@chatroom/成员wxid / filehelper">
            <select id="pol-mode" class="select">
              <option value="draft">draft（拟稿进审批箱，最安全）</option>
              <option value="auto">auto（白名单全自动回复）</option>
              <option value="ignore">ignore（静默仅记录）</option>
            </select>
            <input id="pol-cols" class="input" placeholder="允许检索的 KB collection（逗号分隔，如 memes,social_eq）">
            <input id="pol-skills" class="input" placeholder="专属 Skills（逗号分隔，如 wechat-chat-core,wechat-humor-banter）">
            <textarea id="pol-persona" class="textarea" rows="3" placeholder="专属人设/语气提示词（可选，如：这是死党群，说话随意爱接梗，叫对方外号）"></textarea>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <button class="btn sm" type="button" data-pol-preset="banter">套用：日常接梗群</button>
              <button class="btn sm" type="button" data-pol-preset="social_eq">套用：高情商职场/客户</button>
              <button class="btn sm" type="button" data-pol-preset="clear">清空人设</button>
            </div>
            <select id="pol-profile" class="select">
              <option value="readonly">readonly（只生成回复，禁模型直接外发）</option>
              <option value="assistant">assistant（主人指令模式）</option>
            </select>
            <input id="pol-note" class="input" placeholder="备注（可选）">
            <button class="btn primary" id="btn-pol-save">保存策略</button>
          </div>
          <div class="card-head" style="border-top:1px solid var(--border);margin-top:8px"><span>从聊天记录一键蒸馏专属人设</span></div>
          <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
            <input id="distill-chat" class="input" placeholder="目标会话 wxid / ...@chatroom（默认取上方会话）">
            <div style="display:flex;gap:8px">
              <select id="distill-target" class="select">
                <option value="all">整群氛围与圈内黑话 (all)</option>
                <option value="me">模仿我自己的语气分身 (me)</option>
                <option value="other">学习对方/联系人风格 (other)</option>
              </select>
              <input id="distill-limit" class="input" style="width:90px" value="120" placeholder="条数">
            </div>
            <label style="font-size:12px;color:var(--dim);display:flex;align-items:center;gap:6px">
              <input id="distill-bind" type="checkbox" checked> 蒸馏完成后自动绑定到该会话策略（draft 模式）
            </label>
            <button class="btn" id="btn-distill-run">蒸馏人设与专属 Skill</button>
            <div id="distill-out" style="font-size:12px;color:var(--dim);white-space:pre-wrap"></div>
          </div>
        </div>
      </div>`;
    bindPolicies();
    return;
  }

  if (state.tab === "runs") {
    root.innerHTML = `
      <div class="card">
        <div class="card-head"><span>Hermes 执行轨迹 (${state.runs.length})</span><button class="btn sm" id="btn-ref-runs">刷新</button></div>
        <div class="card-body">
          <table class="table">
            <thead><tr><th>时间</th><th>会话</th><th>草稿</th><th>后端</th><th>Session</th><th>工具调用</th><th>Tokens / 耗时</th><th>状态</th></tr></thead>
            <tbody>
              ${state.runs
                .map(
                  (r) => `
                <tr>
                  <td style="font-family:var(--mono);font-size:11px">${new Date((r.created_at || 0) * 1000).toLocaleTimeString()}</td>
                  <td>${esc(r.chat)}</td>
                  <td>#${r.draft_id}</td>
                  <td><code>${esc(r.backend)}</code></td>
                  <td style="font-family:var(--mono);font-size:11px">${esc((r.session_id || "").slice(0, 12) || "—")}</td>
                  <td>${(r.tool_calls || []).map((t) => `<code>${esc(t.name)}</code>`).join(" ") || "—"}</td>
                  <td style="font-family:var(--mono);font-size:11px">${r.tokens?.total ?? 0} / ${r.duration_ms || 0}ms</td>
                  <td>${r.error ? `<span class="badge warn" title="${esc(r.error)}">fallback</span>` : (r.reply_text === "[NO_REPLY]" ? '<span class="badge">静默跳过</span>' : '<span class="badge ok">ok</span>')}</td>
                </tr>`
                )
                .join("") || '<tr><td colspan="8" style="color:var(--dim)">暂无执行记录</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>`;
    document.getElementById("btn-ref-runs")?.addEventListener("click", () => refreshAll(true));
    return;
  }

  root.innerHTML = `
    <div class="card">
      <div class="card-head"><span>最近入站事件 (${state.events.length})</span><button class="btn sm" id="btn-ref-ev">刷新</button></div>
      <div class="card-body">
        <table class="table">
          <thead><tr><th>时间</th><th>会话</th><th>发送者</th><th>类型</th><th>正文</th><th>动作</th></tr></thead>
          <tbody>
            ${state.events
              .map(
                (e) => `
              <tr>
                <td style="font-family:var(--mono);font-size:11px">${new Date((e.ts || 0) * 1000).toLocaleTimeString()}</td>
                <td>${esc(e.chat_name || e.chat)}</td>
                <td>${esc(e.sender_name || e.sender)}</td>
                <td>${esc(e.kind)}</td>
                <td>${esc((e.text || "").slice(0, 80))}</td>
                <td><code>${esc(e.action)}</code></td>
              </tr>`
              )
              .join("") || '<tr><td colspan="6" style="color:var(--dim)">暂无记录</td></tr>'}
          </tbody>
        </table>
      </div>
    </div>`;
  document.getElementById("btn-ref-ev")?.addEventListener("click", () => refreshAll(true));
}

function bindDrafts() {
  document.getElementById("btn-ref")?.addEventListener("click", () => refreshAll(true));
  document.getElementById("btn-sim")?.addEventListener("click", async () => {
    const chat = document.getElementById("sim-chat").value.trim();
    const text = document.getElementById("sim-text").value.trim();
    if (!text) return toast("请输入模拟消息内容");
    const r = await api("/api/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat, text }),
    });
    toast(r.ok ? "已生成草稿" : r.error);
    refreshAll(true);
  });
  document.querySelectorAll("[data-approve], [data-dry]").forEach((btn) => {
    btn.onclick = async () => {
      const id = btn.dataset.approve || btn.dataset.dry;
      const dry = Boolean(btn.dataset.dry);
      const reply_text = document.querySelector(`[data-draft-text="${id}"]`).value;
      const r = await api(`/api/drafts/${id}/approve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reply_text, dry }),
      });
      toast(r.ok ? (dry ? "干跑校验通过" : "已发送") : r.error || "失败");
      refreshAll(true);
    };
  });
  document.querySelectorAll("[data-reject]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/drafts/${btn.dataset.reject}/reject`, { method: "POST" });
      toast("已拒绝");
      refreshAll(true);
    };
  });
  document.querySelectorAll("[data-appr-allow]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/approvals/${btn.dataset.apprAllow}/approve`, { method: "POST" });
      toast("已放行");
      refreshAll(true);
    };
  });
  document.querySelectorAll("[data-appr-deny]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/approvals/${btn.dataset.apprDeny}/reject`, { method: "POST" });
      toast("已拦截");
      refreshAll(true);
    };
  });
}

function bindKb() {
  document.querySelectorAll("[data-kb-filter]").forEach((btn) => {
    btn.onclick = () => {
      state.kbColFilter = btn.dataset.kbFilter || "";
      render();
    };
  });
  document.querySelectorAll("[data-kb-mode]").forEach((btn) => {
    btn.onclick = () => {
      state.kbIngestMode = btn.dataset.kbMode || "text";
      render();
    };
  });
  document.getElementById("btn-kb-reindex")?.addEventListener("click", async () => {
    const r = await api("/api/kb/reindex", { method: "POST" });
    toast(r.ok ? `已重建 FTS5 (${r.fts_indexed}片)` : "重建失败");
    refreshAll(true);
  });
  document.getElementById("btn-kb-close-chunks")?.addEventListener("click", () => {
    state.kbSelectedDoc = null;
    state.kbDocChunks = [];
    render();
  });
  document.querySelectorAll("[data-view-doc]").forEach((btn) => {
    btn.onclick = async () => {
      const id = btn.dataset.viewDoc;
      const r = await api(`/api/kb/chunks?doc_id=${encodeURIComponent(id)}`);
      state.kbSelectedDoc = { id, title: btn.dataset.viewTitle || `#${id}` };
      state.kbDocChunks = r.chunks || [];
      render();
    };
  });
  document.getElementById("btn-kb-add")?.addEventListener("click", async () => {
    const collection = document.getElementById("kb-col").value.trim() || "default";
    const source = document.getElementById("kb-src").value.trim();
    const text = document.getElementById("kb-txt").value;
    const r = await api("/api/kb/ingest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection, source, text }),
    });
    toast(r.ok ? (r.skipped ? "内容未变化，已跳过" : `已入库 [${r.collection}] ${r.chunks} 个切片`) : r.error);
    refreshAll(true);
  });
  document.getElementById("btn-kb-ingest-path")?.addEventListener("click", async () => {
    const collection = document.getElementById("kb-path-col").value.trim() || "default";
    const path = document.getElementById("kb-path-val").value.trim();
    if (!path) return toast("请输入路径");
    const r = await api("/api/kb/ingest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection, path }),
    });
    toast(r.ok ? `已导入 ${r.files} 文件 / ${r.chunks} 新切片 (跳过 ${r.skipped || 0})` : r.error);
    refreshAll(true);
  });
  document.getElementById("btn-kb-sync-chat")?.addEventListener("click", async () => {
    const chat = document.getElementById("kb-sync-chat").value.trim();
    const collection = document.getElementById("kb-sync-col").value.trim() || "memory";
    if (!chat) return toast("请输入会话 ID");
    const r = await api("/api/kb/sync-chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat, collection }),
    });
    toast(r.ok ? `已提炼 ${r.messages_count} 条消息 -> ${r.chunks} 切片` : r.error);
    refreshAll(true);
  });
  document.getElementById("btn-kb-search")?.addEventListener("click", async () => {
    const q = document.getElementById("kb-q").value.trim();
    const collections = document.getElementById("kb-search-cols").value.trim();
    const r = await api("/api/kb/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q, collections }),
    });
    state.kbHits = r.hits || [];
    state.kbSearchMeta = { backend: r.backend, error: r.error };
    render();
  });
  document.querySelectorAll("[data-del-kb]").forEach((btn) => {
    btn.onclick = async () => {
      const col = btn.dataset.delCol || "";
      await api(`/api/kb?source=${encodeURIComponent(btn.dataset.delKb)}&collection=${encodeURIComponent(col)}`, { method: "DELETE" });
      toast("已删除");
      refreshAll(true);
    };
  });
}

function bindPolicies() {
  document.querySelectorAll("[data-pol-preset]").forEach((btn) => {
    btn.onclick = () => {
      const kind = btn.dataset.polPreset;
      const colsEl = document.getElementById("pol-cols");
      const skillsEl = document.getElementById("pol-skills");
      const personaEl = document.getElementById("pol-persona");
      if (kind === "banter") {
        colsEl.value = "memes";
        skillsEl.value = "wechat-chat-core,wechat-humor-banter";
        if (!personaEl.value.trim()) personaEl.value = "熟人闲聊群：口语短句为主，氛围轻松时适当接梗吐槽，不抢戏。";
      } else if (kind === "social_eq") {
        colsEl.value = "default,social_eq";
        skillsEl.value = "wechat-chat-core,wechat-social-eq";
        if (!personaEl.value.trim()) personaEl.value = "职场/商务/重要关系：语气稳重得体，先接住对方情绪再说明客观边界，不乱承诺。";
      } else {
        colsEl.value = "";
        skillsEl.value = "";
        personaEl.value = "";
      }
    };
  });
  document.querySelectorAll("[data-edit-pol]").forEach((btn) => {
    btn.onclick = () => {
      const p = state.policies.find((x) => x.chat === btn.dataset.editPol);
      if (!p) return;
      document.getElementById("pol-chat").value = p.chat || "";
      document.getElementById("pol-mode").value = p.mode || "draft";
      document.getElementById("pol-cols").value = (p.kb_collections || []).join(",");
      document.getElementById("pol-skills").value = p.skills || "";
      document.getElementById("pol-persona").value = p.persona_prompt || "";
      document.getElementById("pol-profile").value = p.profile || "readonly";
      document.getElementById("pol-note").value = p.note || "";
    };
  });
  document.getElementById("btn-pol-save")?.addEventListener("click", async () => {
    const chat = document.getElementById("pol-chat").value.trim();
    const mode = document.getElementById("pol-mode").value;
    const kb_collections = document.getElementById("pol-cols").value.trim();
    const skills = document.getElementById("pol-skills").value.trim();
    const persona_prompt = document.getElementById("pol-persona").value.trim();
    const profile = document.getElementById("pol-profile").value;
    const note = document.getElementById("pol-note").value.trim();
    const r = await api("/api/policies", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat, mode, kb_collections, skills, persona_prompt, profile, note }),
    });
    toast(r.ok ? "策略已保存" : r.error);
    refreshAll(true);
  });
  document.getElementById("btn-distill-run")?.addEventListener("click", async () => {
    const chat = (document.getElementById("distill-chat").value.trim() || document.getElementById("pol-chat").value.trim());
    const target = document.getElementById("distill-target").value;
    const limit = Number(document.getElementById("distill-limit").value || 120);
    const bind_policy = document.getElementById("distill-bind").checked;
    const outEl = document.getElementById("distill-out");
    if (!chat) {
      toast("请先填写目标会话 wxid 或群ID");
      return;
    }
    outEl.textContent = "正在拉取聊天记录并蒸馏人设...";
    const r = await api("/api/personas/distill", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat, target, limit, bind_policy, bind_mode: "draft" }),
    });
    if (!r.ok) {
      outEl.textContent = `蒸馏失败: ${r.error || "未知错误"}`;
      toast(r.error || "蒸馏失败");
      return;
    }
    outEl.textContent = `完成 (${r.extractor}, 分析 ${r.messages_analyzed} 条)\nSkill: ${r.slug}\nCollection: ${r.collection}\n人设: ${r.persona_prompt}`;
    toast("专属人设蒸馏完成");
    refreshAll(true);
  });
  document.querySelectorAll("[data-del-pol]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/policies?chat=${encodeURIComponent(btn.dataset.delPol)}`, { method: "DELETE" });
      toast("已删除策略");
      refreshAll(true);
    };
  });
  document.querySelectorAll("[data-del-sess]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/sessions?chat=${encodeURIComponent(btn.dataset.delSess)}`, { method: "DELETE" });
      toast("已重置会话上下文");
      refreshAll(true);
    };
  });
}

document.querySelectorAll(".tab").forEach((b) => {
  b.onclick = () => {
    state.tab = b.dataset.tab;
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
    render();
  };
});

document.getElementById("btn-bind").onclick = async () => {
  const r = await api("/api/bind-webhook", { method: "POST" });
  toast(r.ok ? "已向 :8779 注册并测试通过" : "绑定失败（确认 :8779 在跑）");
  refreshAll(true);
};

refreshAll(true);
setInterval(() => refreshAll(false), 10000);
