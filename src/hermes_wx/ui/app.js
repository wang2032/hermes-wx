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
  moodOverview: null,
  moodLatest: [],
  moodTimeline: [],
  moodDailySeries: [],
  moodDynamics: null,
  moodSelectedChat: "",
  moodSubTab: "bubbles",
  moodFilter: "all",
  moodSearch: "",
  moodLive: true,
  digestData: null,
  recallResult: null,
  recallQuery: "",
  runSelectedId: 0,
  runFilter: "all",
  runSearch: "",
  eventSelectedId: 0,
  eventFilter: "all",
  eventSearch: "",
  draftFilter: "all",
  draftSearch: "",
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
  const moodChatQ = state.moodSelectedChat ? `&chat=${encodeURIComponent(state.moodSelectedChat)}` : "";
  const [st, dr, ap, kb, kdocs, pol, sess, runs, ev, moods, dig] = await Promise.all([
    api("/api/status"),
    api("/api/drafts?limit=50"),
    api("/api/approvals?status=pending&limit=20"),
    api("/api/kb"),
    api("/api/kb/docs"),
    api("/api/policies"),
    api("/api/sessions"),
    api("/api/runs?limit=60"),
    api("/api/events?limit=120"),
    api(`/api/moods?days=7${moodChatQ}`),
    api("/api/digest?days=3&silent_days=14"),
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
  state.moodOverview = moods.overview || null;
  state.moodLatest = moods.latest || [];
  state.moodTimeline = moods.timeline || [];
  state.moodDailySeries = moods.daily_series || [];
  state.moodDynamics = moods.dynamics || null;
  if (!state.digestData || !state.digestData.extractor || state.digestData.extractor === "deterministic") {
    state.digestData = dig;
  }
  if (!state.moodSelectedChat && moods.selected_chat) {
    state.moodSelectedChat = moods.selected_chat;
  }

  updateStatusPills(st);
  if (forceRender || !isUserEditing()) {
    render();
  }
}

function moodClass(mood) {
  if (!mood) return "mood-calm";
  if (mood.includes("开心") || mood.includes("松弛")) return "mood-happy";
  if (mood.includes("亲近") || mood.includes("热情")) return "mood-warm";
  if (mood.includes("疲惫") || mood.includes("低落")) return "mood-tired";
  if (mood.includes("焦虑") || mood.includes("承压")) return "mood-stress";
  if (mood.includes("烦躁") || mood.includes("冷淡") || mood.includes("敷衍")) return "mood-cold";
  return "mood-calm";
}

function renderMoodChart(series) {
  if (!series || !series.length) {
    return '<div style="color:var(--dim);font-size:12px;padding:18px 0;text-align:center">暂无多日趋势数据（收到消息后自动累积）</div>';
  }
  const W = 420;
  const H = 140;
  const padL = 30;
  const padR = 14;
  const padT = 14;
  const padB = 24;
  const pw = W - padL - padR;
  const ph = H - padT - padB;
  const n = series.length;
  const xAt = (i) => (n === 1 ? padL + pw / 2 : padL + (i / (n - 1)) * pw);
  const yVal = (v) => padT + ((100 - Math.max(-100, Math.min(100, v))) / 200) * ph; // -100..100
  const yPct = (p) => padT + ((100 - Math.max(0, Math.min(100, p))) / 100) * ph; // 0..100

  const valPts = series.map((d, i) => `${xAt(i).toFixed(1)},${yVal(d.avg_valence).toFixed(1)}`).join(" ");
  const strPts = series.map((d, i) => `${xAt(i).toFixed(1)},${yPct(d.avg_stress).toFixed(1)}`).join(" ");
  const midY = yVal(0).toFixed(1);

  const dotsVal = series
    .map((d, i) => `<circle cx="${xAt(i).toFixed(1)}" cy="${yVal(d.avg_valence).toFixed(1)}" r="3.5" fill="#4ade80"><title>${esc(d.day)} 情绪均值: ${d.avg_valence} (${d.count}条)</title></circle>`)
    .join("");
  const dotsStr = series
    .map((d, i) => `<circle cx="${xAt(i).toFixed(1)}" cy="${yPct(d.avg_stress).toFixed(1)}" r="3" fill="#fb923c"><title>${esc(d.day)} 压力均值: ${d.avg_stress}</title></circle>`)
    .join("");
  const xLabels = series
    .map((d, i) => `<text x="${xAt(i).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#9aa5b8" font-size="10" font-family="monospace">${esc(d.day.slice(5))}</text>`)
    .join("");

  return `
    <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">
      <line x1="${padL}" y1="${midY}" x2="${W - padR}" y2="${midY}" stroke="rgba(255,255,255,0.1)" stroke-dasharray="3,3"/>
      <text x="4" y="${padT + 8}" fill="#9aa5b8" font-size="9">+100</text>
      <text x="12" y="${Number(midY) + 3}" fill="#9aa5b8" font-size="9">0</text>
      <text x="4" y="${H - padB}" fill="#9aa5b8" font-size="9">-100</text>
      ${n > 1 ? `<polyline fill="none" stroke="#4ade80" stroke-width="2" points="${valPts}"/>` : ""}
      ${n > 1 ? `<polyline fill="none" stroke="#fb923c" stroke-width="1.8" stroke-dasharray="4,3" points="${strPts}"/>` : ""}
      ${dotsVal}${dotsStr}${xLabels}
    </svg>
    <div style="display:flex;gap:14px;font-size:11px;color:var(--dim);margin-top:4px">
      <span><span style="color:#4ade80">●</span> 情绪均值 (-100~+100)</span>
      <span><span style="color:#fb923c">●</span> 压力指数 (0~100)</span>
    </div>`;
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
    const allDrafts = state.drafts || [];
    const pendCnt = allDrafts.filter((d) => d.status === "pending").length;
    const sentCnt = allDrafts.filter((d) => d.status === "sent" || d.status === "auto_sent").length;
    const autoCnt = allDrafts.filter((d) => d.status === "auto_sent").length;
    const rejCnt = allDrafts.filter((d) => d.status === "rejected").length;
    const apprCnt = (state.approvals || []).length;

    const dKw = (state.draftSearch || "").trim().toLowerCase();
    const filteredDrafts = allDrafts.filter((d) => {
      if (state.draftFilter === "pending" && d.status !== "pending") return false;
      if (state.draftFilter === "sent" && d.status !== "sent" && d.status !== "auto_sent") return false;
      if (state.draftFilter === "rejected" && d.status !== "rejected") return false;
      if (dKw) {
        const hay = `${d.chat_name || ""} ${d.chat || ""} ${d.sender_name || ""} ${d.trigger_text || ""} ${d.reply_text || ""}`.toLowerCase();
        if (!hay.includes(dKw)) return false;
      }
      return true;
    });

    const splitPreview = (txt) =>
      String(txt || "")
        .split(/\n+/)
        .map((x) => x.trim())
        .filter(Boolean)
        .slice(0, 3);

    const statusBadgeHtml = (st) => {
      if (st === "pending") return '<span class="badge">待审批</span>';
      if (st === "auto_sent") return '<span class="badge ok">已自动发送</span>';
      if (st === "sent") return '<span class="badge ok">已批准发送</span>';
      if (st === "rejected") return '<span class="badge dim">已拒绝</span>';
      return `<span class="badge warn">${esc(st)}</span>`;
    };

    const apprCard = apprCnt
      ? `<div class="card" style="flex:0 0 auto;border-color:rgba(234,179,8,0.4)">
          <div class="card-head"><span>高危动作审批闸门 (${apprCnt})</span></div>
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

    const recentHandled = allDrafts.filter((d) => d.status !== "pending").slice(0, 8);

    root.innerHTML = `
      <div class="kpi-grid">
        <div class="kpi-card neon-kpi">
          <div>
            <div class="kpi-label">待人工审批</div>
            <div class="kpi-val" style="color:${pendCnt ? "#38bdf8" : "#4ade80"}">${pendCnt}</div>
            <div class="kpi-sub">高危动作待放行 ${apprCnt} 项</div>
          </div>
        </div>
        <div class="kpi-card neon-kpi">
          <div>
            <div class="kpi-label">累计已发送</div>
            <div class="kpi-val" style="color:#4ade80">${sentCnt}</div>
            <div class="kpi-sub">自动直发 ${autoCnt} · 人工批准 ${sentCnt - autoCnt}</div>
          </div>
        </div>
        <div class="kpi-card neon-kpi">
          <div>
            <div class="kpi-label">已拒绝 / 拦截</div>
            <div class="kpi-val">${rejCnt}</div>
            <div class="kpi-sub">总草稿记录 ${allDrafts.length} 条</div>
          </div>
        </div>
        <div class="kpi-card neon-kpi">
          <div>
            <div class="kpi-label">策略路由与风控</div>
            <div class="kpi-val" style="font-size:15px">${esc(state.status?.defaults?.dm || "draft")} / ${esc(state.status?.defaults?.group || "ignore")}</div>
            <div class="kpi-sub">私聊默认 / 群聊默认 · 防抖 ${state.status?.defaults?.debounce_sec ?? 3.5}s</div>
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-head">
            <span><span class="live-dot"></span>审批草稿箱 (${filteredDrafts.length})</span>
            <div class="row">
              <input id="draft-q" class="input" style="width:140px;padding:4px 8px;font-size:11.5px" placeholder="搜联系人/内容…" value="${esc(state.draftSearch)}">
              <button class="btn sm ${state.draftFilter === "all" ? "primary" : ""}" data-draft-filter="all">全部</button>
              <button class="btn sm ${state.draftFilter === "pending" ? "primary" : ""}" data-draft-filter="pending">待审(${pendCnt})</button>
              <button class="btn sm ${state.draftFilter === "sent" ? "primary" : ""}" data-draft-filter="sent">已发</button>
              <button class="btn sm ${state.draftFilter === "rejected" ? "primary" : ""}" data-draft-filter="rejected">已拒</button>
              <button class="btn sm" id="btn-ref">刷新</button>
            </div>
          </div>
          <div class="card-body">
            ${
              filteredDrafts.length
                ? filteredDrafts
                    .map((d) => {
                      const tr = d.trace || {};
                      const isPend = d.status === "pending";
                      const bubbles = splitPreview(d.reply_text);
                      const timeStr = d.created_at ? new Date(d.created_at * 1000).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "";
                      return `
                <div class="draft-card ${isPend ? "pending" : ""}">
                  <div class="meta">
                    <div class="row" style="gap:6px">
                      <strong style="color:var(--fg);font-size:12.5px">#${d.id} · ${esc(d.chat_name || d.chat)}</strong>
                      ${d.sender_name && d.sender_name !== d.chat_name ? `<span>(${esc(d.sender_name)})</span>` : ""}
                      ${statusBadgeHtml(d.status)}
                    </div>
                    <div class="row" style="gap:6px">
                      ${tr.skills ? `<span class="tag-chip">${esc(tr.skills)}</span>` : ""}
                      <code>${esc(d.backend || "hermes")}</code>
                      <span>${esc(timeStr)}</span>
                    </div>
                  </div>
                  <div class="quote" style="margin-bottom:8px">
                    <span class="dir-pill dir-in" style="margin-right:6px">来信</span>${esc(d.trigger_text)}
                  </div>
                  ${
                    isPend
                      ? `<textarea class="textarea" style="min-height:68px" data-draft-text="${d.id}">${esc(d.reply_text)}</textarea>
                         ${bubbles.length > 1 ? `<div class="bubble-preview"><span>拆条气泡预览：</span>${bubbles.map((b) => `<span class="bubble-chip">${esc(b)}</span>`).join("")}</div>` : ""}`
                      : `<div class="draft-box" style="margin-bottom:6px;padding:8px 10px;border-color:rgba(34,197,94,0.25)"><span class="dir-pill dir-out" style="margin-right:6px">拟回</span>${esc(d.reply_text)}</div>`
                  }
                  ${renderTrace(d)}
                  <div class="row" style="margin-top:8px;justify-content:space-between">
                    <div class="row">
                      ${
                        isPend
                          ? `<button class="btn primary sm" data-approve="${d.id}">批准并发送</button>
                             <button class="btn sm" data-dry="${d.id}">干跑校验</button>
                             <button class="btn danger sm" data-reject="${d.id}">拒绝</button>`
                          : `<span style="color:var(--dim);font-size:11px">状态：${esc(d.status)}</span>`
                      }
                    </div>
                    <button class="btn sm" data-copy-draft="${esc(d.reply_text)}">复制文案</button>
                  </div>
                </div>`;
                    })
                    .join("")
                : '<div style="color:var(--dim);padding:18px;text-align:center">暂无符合条件的草稿。可在右侧用「模拟来信调试台」立即体验！</div>'
            }
          </div>
        </div>

        <div style="display:flex;flex-direction:column;gap:14px;min-height:0">
          ${apprCard}
          <div class="card" style="flex:0 0 auto">
            <div class="card-head">
              <span>模拟来信调试台（干跑不真发）</span>
              <div class="row">
                <button class="btn sm" type="button" data-sim-preset="banter">接梗测试</button>
                <button class="btn sm" type="button" data-sim-preset="eq">高情商测试</button>
                <button class="btn sm" type="button" data-sim-preset="web">联网测试</button>
              </div>
            </div>
            <div class="card-body" style="display:flex;flex-direction:column;gap:8px">
              <input id="sim-chat" class="input" value="filehelper" placeholder="会话 wxid / ...@chatroom / filehelper">
              <textarea id="sim-text" class="textarea" style="min-height:76px" placeholder="模拟对方发来的消息，测试人设、知识库命中与去AI味效果…"></textarea>
              <button class="btn primary" id="btn-sim">触发检索 + 生成草稿</button>
            </div>
          </div>

          <div class="card" style="flex:1;min-height:0;margin-bottom:0;display:flex;flex-direction:column">
            <div class="card-head"><span>最近处理回执 (${recentHandled.length})</span></div>
            <div class="card-body" style="flex:1;min-height:0;overflow-y:auto">
              ${
                recentHandled.length
                  ? recentHandled
                      .map(
                        (h) => `
                  <div class="draft-box" style="padding:8px 10px;margin-bottom:8px">
                    <div class="meta">
                      <span>#${h.id} · ${esc(h.chat_name || h.chat)}</span>
                      ${statusBadgeHtml(h.status)}
                    </div>
                    <div style="font-size:11.5px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">问：${esc(h.trigger_text)}</div>
                    <div style="font-size:11.5px;color:var(--fg);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px">回：${esc(h.reply_text)}</div>
                  </div>`
                      )
                      .join("")
                  : '<div style="color:var(--dim);font-size:12px">暂无已处理的历史草稿回执</div>'
              }
            </div>
          </div>
        </div>
      </div>`;
    bindDrafts();
    return;
  }

  if (state.tab === "moods") {
    const ov = state.moodOverview || { day: "", active_chats: 0, snapshots_today: 0, avg_valence: 0, avg_stress: 0, alert_chats: 0 };
    const kw = (state.moodSearch || "").trim().toLowerCase();
    const cards = (state.moodLatest || []).filter((m) => {
      const effAlert = m.is_alert !== undefined ? m.is_alert : (m.stress >= 50 || m.valence <= -20);
      if (state.moodFilter === "alert" && !effAlert) return false;
      if (kw) {
        const hay = `${m.chat_name || ""} ${m.chat || ""} ${m.sender_name || ""} ${m.mood || ""} ${m.intent || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
    const sel = (state.moodLatest || []).find((m) => m.chat === state.moodSelectedChat) || cards[0] || null;
    const selTitle = sel ? (sel.chat_name || sel.chat) : "未选择会话";
    const dyn = state.moodDynamics || null;
    const dig = state.digestData || { followups: [], drift_alerts: [], active_chats: [], brief_markdown: "" };

    let rightBody = "";
    if (state.moodSubTab === "digest") {
      rightBody = `
        <div class="card">
          <div class="card-head">
            <span>今日社交简报 (${esc(dig.day || "")})</span>
            <button class="btn primary sm" id="btn-digest-llm">AI 生成今日简报</button>
          </div>
          <div class="card-body">
            <div class="quote" style="margin-bottom:10px">${esc(dig.brief_markdown || "暂无今日简报数据")}</div>
            <div style="font-weight:600;font-size:12px;margin:8px 0 6px">待跟进与未回复线索 (${(dig.followups || []).length})</div>
            ${(dig.followups || []).map((f) => `
              <div class="draft-box" style="padding:8px 10px">
                <div class="meta"><span><span class="badge warn">${esc(f.kind)}</span> ${esc(f.chat_name)}</span><span>${f.ts ? new Date(f.ts * 1000).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : ""}</span></div>
                <div style="font-size:12px">${esc(f.text)}</div>
              </div>`).join("") || '<div style="font-size:12px;color:var(--dim)">暂无明显未回复询问</div>'}
            <div style="font-weight:600;font-size:12px;margin:12px 0 6px">久未联系 / 断联预警 (${(dig.drift_alerts || []).length})</div>
            ${(dig.drift_alerts || []).map((d) => `
              <div class="draft-box" style="padding:8px 10px">
                <div class="meta"><span>${esc(d.chat_name)} · 静默 ${d.silent_days} 天</span><span>历史 ${d.total_msgs} 条</span></div>
                <div style="font-size:11.5px;color:var(--dim);margin-bottom:4px">最近：${esc(d.last_text)}</div>
                <div style="font-size:11.5px;color:#22d3ee">建议开场白：${esc(d.icebreaker)}</div>
              </div>`).join("") || '<div style="font-size:12px;color:var(--dim)">近期互动频率良好，暂无断联预警</div>'}
          </div>
        </div>`;
    } else if (state.moodSubTab === "recall") {
      const rr = state.recallResult;
      rightBody = `
        <div class="card">
          <div class="card-head"><span>问一问聊天记忆（模糊回忆）</span></div>
          <div class="card-body">
            <div class="row" style="margin-bottom:10px">
              <input id="recall-q" class="input" style="flex:1" placeholder="例如：谁说过下周出差？ / 谁找我约饭？" value="${esc(state.recallQuery || "")}">
              <button class="btn primary" id="btn-recall-go">回忆检索</button>
            </div>
            ${rr ? `
              <div class="quote" style="margin-bottom:10px">${esc(rr.answer || "")}</div>
              <div style="font-size:11.5px;color:var(--dim);margin-bottom:6px">命中原话证据 (${(rr.hits || []).length})：</div>
              ${(rr.hits || []).slice(0, 12).map((h) => `
                <div class="cite-item">
                  <strong>[${esc(h.ts ? new Date(h.ts * 1000).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "")}] ${esc(h.chat_name || h.chat)} · ${esc(h.mine ? "我" : (h.sender_name || h.sender))}</strong>
                  <div>${esc(h.text)}</div>
                </div>`).join("")}
            ` : '<div style="font-size:12px;color:var(--dim)">输入任何模糊线索（事件、地点、人物、约定），自动搜索全部历史微信对话并给出带时间的答案。</div>'}
          </div>
        </div>`;
    } else {
      const radarEntries = dyn && dyn.radar ? Object.entries(dyn.radar) : [];
      rightBody = `
        <div class="card" style="flex:0 0 auto">
          <div class="card-head">
            <span>每日趋势与互动画像：${esc(selTitle)}</span>
            ${sel ? `<button class="btn primary sm" id="btn-mood-deep" data-deep-chat="${esc(sel.chat)}" data-deep-name="${esc(sel.chat_name || "")}">AI 深度日析</button>` : ""}
          </div>
          <div class="card-body">
            ${renderMoodChart(state.moodDailySeries)}
            ${dyn && dyn.total_msgs ? `
              <div style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line);font-size:11.5px;color:var(--dim);display:flex;gap:12px;flex-wrap:wrap">
                <span>关系阶段：<strong style="color:var(--fg)">${esc(dyn.relationship_stage)}</strong></span>
                <span>近14天 ${dyn.total_msgs} 条（我${dyn.mine_msgs}/彼${dyn.other_msgs}）</span>
                <span>我方发起占比 ${Math.round((dyn.my_init_ratio || 0.5) * 100)}%</span>
                <span>平均回信：彼 ${dyn.avg_other_reply_min}m / 我 ${dyn.avg_my_reply_min}m</span>
              </div>
              <div class="radar-grid">
                ${radarEntries.map(([k, v]) => `
                  <div class="meter-item">
                    <div class="meter-head"><span>${esc(k)}</span><span>${v}</span></div>
                    <div class="meter-track"><div class="meter-fill" style="width:${v}%;background:#60a5fa"></div></div>
                  </div>`).join("")}
              </div>` : ""}
            ${sel && sel.summary ? `<div class="quote" style="margin-top:10px;margin-bottom:0"><strong>当前建议（${esc(sel.source || "realtime")}）：</strong>\n${esc(sel.summary)}</div>` : ""}
          </div>
        </div>

        <div class="card" style="flex:1;min-height:0;margin-bottom:0;display:flex;flex-direction:column">
          <div class="card-head"><span>仿微信气泡对话流（情绪 + 意图直标）</span></div>
          <div class="card-body" style="flex:1;min-height:0;overflow-y:auto">
            <div class="bubble-stream" style="max-height:none">
              ${dyn && dyn.bubbles && dyn.bubbles.length
                ? dyn.bubbles.map((b) => `
                  <div class="bubble-row ${b.mine ? "mine" : "other"}">
                    <div class="bubble-msg">${esc(b.text)}</div>
                    <div class="bubble-meta">
                      <span>${esc(b.ts ? new Date(b.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "")} · ${esc(b.sender)}</span>
                      ${!b.mine && b.mood ? `<span class="mood-badge ${moodClass(b.mood)}" style="padding:1px 6px;font-size:10px">${esc(b.mood)}${b.intent ? " · " + esc(b.intent) : ""}</span>` : ""}
                    </div>
                  </div>`).join("")
                : state.moodTimeline.map((t) => `
                  <div class="bubble-row other">
                    <div class="bubble-msg">${esc(t.sample_text || t.summary)}</div>
                    <div class="bubble-meta">
                      <span>${esc(new Date((t.ts || 0) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }))} · ${esc(t.sender_name || t.chat_name || t.chat)}</span>
                      <span class="mood-badge ${moodClass(t.mood)}" style="padding:1px 6px;font-size:10px">${esc(t.mood)}${t.intent ? " · " + esc(t.intent) : ""}</span>
                    </div>
                  </div>`).join("") || '<div style="color:var(--dim)">暂无对话流记录</div>'}
            </div>
          </div>
        </div>`;
    }

    root.innerHTML = `
      <div class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label">今日活跃观察对象</div>
          <div class="kpi-val">${ov.active_chats ?? 0}</div>
          <div class="kpi-sub">日期 ${esc(ov.day || "今日")}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">待跟进 / 断联提醒</div>
          <div class="kpi-val">${(dig.followups || []).length} / <span style="color:${(dig.drift_alerts || []).length ? "#facc15" : "#4ade80"}">${(dig.drift_alerts || []).length}</span></div>
          <div class="kpi-sub">未回复线索 / 静默≥14天</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">今日全局情绪均值</div>
          <div class="kpi-val" style="color:${(ov.avg_valence ?? 0) >= 15 ? "#4ade80" : ((ov.avg_valence ?? 0) <= -15 ? "#f87171" : "#60a5fa")}">${(ov.avg_valence ?? 0) > 0 ? "+" : ""}${ov.avg_valence ?? 0}</div>
          <div class="kpi-sub">平均压力指数 ${ov.avg_stress ?? 0}/100</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">承压 / 低落预警（含衰减）</div>
          <div class="kpi-val" style="color:${(ov.alert_chats ?? 0) > 0 ? "#fb923c" : "#4ade80"}">${ov.alert_chats ?? 0}</div>
          <div class="kpi-sub">12小时半衰期动态平滑</div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-head">
            <span>${state.moodLive ? '<span class="live-dot"></span>实时心情与意图雷达' : '心情与意图雷达'} (${cards.length})</span>
            <div class="row">
              <input id="mood-q" class="input" style="width:140px;padding:4px 8px;font-size:11.5px" placeholder="搜联系人/情绪/意图…" value="${esc(state.moodSearch)}">
              <button class="btn sm ${state.moodFilter === "all" ? "primary" : ""}" data-mood-filter="all">全部</button>
              <button class="btn sm ${state.moodFilter === "alert" ? "primary" : ""}" data-mood-filter="alert">仅预警</button>
              <button class="btn sm" id="btn-mood-scan">同步历史</button>
              <button class="btn sm" id="btn-mood-live">${state.moodLive ? "暂停轮询" : "开启实时"}</button>
            </div>
          </div>
          <div class="card-body">
            <div class="mood-grid">
              ${cards
                .map((m) => {
                  const isSel = sel && m.chat === sel.chat;
                  const effVal = m.effective_valence !== undefined ? m.effective_valence : m.valence;
                  const effStr = m.effective_stress !== undefined ? m.effective_stress : m.stress;
                  const isAlert = m.is_alert !== undefined ? m.is_alert : (effStr >= 50 || effVal <= -20);
                  const valPct = Math.round(((effVal + 100) / 200) * 100);
                  const valColor = effVal >= 20 ? "#4ade80" : (effVal <= -20 ? "#f87171" : "#60a5fa");
                  const tStr = m.ts ? new Date(m.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
                  return `
                  <div class="mood-card ${isSel ? "selected" : ""} ${isAlert ? "alert" : ""}" data-mood-chat="${esc(m.chat)}">
                    <div class="row" style="justify-content:space-between;margin-bottom:4px">
                      <strong style="font-size:13px">${esc(m.chat_name || m.chat)}</strong>
                      <span class="mood-badge ${moodClass(m.mood)}">${esc(m.mood)}${m.intent ? ` · ${esc(m.intent)}` : ""}</span>
                    </div>
                    <div style="font-size:11px;color:var(--dim);display:flex;justify-content:space-between">
                      <span>${esc(m.sender_name || (m.chat.endsWith("@chatroom") ? "群聊动态" : "私聊"))}</span>
                      <span style="font-family:var(--mono)">${esc(tStr)} · 今日${m.today_count ?? 0}条</span>
                    </div>
                    <div class="meter-grid">
                      <div class="meter-item">
                        <div class="meter-head"><span>情绪(衰减)</span><span>${effVal > 0 ? "+" : ""}${effVal}</span></div>
                        <div class="meter-track"><div class="meter-fill" style="width:${valPct}%;background:${valColor}"></div></div>
                      </div>
                      <div class="meter-item">
                        <div class="meter-head"><span>压力</span><span>${effStr}</span></div>
                        <div class="meter-track"><div class="meter-fill" style="width:${effStr}%;background:${effStr >= 50 ? "#fb923c" : "#60a5fa"}"></div></div>
                      </div>
                      <div class="meter-item">
                        <div class="meter-head"><span>精力</span><span>${m.energy}</span></div>
                        <div class="meter-track"><div class="meter-fill" style="width:${m.energy}%;background:#a78bfa"></div></div>
                      </div>
                      <div class="meter-item">
                        <div class="meter-head"><span>亲近</span><span>${m.warmth}</span></div>
                        <div class="meter-track"><div class="meter-fill" style="width:${m.warmth}%;background:#22d3ee"></div></div>
                      </div>
                    </div>
                    ${m.sample_text ? `<div style="font-size:11.5px;color:var(--fg);opacity:.85;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:4px">“${esc(m.sample_text)}”</div>` : ""}
                    <div style="margin-top:4px">${(m.signals || []).map((s) => `<span class="tag-chip">${esc(s)}</span>`).join("")}</div>
                    ${m.summary ? `<div style="font-size:11px;color:var(--dim);margin-top:6px;line-height:1.4">${esc(m.summary)}</div>` : ""}
                  </div>`;
                })
                .join("") || '<div style="color:var(--dim);padding:16px">暂无情绪快照。收到新微信消息后会自动实时更新，或点击右上角「同步历史」。</div>'}
            </div>
          </div>
        </div>

        <div style="display:flex;flex-direction:column;min-height:0">
          <div class="card" style="flex:0 0 auto;margin-bottom:10px">
            <div class="card-head" style="padding:8px 12px">
              <div class="subtabs">
                <button class="btn sm ${state.moodSubTab === "bubbles" ? "primary" : ""}" data-mood-sub="bubbles">气泡流与画像</button>
                <button class="btn sm ${state.moodSubTab === "digest" ? "primary" : ""}" data-mood-sub="digest">今日简报 / 跟进</button>
                <button class="btn sm ${state.moodSubTab === "recall" ? "primary" : ""}" data-mood-sub="recall">模糊回忆搜索</button>
              </div>
            </div>
          </div>
          ${rightBody}
        </div>
      </div>`;
    bindMoods();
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

  const highlightJson = (obj) => {
    let raw = typeof obj === "string" ? obj : JSON.stringify(obj ?? {}, null, 2);
    if (typeof obj === "string") {
      try {
        raw = JSON.stringify(JSON.parse(obj), null, 2);
      } catch {}
    }
    return esc(raw)
      .replace(/^(\s*)&quot;([^&]+)&quot;:/gm, '$1<span class="jk">"$2"</span>:')
      .replace(/:\s*&quot;([\s\S]*?)&quot;(?=,|\n|$)/g, ': <span class="js">"$1"</span>')
      .replace(/:\s*(-?\d+(?:\.\d+)?)(?=,|\n|$)/g, ': <span class="jn">$1</span>')
      .replace(/:\s*(true|false|null)(?=,|\n|$)/g, ': <span class="jb">$1</span>');
  };

  if (state.tab === "runs") {
    const allRuns = state.runs || [];
    const okCount = allRuns.filter((r) => !r.error && r.reply_text !== "[NO_REPLY]").length;
    const silentCount = allRuns.filter((r) => !r.error && r.reply_text === "[NO_REPLY]").length;
    const errCount = allRuns.filter((r) => Boolean(r.error)).length;
    const avgMs = allRuns.length ? Math.round(allRuns.reduce((s, r) => s + Number(r.duration_ms || 0), 0) / allRuns.length) : 0;
    const sortedMs = allRuns.map((r) => Number(r.duration_ms || 0)).sort((a, b) => a - b);
    const p95Ms = sortedMs.length ? sortedMs[Math.min(sortedMs.length - 1, Math.floor(sortedMs.length * 0.95))] : 0;
    const totInTok = allRuns.reduce((s, r) => s + Number(r.tokens?.input || 0), 0);
    const totOutTok = allRuns.reduce((s, r) => s + Number(r.tokens?.output || 0), 0);
    const totTok = allRuns.reduce((s, r) => s + Number(r.tokens?.total || 0), 0);
    const maxMs = Math.max(100, ...allRuns.map((r) => Number(r.duration_ms || 0)));
    const okPct = allRuns.length ? Math.round((okCount / allRuns.length) * 100) : 0;
    const ringCircum = 2 * Math.PI * 17;
    const ringDash = ((okPct / 100) * ringCircum).toFixed(1);

    // Build mini sparkline of recent durations
    const sparkRuns = allRuns.slice(0, 20).reverse();
    const sparkPts = sparkRuns.length
      ? sparkRuns
          .map((r, i) => {
            const x = sparkRuns.length === 1 ? 35 : (i / (sparkRuns.length - 1)) * 70;
            const y = 26 - (Number(r.duration_ms || 0) / maxMs) * 22;
            return `${x.toFixed(1)},${y.toFixed(1)}`;
          })
          .join(" ")
      : "0,24 70,24";

    const kw = (state.runSearch || "").trim().toLowerCase();
    const filteredRuns = allRuns.filter((r) => {
      if (state.runFilter === "ok" && (r.error || r.reply_text === "[NO_REPLY]")) return false;
      if (state.runFilter === "silent" && (r.error || r.reply_text !== "[NO_REPLY]")) return false;
      if (state.runFilter === "err" && !r.error) return false;
      if (kw) {
        const hay = `${r.chat || ""} ${r.backend || ""} ${r.trigger_text || ""} ${r.reply_text || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
    const selRun = filteredRuns.find((r) => r.id === state.runSelectedId) || filteredRuns[0] || null;
    const linkedDraft = selRun && selRun.draft_id ? (state.drafts || []).find((d) => d.id === selRun.draft_id) : null;
    const chatNameMap = Object.fromEntries((state.policies || []).map((p) => [p.chat, p.chat_name]).filter(([, n]) => n));
    const selName = selRun ? (linkedDraft?.chat_name || chatNameMap[selRun.chat] || selRun.chat) : "";
    const inTokPct = totTok > 0 ? Math.min(100, Math.round((totInTok / totTok) * 100)) : 70;

    // Build 5-step pipeline visualization for selected run
    const pipeHtml = selRun
      ? (() => {
          const isErr = Boolean(selRun.error);
          const isSilent = !isErr && selRun.reply_text === "[NO_REPLY]";
          const tcnt = (selRun.tool_calls || []).length;
          const kbNs = linkedDraft?.trace?.collections?.length ? linkedDraft.trace.collections.join(",") : "default";
          const skName = linkedDraft?.trace?.skills ? linkedDraft.trace.skills.split(",")[0] : "core";
          const finalState = isErr ? "warn" : (isSilent ? "dim" : "ok");
          const finalLabel = isErr ? "Fallback" : (isSilent ? "静默拦截" : (linkedDraft?.status === "auto_sent" ? "自动发出" : "入草稿箱"));
          return `
            <div class="pipeline-strip">
              <div class="pipe-node ok">
                <div class="pipe-title">1. 防抖聚合</div>
                <div class="pipe-sub">${esc(selName.slice(0, 10))}</div>
              </div>
              <div class="pipe-arrow"></div>
              <div class="pipe-node active">
                <div class="pipe-title">2. 策略人设</div>
                <div class="pipe-sub">${esc(skName)}</div>
              </div>
              <div class="pipe-arrow"></div>
              <div class="pipe-node active">
                <div class="pipe-title">3. KB 检索</div>
                <div class="pipe-sub">${esc(kbNs)}</div>
              </div>
              <div class="pipe-arrow"></div>
              <div class="pipe-node ${isErr ? "warn" : "active"}">
                <div class="pipe-title">4. Hermes 推理</div>
                <div class="pipe-sub">${tcnt} tools · ${selRun.duration_ms || 0}ms</div>
              </div>
              <div class="pipe-arrow"></div>
              <div class="pipe-node ${finalState}">
                <div class="pipe-title">5. 出站裁决</div>
                <div class="pipe-sub">${esc(finalLabel)}</div>
              </div>
            </div>`;
        })()
      : "";

    root.innerHTML = `
      <div class="kpi-grid">
        <div class="kpi-card neon-kpi">
          <div>
            <div class="kpi-label">总执行次数</div>
            <div class="kpi-val">${allRuns.length}</div>
            <div class="kpi-sub">正常 ${okCount} · 静默 ${silentCount} · 异常 ${errCount}</div>
          </div>
          <svg width="74" height="30" viewBox="0 0 74 30">
            <polyline fill="none" stroke="#38bdf8" stroke-width="2" points="${sparkPts}"/>
          </svg>
        </div>
        <div class="kpi-card neon-kpi">
          <div>
            <div class="kpi-label">有效应答占比</div>
            <div class="kpi-val">${okPct}%</div>
            <div class="kpi-sub">智能静默省流 ${silentCount} 次</div>
          </div>
          <svg class="kpi-ring" viewBox="0 0 44 44">
            <circle cx="22" cy="22" r="17" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="4"/>
            <circle cx="22" cy="22" r="17" fill="none" stroke="#22c55e" stroke-width="4" stroke-linecap="round"
              stroke-dasharray="${ringDash} ${ringCircum.toFixed(1)}" transform="rotate(-90 22 22)"/>
          </svg>
        </div>
        <div class="kpi-card neon-kpi">
          <div style="width:100%">
            <div class="kpi-label">推理耗时 (Avg / P95)</div>
            <div class="kpi-val">${avgMs}<span style="font-size:12px;color:var(--dim)">ms</span> <span style="font-size:12px;color:#38bdf8">/ ${p95Ms}ms</span></div>
            <div class="kpi-sub">含工具调用与会话恢复耗时</div>
          </div>
        </div>
        <div class="kpi-card neon-kpi">
          <div style="width:100%">
            <div class="kpi-label">Token 遥测 (In / Out)</div>
            <div class="kpi-val">${totTok.toLocaleString()}</div>
            <div class="meter-track" style="margin:5px 0 3px;height:6px">
              <div style="display:flex;height:100%">
                <div style="width:${inTokPct}%;background:#38bdf8"></div>
                <div style="width:${100 - inTokPct}%;background:#a855f7"></div>
              </div>
            </div>
            <div class="kpi-sub">In ${totInTok.toLocaleString()} · Out ${totOutTok.toLocaleString()}</div>
          </div>
        </div>
      </div>

      <div class="split-trace">
        <div class="card">
          <div class="card-head">
            <span><span class="live-dot"></span>Hermes 执行遥测链路 (${filteredRuns.length})</span>
            <div class="row">
              <input id="run-q" class="input" style="width:140px;padding:4px 8px;font-size:11.5px" placeholder="搜会话/文本/模型…" value="${esc(state.runSearch)}">
              <button class="btn sm ${state.runFilter === "all" ? "primary" : ""}" data-run-filter="all">全部</button>
              <button class="btn sm ${state.runFilter === "ok" ? "primary" : ""}" data-run-filter="ok">已回复</button>
              <button class="btn sm ${state.runFilter === "silent" ? "primary" : ""}" data-run-filter="silent">静默</button>
              <button class="btn sm ${state.runFilter === "err" ? "primary" : ""}" data-run-filter="err">异常</button>
              <button class="btn sm" id="btn-ref-runs">刷新</button>
            </div>
          </div>
          <div class="card-body">
            <div class="trace-list">
              ${filteredRuns
                .map((r) => {
                  const isSel = selRun && selRun.id === r.id;
                  const dotCls = r.error ? "dot-warn" : (r.reply_text === "[NO_REPLY]" ? "dot-dim" : "dot-ok");
                  const statusBadge = r.error
                    ? '<span class="badge warn">fallback</span>'
                    : (r.reply_text === "[NO_REPLY]" ? '<span class="badge dim">NO_REPLY</span>' : '<span class="badge ok">OK</span>');
                  const msPct = Math.max(6, Math.min(100, Math.round((Number(r.duration_ms || 0) / maxMs) * 100)));
                  const rd = r.draft_id ? (state.drafts || []).find((d) => d.id === r.draft_id) : null;
                  const cname = rd?.chat_name || chatNameMap[r.chat] || r.chat;
                  return `
                  <div class="trace-row ${isSel ? "selected" : ""}" data-run-id="${r.id}">
                    <div class="row" style="justify-content:space-between;margin-bottom:4px">
                      <div class="row" style="gap:6px">
                        <span class="status-dot ${dotCls}"></span>
                        <strong style="font-size:12.5px">${esc(cname)}</strong>
                        ${r.draft_id ? `<span class="badge">#${r.draft_id}</span>` : ""}
                        <code>${esc(r.backend || "hermes")}</code>
                      </div>
                      <div class="row" style="gap:6px">
                        <span style="font-family:var(--mono);font-size:11px;color:#38bdf8">${r.duration_ms || 0}ms</span>
                        <span style="font-family:var(--mono);font-size:11px;color:var(--dim)">${r.tokens?.total ?? 0} tok</span>
                        ${statusBadge}
                      </div>
                    </div>
                    <div style="font-size:11.5px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
                      问: ${esc((r.trigger_text || "").replace(/\s+/g, " "))}
                    </div>
                    <div style="display:flex;align-items:center;gap:8px;margin-top:6px">
                      <div class="meter-track" style="flex:1"><div class="meter-fill" style="width:${msPct}%;background:${r.error ? "#eab308" : "linear-gradient(90deg,#06b6d4,#3b82f6)"}"></div></div>
                      <span style="font-family:var(--mono);font-size:10.5px;color:var(--dim)">${new Date((r.created_at || 0) * 1000).toLocaleTimeString()} · ${(r.tool_calls || []).length} tools</span>
                    </div>
                  </div>`;
                })
                .join("") || '<div style="color:var(--dim);padding:16px">暂无匹配的执行轨迹</div>'}
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <span>全链路追踪检视器 ${selRun ? `#R${selRun.id}` : ""}</span>
            <div class="row">
              ${selRun && selRun.session_id ? `<span class="badge" style="font-family:var(--mono)">sid: ${esc(selRun.session_id.slice(0, 14))}</span>` : ""}
              ${selRun ? `<button class="btn sm" id="btn-copy-run">复制 Trace</button>` : ""}
            </div>
          </div>
          <div class="card-body">
            ${selRun ? `
              ${pipeHtml}
              <div class="step-flow">
                <div class="step-node">
                  <div class="step-node-head"><span>1. 入站触发 (Trigger)</span><span>${esc(new Date((selRun.created_at || 0) * 1000).toLocaleString())}</span></div>
                  <div style="white-space:pre-wrap;font-size:12px">${esc(selRun.trigger_text || "（空）")}</div>
                </div>

                ${linkedDraft ? `
                <div class="step-node">
                  <div class="step-node-head"><span>2. 人设与知识库上下文</span><span>profile=${esc(linkedDraft.trace?.profile || "readonly")}</span></div>
                  <div style="font-size:11.5px;color:var(--dim);display:flex;gap:6px;flex-wrap:wrap">
                    ${linkedDraft.trace?.skills ? `<span class="tag-chip">Skills: ${esc(linkedDraft.trace.skills)}</span>` : ""}
                    ${linkedDraft.trace?.collections?.length ? `<span class="tag-chip">KB: ${esc(linkedDraft.trace.collections.join(","))}</span>` : ""}
                    ${linkedDraft.trace?.kb_backend ? `<span class="tag-chip">Backend: ${esc(linkedDraft.trace.kb_backend)}</span>` : ""}
                  </div>
                  ${linkedDraft.trace?.persona_prompt ? `<div style="font-size:11.5px;color:#22d3ee;margin-top:5px">人设：${esc(linkedDraft.trace.persona_prompt)}</div>` : ""}
                </div>` : ""}

                <div class="step-node">
                  <div class="step-node-head"><span>${linkedDraft ? "3" : "2"}. 工具耗时瀑布 (${(selRun.tool_calls || []).length})</span><span>总计 ${selRun.duration_ms || 0} ms</span></div>
                  ${(selRun.tool_calls || []).length
                    ? (selRun.tool_calls || []).map((t, idx) => {
                        const dur = Number(t.duration_ms || 0);
                        const wPct = Math.max(8, Math.min(100, Math.round((dur / Math.max(1, Number(selRun.duration_ms || 1))) * 100)));
                        return `
                      <div style="margin-top:${idx ? 10 : 2}px;border-top:${idx ? "1px solid var(--line)" : "0"};padding-top:${idx ? 8 : 0}px">
                        <div class="row" style="justify-content:space-between">
                          <div class="row" style="gap:6px">
                            <span class="status-dot ${t.is_error ? "dot-err" : "dot-ok"}"></span>
                            <code>${esc(t.name)}</code>
                          </div>
                          <span style="font-family:var(--mono);font-size:10.5px;color:${t.is_error ? "#f87171" : "#38bdf8"}">${dur}ms · ${t.is_error ? "ERR" : "OK"}</span>
                        </div>
                        <div class="waterfall-bar-wrap"><div class="waterfall-bar ${t.is_error ? "err" : ""}" style="width:${wPct}%"></div></div>
                        <div class="code-box json-hl">${highlightJson({ input: t.input || {}, output: String(t.output || "").slice(0, 400) })}</div>
                      </div>`;
                      }).join("")
                    : '<div style="font-size:11.5px;color:var(--dim)">纯对话推理，未触发外部工具调用</div>'}
                </div>

                <div class="step-node">
                  <div class="step-node-head">
                    <span>${linkedDraft ? "4" : "3"}. 最终生成输出</span>
                    <span>in=${selRun.tokens?.input ?? 0} · out=${selRun.tokens?.output ?? 0} · total=${selRun.tokens?.total ?? 0}</span>
                  </div>
                  <div class="quote" style="margin-bottom:0">${esc(selRun.reply_text || "")}</div>
                </div>

                ${selRun.error ? `
                <div class="err-note">
                  <strong>异常 / 降级详情：</strong>
                  <div style="margin-top:4px;font-family:var(--mono);white-space:pre-wrap">${esc(selRun.error)}</div>
                </div>` : ""}
              </div>` : '<div style="color:var(--dim)">点击左侧任意一条执行记录查看拓扑流与工具瀑布。</div>'}
          </div>
        </div>
      </div>`;
    bindRuns(selRun);
    return;
  }

  // Events tab (消息轨迹)
  const cleanEvText = (raw) => {
    const s = String(raw || "").trim();
    if (!s) return "";
    if (/^\s*<(?:sysmsg|revokemsg)\b/i.test(s) || s.slice(0, 80).includes("<sysmsg")) return "[系统通知/拍一拍]";
    if (s.startsWith("<?xml") || s.startsWith("<msg")) {
      if (s.includes("<emoji") && !s.includes("<appmsg")) return "[表情包]";
      if (s.includes("<img")) return "[图片]";
      const m = s.match(/<title>(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?<\/title>/i);
      if (m && m[1]) return `[引用/卡片] ${m[1].replace(/\s+/g, " ").trim()}`;
      return "[富媒体XML]";
    }
    return s;
  };
  const evActionBadge = (act) => {
    const a = String(act || "");
    if (a === "enqueue:auto") return "ok";
    if (a === "enqueue:draft") return "";
    if (a.startsWith("remote-cmd")) return "purple";
    if (a === "webhook-test") return "warn";
    return "dim";
  };

  const allEvs = state.events || [];
  const dmCnt = allEvs.filter((e) => !String(e.chat || "").endsWith("@chatroom")).length;
  const grpCnt = allEvs.length - dmCnt;
  const triggeredCnt = allEvs.filter((e) => String(e.action || "").startsWith("enqueue:draft") || String(e.action || "").startsWith("enqueue:auto") || String(e.action || "").startsWith("remote-cmd")).length;
  const evKw = (state.eventSearch || "").trim().toLowerCase();
  const filteredEvs = allEvs.filter((e) => {
    const isGrp = String(e.chat || "").endsWith("@chatroom");
    const act = String(e.action || "");
    if (state.eventFilter === "dm" && isGrp) return false;
    if (state.eventFilter === "group" && !isGrp) return false;
    if (state.eventFilter === "active" && !(act === "enqueue:draft" || act === "enqueue:auto" || act.startsWith("remote-cmd"))) return false;
    if (state.eventFilter === "ignored" && (act === "enqueue:draft" || act === "enqueue:auto")) return false;
    if (evKw) {
      const hay = `${e.chat_name || ""} ${e.chat || ""} ${e.sender_name || ""} ${e.sender || ""} ${cleanEvText(e.text)} ${act}`.toLowerCase();
      if (!hay.includes(evKw)) return false;
    }
    return true;
  });
  const selEv = filteredEvs.find((e) => e.id === state.eventSelectedId) || filteredEvs[0] || null;

  // Build traffic waveform bars (16 buckets across events span)
  const evTsList = allEvs.map((e) => Number(e.ts || 0)).filter((t) => t > 0);
  const minEvTs = evTsList.length ? Math.min(...evTsList) : 0;
  const maxEvTs = evTsList.length ? Math.max(...evTsList) : 1;
  const buckets = new Array(16).fill(0);
  if (evTsList.length) {
    const span = Math.max(60, maxEvTs - minEvTs);
    evTsList.forEach((t) => {
      const bi = Math.min(15, Math.floor(((t - minEvTs) / span) * 16));
      buckets[bi] += 1;
    });
  }
  const maxB = Math.max(1, ...buckets);
  const waveBars = buckets
    .map((v, i) => {
      const h = Math.max(3, Math.round((v / maxB) * 26));
      const x = i * 5;
      return `<rect x="${x}" y="${28 - h}" width="3.5" height="${h}" rx="1.5" fill="${v > maxB * 0.6 ? "#38bdf8" : "#3b82f6"}" opacity="${v ? 0.9 : 0.2}"/>`;
    })
    .join("");

  // Top active chats heat bars
  const chatHeatMap = {};
  allEvs.forEach((e) => {
    const k = e.chat_name || e.chat || "?";
    chatHeatMap[k] = (chatHeatMap[k] || 0) + 1;
  });
  const topHeat = Object.entries(chatHeatMap).sort((a, b) => b[1] - a[1]).slice(0, 4);
  const maxHeat = Math.max(1, ...(topHeat.map((x) => x[1])));

  // Packet pipeline state for selected event
  const evPipeHtml = selEv
    ? (() => {
        const act = String(selEv.action || "");
        const passedGate = !act.includes("ignore-official") && !act.includes("ignore-system") && !act.includes("ignore-mine");
        const triggeredAi = act === "enqueue:draft" || act === "enqueue:auto" || act.startsWith("remote-cmd");
        return `
          <div class="pipeline-strip">
            <div class="pipe-node ok">
              <div class="pipe-title">1. :8779 捕获</div>
              <div class="pipe-sub">newsync</div>
            </div>
            <div class="pipe-arrow"></div>
            <div class="pipe-node ok">
              <div class="pipe-title">2. HMAC 验签</div>
              <div class="pipe-sub">去重通过</div>
            </div>
            <div class="pipe-arrow"></div>
            <div class="pipe-node ${passedGate ? "active" : "dim"}">
              <div class="pipe-title">3. 策略闸门</div>
              <div class="pipe-sub">${esc(act)}</div>
            </div>
            <div class="pipe-arrow"></div>
            <div class="pipe-node ${triggeredAi ? "ok" : "dim"}">
              <div class="pipe-title">4. Hermes 路由</div>
              <div class="pipe-sub">${triggeredAi ? "已入防抖队列" : "仅静默存档"}</div>
            </div>
          </div>`;
      })()
    : "";

  root.innerHTML = `
    <div class="kpi-grid">
      <div class="kpi-card neon-kpi">
        <div>
          <div class="kpi-label">实时脉冲波形 (${allEvs.length} 条)</div>
          <div class="kpi-val">${dmCnt}<span style="font-size:12px;color:var(--dim)"> 私 / </span>${grpCnt}<span style="font-size:12px;color:var(--dim)"> 群</span></div>
          <div class="kpi-sub">最近时段入站吞吐分布</div>
        </div>
        <svg width="80" height="30" viewBox="0 0 80 30">${waveBars}</svg>
      </div>
      <div class="kpi-card neon-kpi">
        <div>
          <div class="kpi-label">AI 触发率</div>
          <div class="kpi-val" style="color:#38bdf8">${allEvs.length ? Math.round((triggeredCnt / allEvs.length) * 100) : 0}%</div>
          <div class="kpi-sub">触发 ${triggeredCnt} 次 · 静默 ${allEvs.length - triggeredCnt} 次</div>
        </div>
      </div>
      <div class="kpi-card neon-kpi" style="flex-direction:column;align-items:stretch;gap:2px">
        <div class="kpi-label" style="margin-bottom:0">最活跃会话 Top 3</div>
        <div class="mini-heat">
          ${topHeat.slice(0, 3).map(([nm, cnt]) => `
            <div class="heat-row">
              <span class="heat-name">${esc(nm)}</span>
              <div class="heat-bar"><div class="heat-fill" style="width:${Math.round((cnt / maxHeat) * 100)}%"></div></div>
              <span style="font-family:var(--mono);color:var(--dim)">${cnt}</span>
            </div>`).join("") || '<div style="font-size:11px;color:var(--dim)">暂无数据</div>'}
        </div>
      </div>
      <div class="kpi-card neon-kpi">
        <div>
          <div class="kpi-label">通道遥测状态</div>
          <div class="kpi-val" style="font-size:16px;color:${state.status?.wechat?.ok ? "#4ade80" : "#fb923c"}">${state.status?.wechat?.ok ? '<span class="live-dot"></span>:8779 在线' : ":8779 离线"}</div>
          <div class="kpi-sub">最近帧 ${allEvs[0]?.ts ? new Date(allEvs[0].ts * 1000).toLocaleTimeString() : "—"}</div>
        </div>
      </div>
    </div>

    <div class="split-trace">
      <div class="card">
        <div class="card-head">
          <span><span class="live-dot"></span>全息微信消息流 (${filteredEvs.length})</span>
          <div class="row">
            <input id="ev-q" class="input" style="width:140px;padding:4px 8px;font-size:11.5px" placeholder="搜群/发送人/正文…" value="${esc(state.eventSearch)}">
            <button class="btn sm ${state.eventFilter === "all" ? "primary" : ""}" data-ev-filter="all">全部</button>
            <button class="btn sm ${state.eventFilter === "dm" ? "primary" : ""}" data-ev-filter="dm">私聊</button>
            <button class="btn sm ${state.eventFilter === "group" ? "primary" : ""}" data-ev-filter="group">群聊</button>
            <button class="btn sm ${state.eventFilter === "active" ? "primary" : ""}" data-ev-filter="active">已触发</button>
            <button class="btn sm" id="btn-ref-ev">刷新</button>
          </div>
        </div>
        <div class="card-body">
          <div class="ev-timeline">
            ${filteredEvs
              .map((e) => {
                const isSel = selEv && selEv.id === e.id;
                const isMine = Boolean(e.mine);
                const act = String(e.action || "");
                const isActive = act === "enqueue:draft" || act === "enqueue:auto" || act.startsWith("remote-cmd");
                const isIgnored = act.includes("ignore") || act.includes("record");
                const cleanTxt = cleanEvText(e.text) || `[${e.kind || "非文本"}]`;
                return `
                <div class="ev-node ${isMine ? "mine" : (isActive ? "active-pulse" : (isIgnored ? "ignored" : ""))} ${isSel ? "selected" : ""}" data-ev-id="${e.id}">
                  <div class="row" style="justify-content:space-between;margin-bottom:3px">
                    <div class="row" style="gap:6px">
                      <span class="dir-pill ${isMine ? "dir-out" : "dir-in"}">${isMine ? "OUT ↗" : "IN ↙"}</span>
                      <strong style="font-size:12px">${esc(e.chat_name || e.chat)}</strong>
                      <span style="font-size:11px;color:var(--dim)">${isMine ? "· 我" : (e.sender_name && e.sender_name !== e.chat_name ? `· ${esc(e.sender_name)}` : "")}</span>
                    </div>
                    <div class="row" style="gap:6px">
                      <span class="badge ${evActionBadge(act)}">${esc(act)}</span>
                      <span style="font-family:var(--mono);font-size:10.5px;color:#38bdf8">${new Date((e.ts || 0) * 1000).toLocaleTimeString()}</span>
                    </div>
                  </div>
                  <div style="font-size:12px;color:var(--fg);opacity:.9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(cleanTxt)}</div>
                </div>`;
              })
              .join("") || '<div style="color:var(--dim);padding:16px">暂无匹配的消息记录</div>'}
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <span>数据包检视器 ${selEv ? `#E${selEv.id}` : ""}</span>
          ${selEv ? `<div class="row">
            <button class="btn sm" id="btn-copy-ev">复制 JSON</button>
            <button class="btn sm" id="btn-ev-to-mood" data-ev-chat="${esc(selEv.chat)}">心情雷达</button>
            <button class="btn sm primary" id="btn-ev-sim" data-ev-chat="${esc(selEv.chat)}" data-ev-txt="${esc(cleanEvText(selEv.text))}">模拟回复</button>
          </div>` : ""}
        </div>
        <div class="card-body">
          ${selEv ? `
            ${evPipeHtml}
            <div class="step-flow">
              <div class="step-node">
                <div class="step-node-head"><span>路由元数据</span><span>${new Date((selEv.ts || 0) * 1000).toLocaleString()}</span></div>
                <div style="font-size:12px;display:flex;flex-direction:column;gap:4px">
                  <div><strong>会话：</strong>${esc(selEv.chat_name || "—")} <code style="font-size:11px">${esc(selEv.chat)}</code></div>
                  <div><strong>发送者：</strong>${esc(selEv.mine ? "我 (mine=1)" : (selEv.sender_name || "—"))} <code style="font-size:11px">${esc(selEv.sender || "—")}</code></div>
                  <div><strong>处理动作：</strong><span class="badge ${evActionBadge(selEv.action)}">${esc(selEv.action)}</span> · <strong>msg_id：</strong><code>${esc(selEv.new_msg_id || 0)}</code></div>
                </div>
              </div>
              <div class="step-node">
                <div class="step-node-head"><span>语义清洗正文</span><span>${esc(selEv.kind || "文本")}</span></div>
                <div class="quote" style="margin-bottom:0">${esc(cleanEvText(selEv.text) || "（无文本）")}</div>
              </div>
              <div class="step-node">
                <div class="step-node-head"><span>协议载荷 (JSON)</span></div>
                <div class="code-box json-hl">${highlightJson(selEv.raw_json || "{}")}</div>
              </div>
            </div>` : '<div style="color:var(--dim)">点击左侧任意一条消息查看流转拓扑与协议载荷。</div>'}
        </div>
      </div>
    </div>`;
  bindEvents(selEv);
}

function bindRuns(selRun) {
  document.getElementById("btn-ref-runs")?.addEventListener("click", () => refreshAll(true));
  document.getElementById("btn-copy-run")?.addEventListener("click", async () => {
    if (!selRun) return;
    try {
      await navigator.clipboard.writeText(JSON.stringify(selRun, null, 2));
      toast("已复制执行 Trace JSON");
    } catch {
      toast("复制失败");
    }
  });
  document.getElementById("run-q")?.addEventListener("input", (e) => {
    state.runSearch = e.target.value;
    render();
  });
  document.querySelectorAll("[data-run-filter]").forEach((btn) => {
    btn.onclick = () => {
      state.runFilter = btn.dataset.runFilter || "all";
      render();
    };
  });
  document.querySelectorAll("[data-run-id]").forEach((row) => {
    row.onclick = () => {
      state.runSelectedId = Number(row.dataset.runId || 0);
      render();
    };
  });
}

function bindEvents(selEv) {
  document.getElementById("btn-ref-ev")?.addEventListener("click", () => refreshAll(true));
  document.getElementById("btn-copy-ev")?.addEventListener("click", async () => {
    if (!selEv) return;
    try {
      await navigator.clipboard.writeText(selEv.raw_json || JSON.stringify(selEv, null, 2));
      toast("已复制原始消息 JSON");
    } catch {
      toast("复制失败");
    }
  });
  document.getElementById("ev-q")?.addEventListener("input", (e) => {
    state.eventSearch = e.target.value;
    render();
  });
  document.querySelectorAll("[data-ev-filter]").forEach((btn) => {
    btn.onclick = () => {
      state.eventFilter = btn.dataset.evFilter || "all";
      render();
    };
  });
  document.querySelectorAll("[data-ev-id]").forEach((row) => {
    row.onclick = () => {
      state.eventSelectedId = Number(row.dataset.evId || 0);
      render();
    };
  });
  document.getElementById("btn-ev-to-mood")?.addEventListener("click", (e) => {
    state.moodSelectedChat = e.currentTarget.dataset.evChat || "";
    state.tab = "moods";
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x.dataset.tab === "moods"));
    refreshAll(true);
  });
  document.getElementById("btn-ev-sim")?.addEventListener("click", async (e) => {
    const chat = e.currentTarget.dataset.evChat || "";
    const text = e.currentTarget.dataset.evTxt || "";
    if (!chat || !text) return toast("无有效文本可模拟");
    const r = await api("/api/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat, text }),
    });
    if (r.ok) {
      toast("已生成模拟草稿，已切到草稿箱");
      state.tab = "drafts";
      document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x.dataset.tab === "drafts"));
      refreshAll(true);
    } else {
      toast(r.error || "模拟失败");
    }
  });
}

function bindDrafts() {
  document.getElementById("btn-ref")?.addEventListener("click", () => refreshAll(true));
  document.getElementById("draft-q")?.addEventListener("input", (e) => {
    state.draftSearch = e.target.value;
    render();
  });
  document.querySelectorAll("[data-draft-filter]").forEach((btn) => {
    btn.onclick = () => {
      state.draftFilter = btn.dataset.draftFilter || "all";
      render();
    };
  });
  document.querySelectorAll("[data-copy-draft]").forEach((btn) => {
    btn.onclick = async () => {
      try {
        await navigator.clipboard.writeText(btn.dataset.copyDraft || "");
        toast("已复制草稿文案");
      } catch {
        toast("复制失败");
      }
    };
  });
  document.querySelectorAll("[data-sim-preset]").forEach((btn) => {
    btn.onclick = () => {
      const k = btn.dataset.simPreset;
      const chatEl = document.getElementById("sim-chat");
      const txtEl = document.getElementById("sim-text");
      if (k === "banter") {
        chatEl.value = "test_group@chatroom";
        txtEl.value = "周一又不想上班了，外卖还等了40分钟";
      } else if (k === "eq") {
        chatEl.value = "wxid_client_test";
        txtEl.value = "这个功能今天下班前能顺便帮我加进去吗？客户明天要看";
      } else if (k === "web") {
        chatEl.value = "wxid_friend_test";
        txtEl.value = "帮我查下今天武汉天气怎么样，晚上适不适合去江滩散步";
      }
    };
  });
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
        skillsEl.value = "wechat-chat-core,wechat-witty-soul,wechat-wolong-banter";
        if (!personaEl.value.trim()) personaEl.value = "熟人闲聊群：口语短句为主，爱打比方接梗吐槽，不抢戏。";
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

function bindMoods() {
  document.getElementById("mood-q")?.addEventListener("input", (e) => {
    state.moodSearch = e.target.value;
    render();
  });
  document.querySelectorAll("[data-mood-filter]").forEach((btn) => {
    btn.onclick = () => {
      state.moodFilter = btn.dataset.moodFilter || "all";
      render();
    };
  });
  document.getElementById("btn-mood-live")?.addEventListener("click", () => {
    state.moodLive = !state.moodLive;
    render();
  });
  document.getElementById("btn-mood-scan")?.addEventListener("click", async () => {
    const r = await api("/api/moods/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ limit: 300 }),
    });
    toast(r.ok ? `已扫描 ${r.scanned} 条历史，新增 ${r.added} 条快照` : "扫描失败");
    refreshAll(true);
  });
  document.querySelectorAll("[data-mood-chat]").forEach((card) => {
    card.onclick = () => {
      state.moodSelectedChat = card.dataset.moodChat || "";
      refreshAll(true);
    };
  });
  document.querySelectorAll("[data-mood-sub]").forEach((btn) => {
    btn.onclick = () => {
      state.moodSubTab = btn.dataset.moodSub || "bubbles";
      render();
    };
  });
  document.getElementById("btn-digest-llm")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "生成中…";
    const r = await api("/api/digest/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ days: 1, silent_days: 14, use_llm: true }),
    });
    if (r.ok) {
      state.digestData = r;
      toast("今日简报已生成");
    } else {
      toast(r.error || "生成失败");
    }
    render();
  });
  document.getElementById("btn-recall-go")?.addEventListener("click", async () => {
    const q = document.getElementById("recall-q")?.value.trim() || "";
    if (!q) return toast("请输入要回忆的关键词或问题");
    state.recallQuery = q;
    const btn = document.getElementById("btn-recall-go");
    btn.disabled = true;
    btn.textContent = "检索中…";
    const r = await api("/api/recall", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q, use_llm: true }),
    });
    state.recallResult = r;
    render();
  });
  document.getElementById("btn-mood-deep")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const chat = btn.dataset.deepChat;
    const chat_name = btn.dataset.deepName || "";
    btn.disabled = true;
    btn.textContent = "分析中…";
    const r = await api("/api/moods/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat, chat_name, limit: 60, use_llm: true }),
    });
    toast(r.ok ? "AI 深度情绪分析已更新" : (r.error || "分析失败"));
    refreshAll(true);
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
setInterval(() => {
  if (state.tab === "moods" && !state.moodLive) return;
  refreshAll(false);
}, 4000);
