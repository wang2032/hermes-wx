const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const state = {
  tab: "drafts",
  status: null,
  drafts: [],
  sources: [],
  kbHits: [],
  policies: [],
  events: [],
};

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2000);
}

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  return await r.json();
}

async function refreshAll() {
  const [st, dr, kb, pol, ev] = await Promise.all([
    api("/api/status"),
    api("/api/drafts?limit=40"),
    api("/api/kb"),
    api("/api/policies"),
    api("/api/events?limit=60"),
  ]);
  state.status = st;
  state.drafts = dr.drafts || [];
  state.sources = kb.sources || [];
  state.policies = pol.policies || [];
  state.events = ev.events || [];

  const wxOk = st.wechat && st.wechat.ok;
  document.getElementById("pill-wx").textContent = wxOk
    ? `:8779 已连 (微信 ${st.wechat.agent?.version || "?"})`
    : `:8779 未连`;
  document.getElementById("pill-brain").textContent =
    `Brain: ${st.backend} (${st.hermes_available ? "Hermes ✓" : "Fallback"}) · 待审 ${st.stats?.pending_drafts ?? 0}`;
  render();
}

function render() {
  const root = document.getElementById("main");
  if (state.tab === "drafts") {
    root.innerHTML = `
      <div class="grid-2">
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
        <div class="card">
          <div class="card-head"><span>模拟来信测试（不发真消息）</span></div>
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
    root.innerHTML = `
      <div class="grid-2">
        <div class="card">
          <div class="card-head"><span>知识库文档 (${state.sources.length})</span></div>
          <div class="card-body">
            <table class="table">
              <thead><tr><th>来源</th><th>切片数</th><th>操作</th></tr></thead>
              <tbody>
                ${state.sources
                  .map(
                    (s) => `
                  <tr>
                    <td style="font-family:var(--mono);font-size:11px">${esc(s.source)}</td>
                    <td>${s.chunks}</td>
                    <td><button class="btn danger sm" data-del-kb="${esc(s.source)}">删除</button></td>
                  </tr>`
                  )
                  .join("") || '<tr><td colspan="3" style="color:var(--dim)">暂无文档</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <div class="card">
            <div class="card-head"><span>导入 Markdown / 文本片段</span></div>
            <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
              <input id="kb-src" class="input" placeholder="文档名称，如 faq.md" value="notes.md">
              <textarea id="kb-txt" class="textarea" placeholder="粘贴业务规则、FAQ、日程说明等文本…"></textarea>
              <button class="btn primary" id="btn-kb-add">写入知识库</button>
            </div>
          </div>
          <div class="card">
            <div class="card-head"><span>检索测试</span></div>
            <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
              <div class="row">
                <input id="kb-q" class="input" placeholder="输入问题关键词…">
                <button class="btn" id="btn-kb-search">检索</button>
              </div>
              ${state.kbHits
                .map(
                  (h) => `
                <div class="draft-box">
                  <div class="meta"><span>${esc(h.title || h.source)}</span><span>score=${h.score}</span></div>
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
        <div class="card">
          <div class="card-head"><span>会话策略列表</span></div>
          <div class="card-body">
            <table class="table">
              <thead><tr><th>会话</th><th>模式</th><th>备注</th><th>操作</th></tr></thead>
              <tbody>
                ${state.policies
                  .map(
                    (p) => `
                  <tr>
                    <td style="font-family:var(--mono)">${esc(p.chat_name || p.chat)}</td>
                    <td><span class="badge">${esc(p.mode)}</span></td>
                    <td>${esc(p.note)}</td>
                    <td><button class="btn danger sm" data-del-pol="${esc(p.chat)}">删除</button></td>
                  </tr>`
                  )
                  .join("") || '<tr><td colspan="4" style="color:var(--dim)">暂无自定义规则（私聊默认 draft，群聊默认 ignore）</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>
        <div class="card">
          <div class="card-head"><span>新增 / 修改会话策略</span></div>
          <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
            <input id="pol-chat" class="input" placeholder="wxid / ...@chatroom / filehelper">
            <select id="pol-mode" class="select">
              <option value="draft">draft（拟稿进审批箱，最安全）</option>
              <option value="auto">auto（白名单全自动回复）</option>
              <option value="ignore">ignore（静默仅记录）</option>
            </select>
            <input id="pol-note" class="input" placeholder="备注（可选）">
            <button class="btn primary" id="btn-pol-save">保存策略</button>
          </div>
        </div>
      </div>`;
    bindPolicies();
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
  document.getElementById("btn-ref-ev")?.addEventListener("click", refreshAll);
}

function bindDrafts() {
  document.getElementById("btn-ref")?.addEventListener("click", refreshAll);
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
    refreshAll();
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
      refreshAll();
    };
  });
  document.querySelectorAll("[data-reject]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/drafts/${btn.dataset.reject}/reject`, { method: "POST" });
      toast("已拒绝");
      refreshAll();
    };
  });
}

function bindKb() {
  document.getElementById("btn-kb-add")?.addEventListener("click", async () => {
    const source = document.getElementById("kb-src").value.trim();
    const text = document.getElementById("kb-txt").value;
    const r = await api("/api/kb/ingest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source, text }),
    });
    toast(r.ok ? `已入库 ${r.chunks} 个切片` : r.error);
    refreshAll();
  });
  document.getElementById("btn-kb-search")?.addEventListener("click", async () => {
    const q = document.getElementById("kb-q").value.trim();
    const r = await api("/api/kb/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q }),
    });
    state.kbHits = r.hits || [];
    render();
  });
  document.querySelectorAll("[data-del-kb]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/kb?source=${encodeURIComponent(btn.dataset.delKb)}`, { method: "DELETE" });
      toast("已删除");
      refreshAll();
    };
  });
}

function bindPolicies() {
  document.getElementById("btn-pol-save")?.addEventListener("click", async () => {
    const chat = document.getElementById("pol-chat").value.trim();
    const mode = document.getElementById("pol-mode").value;
    const note = document.getElementById("pol-note").value.trim();
    const r = await api("/api/policies", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat, mode, note }),
    });
    toast(r.ok ? "策略已保存" : r.error);
    refreshAll();
  });
  document.querySelectorAll("[data-del-pol]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/policies?chat=${encodeURIComponent(btn.dataset.delPol)}`, { method: "DELETE" });
      toast("已删除策略");
      refreshAll();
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
  refreshAll();
};

refreshAll();
setInterval(refreshAll, 10000);
