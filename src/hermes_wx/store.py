"""SQLite persistence layer for hermes-wx (events, policies, drafts, kb_documents, kb_chunks, kb_fts, sessions, runs)."""
from __future__ import annotations

import contextlib
import json
import pathlib
import re
import sqlite3
import threading
import time
from typing import Any

from . import config as _cfg
from .kb_pipeline.tokenizer import build_fts_query, tokenize, tokenize_for_fts

_LOCK = threading.RLock()


class Store:
    def __init__(self, db_file: pathlib.Path | None = None):
        self.db_file = pathlib.Path(db_file or _cfg.db_path())
        self.db_file.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _conn(self):
        c = sqlite3.connect(str(self.db_file), timeout=15.0)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            with c:
                yield c
        finally:
            c.close()

    @staticmethod
    def _ensure_column(c: sqlite3.Connection, table: str, column: str, ddl: str):
        cols = {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def _init_schema(self):
        with _LOCK, self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS seen_events (
                    event_key TEXT PRIMARY KEY,
                    chat TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    chat TEXT NOT NULL,
                    chat_name TEXT NOT NULL DEFAULT '',
                    sender TEXT NOT NULL DEFAULT '',
                    sender_name TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL DEFAULT '',
                    new_msg_id INTEGER NOT NULL DEFAULT 0,
                    mine INTEGER NOT NULL DEFAULT 0,
                    action TEXT NOT NULL DEFAULT '',
                    raw_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_events_chat_ts ON events(chat, ts DESC);

                CREATE TABLE IF NOT EXISTS policies (
                    chat TEXT PRIMARY KEY,
                    chat_name TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'draft',
                    note TEXT NOT NULL DEFAULT '',
                    kb_collections_json TEXT NOT NULL DEFAULT '[]',
                    profile TEXT NOT NULL DEFAULT 'readonly',
                    skills TEXT NOT NULL DEFAULT '',
                    persona_prompt TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS drafts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    chat TEXT NOT NULL,
                    chat_name TEXT NOT NULL DEFAULT '',
                    sender_name TEXT NOT NULL DEFAULT '',
                    trigger_text TEXT NOT NULL DEFAULT '',
                    reply_text TEXT NOT NULL DEFAULT '',
                    kb_refs_json TEXT NOT NULL DEFAULT '[]',
                    backend TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    send_result_json TEXT NOT NULL DEFAULT '{}',
                    trace_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status, id DESC);

                CREATE TABLE IF NOT EXISTS kb_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    collection TEXT NOT NULL DEFAULT 'default',
                    title TEXT NOT NULL DEFAULT '',
                    doc_type TEXT NOT NULL DEFAULT 'markdown',
                    content_hash TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    char_count INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    UNIQUE(source, collection)
                );
                CREATE INDEX IF NOT EXISTS idx_kb_docs_col ON kb_documents(collection, updated_at DESC);

                CREATE TABLE IF NOT EXISTS kb_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    heading_path TEXT NOT NULL DEFAULT '',
                    collection TEXT NOT NULL DEFAULT 'default',
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    token_count INTEGER NOT NULL DEFAULT 0,
                    embedding_json TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kb_source ON kb_chunks(source);

                CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
                    chunk_id UNINDEXED,
                    collection UNINDEXED,
                    title_tok,
                    heading_tok,
                    content_tok,
                    tokenize='unicode61'
                );

                CREATE TABLE IF NOT EXISTS kb_sync_state (
                    chat TEXT PRIMARY KEY,
                    last_event_ts INTEGER NOT NULL DEFAULT 0,
                    collection TEXT NOT NULL DEFAULT 'memory',
                    doc_source TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS send_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat TEXT NOT NULL,
                    sent_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_send_ledger_ts ON send_ledger(sent_at DESC);

                CREATE TABLE IF NOT EXISTS sessions (
                    chat TEXT PRIMARY KEY,
                    hermes_session_id TEXT NOT NULL,
                    backend TEXT NOT NULL DEFAULT 'hermes',
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    chat TEXT NOT NULL,
                    draft_id INTEGER NOT NULL DEFAULT 0,
                    backend TEXT NOT NULL DEFAULT '',
                    session_id TEXT NOT NULL DEFAULT '',
                    trigger_text TEXT NOT NULL DEFAULT '',
                    reply_text TEXT NOT NULL DEFAULT '',
                    tool_calls_json TEXT NOT NULL DEFAULT '[]',
                    tokens_json TEXT NOT NULL DEFAULT '{}',
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_runs_chat_id ON runs(chat, id DESC);

                CREATE TABLE IF NOT EXISTS tool_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    chat TEXT NOT NULL DEFAULT '',
                    tool_name TEXT NOT NULL,
                    args_json TEXT NOT NULL DEFAULT '{}',
                    reason TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    decision_note TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_approvals_status ON tool_approvals(status, id DESC);

                CREATE TABLE IF NOT EXISTS mood_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    day TEXT NOT NULL,
                    chat TEXT NOT NULL,
                    chat_name TEXT NOT NULL DEFAULT '',
                    sender TEXT NOT NULL DEFAULT '',
                    sender_name TEXT NOT NULL DEFAULT '',
                    mood TEXT NOT NULL,
                    intent TEXT NOT NULL DEFAULT '',
                    valence INTEGER NOT NULL DEFAULT 0,
                    energy INTEGER NOT NULL DEFAULT 50,
                    stress INTEGER NOT NULL DEFAULT 0,
                    warmth INTEGER NOT NULL DEFAULT 50,
                    signals_json TEXT NOT NULL DEFAULT '[]',
                    summary TEXT NOT NULL DEFAULT '',
                    sample_text TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'realtime'
                );
                CREATE INDEX IF NOT EXISTS idx_mood_chat_ts ON mood_snapshots(chat, ts DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_mood_day ON mood_snapshots(day DESC, chat);
                """
            )
            # Safe migrations for pre-existing databases
            self._ensure_column(c, "policies", "kb_collections_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column(c, "policies", "profile", "TEXT NOT NULL DEFAULT 'readonly'")
            self._ensure_column(c, "policies", "skills", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(c, "policies", "persona_prompt", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(c, "drafts", "trace_json", "TEXT NOT NULL DEFAULT '{}'")
            self._ensure_column(c, "kb_chunks", "collection", "TEXT NOT NULL DEFAULT 'default'")
            self._ensure_column(c, "kb_chunks", "doc_id", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(c, "kb_chunks", "heading_path", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(c, "kb_chunks", "token_count", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(c, "kb_chunks", "embedding_json", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(c, "mood_snapshots", "intent", "TEXT NOT NULL DEFAULT ''")
            c.execute("CREATE INDEX IF NOT EXISTS idx_kb_collection ON kb_chunks(collection)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_kb_doc_id ON kb_chunks(doc_id, chunk_index)")

            # Backfill kb_documents & kb_fts for any legacy rows lacking FTS5 index
            self._backfill_kb_locked(c)

    @staticmethod
    def _backfill_kb_locked(c: sqlite3.Connection):
        chunk_cnt = c.execute("SELECT COUNT(*) FROM kb_chunks").fetchone()[0]
        if chunk_cnt == 0:
            return
        fts_cnt = c.execute("SELECT COUNT(*) FROM kb_fts").fetchone()[0]
        doc_cnt = c.execute("SELECT COUNT(*) FROM kb_documents").fetchone()[0]
        if doc_cnt == 0:
            groups = c.execute(
                """
                SELECT source, collection, MAX(title) AS title, COUNT(*) AS cnt,
                       SUM(LENGTH(content)) AS chars, MAX(updated_at) AS ts
                FROM kb_chunks GROUP BY source, collection
                """
            ).fetchall()
            for g in groups:
                cur = c.execute(
                    """
                    INSERT OR IGNORE INTO kb_documents(
                      source, collection, title, doc_type, content_hash, tags_json, chunk_count, char_count, updated_at
                    ) VALUES (?, ?, ?, 'markdown', '', '[]', ?, ?, ?)
                    """,
                    (g["source"], g["collection"], g["title"] or "", g["cnt"], g["chars"] or 0, g["ts"]),
                )
                if cur.lastrowid:
                    c.execute(
                        "UPDATE kb_chunks SET doc_id = ? WHERE source = ? AND collection = ? AND doc_id = 0",
                        (int(cur.lastrowid), g["source"], g["collection"]),
                    )
        if fts_cnt == 0:
            rows = c.execute("SELECT id, collection, title, heading_path, content FROM kb_chunks").fetchall()
            for r in rows:
                c.execute(
                    "INSERT INTO kb_fts(chunk_id, collection, title_tok, heading_tok, content_tok) VALUES (?, ?, ?, ?, ?)",
                    (
                        r["id"],
                        r["collection"] or "default",
                        tokenize_for_fts(r["title"] or ""),
                        tokenize_for_fts(r["heading_path"] or ""),
                        tokenize_for_fts(r["content"] or ""),
                    ),
                )

    # ── Event Deduplication & Log ───────────────────────────────────────
    def mark_seen(self, event_key: str, chat: str) -> bool:
        """Returns True if newly inserted, False if already seen."""
        with _LOCK, self._conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO seen_events(event_key, chat, created_at) VALUES (?, ?, ?)",
                (event_key, chat, int(time.time())),
            )
            return cur.rowcount > 0

    def record_event(self, ev: dict[str, Any], action: str = "") -> int:
        with _LOCK, self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO events(ts, chat, chat_name, sender, sender_name, kind, text, new_msg_id, mine, action, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(ev.get("ts") or time.time()),
                    ev.get("chat") or "",
                    ev.get("chat_name") or "",
                    ev.get("sender") or "",
                    ev.get("sender_name") or "",
                    ev.get("kind") or "",
                    ev.get("text") or "",
                    int(ev.get("new_msg_id") or 0),
                    1 if ev.get("mine") else 0,
                    action,
                    json.dumps(ev, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def search_events(self, query: str, chat: str = "", limit: int = 30) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return []
        tokens = [t.strip() for t in re.split(r"[\s,，。？！?!]+", q) if len(t.strip()) >= 1]
        if not tokens:
            tokens = [q]
        # Also extract CJK bigrams for fuzzy Chinese phrase recall (e.g. "谁说过下周出差" -> "下周", "出差")
        cjk_chunks = re.findall(r"[\u4e00-\u9fff]+", q)
        stop_q = {"谁说过", "谁说", "说过", "记得", "回忆", "搜索", "查一下", "帮我找", "什么时候", "哪个群", "说过什么"}
        terms: list[str] = []
        for tk in tokens:
            if tk not in stop_q and tk not in terms:
                terms.append(tk)
        for seg in cjk_chunks:
            cleaned = seg
            for sw in stop_q:
                cleaned = cleaned.replace(sw, " ")
            for part in cleaned.split():
                if len(part) >= 2 and part not in terms:
                    terms.append(part)
                if len(part) > 3:
                    for i in range(len(part) - 1):
                        bg = part[i : i + 2]
                        if bg not in terms:
                            terms.append(bg)
        if not terms:
            terms = [q]

        with _LOCK, self._conn() as c:
            if chat:
                rows = c.execute(
                    """
                    SELECT * FROM events
                    WHERE chat = ? AND text != '' AND action NOT IN ('webhook-test', 'ignore-official', 'ignore-system')
                    ORDER BY id DESC LIMIT 600
                    """,
                    (chat,),
                ).fetchall()
            else:
                rows = c.execute(
                    """
                    SELECT * FROM events
                    WHERE text != '' AND action NOT IN ('webhook-test', 'ignore-official', 'ignore-system')
                    ORDER BY id DESC LIMIT 1200
                    """
                ).fetchall()

        scored: list[tuple[int, dict[str, Any]]] = []
        for r in rows:
            d = dict(r)
            hay = f"{d.get('chat_name') or ''} {d.get('sender_name') or ''} {d.get('text') or ''}".lower()
            hits = sum(1 for t in terms if t.lower() in hay)
            if hits > 0:
                if q.lower() in hay:
                    hits += 3
                d["match_score"] = hits
                scored.append((hits, d))
        scored.sort(key=lambda x: (x[0], int(x[1].get("ts") or 0), int(x[1].get("id") or 0)), reverse=True)
        return [d for _, d in scored[: int(limit)]]

    def chat_events_window(self, chat: str = "", days: int = 14, limit: int = 500) -> list[dict[str, Any]]:
        cutoff = int(time.time()) - max(1, int(days)) * 86400
        with _LOCK, self._conn() as c:
            if chat:
                rows = c.execute(
                    """
                    SELECT * FROM events
                    WHERE chat = ? AND ts >= ? AND text != ''
                      AND action NOT IN ('webhook-test', 'ignore-official', 'ignore-system')
                    ORDER BY ts ASC, id ASC LIMIT ?
                    """,
                    (chat, cutoff, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    """
                    SELECT * FROM events
                    WHERE ts >= ? AND text != ''
                      AND action NOT IN ('webhook-test', 'ignore-official', 'ignore-system')
                    ORDER BY ts ASC, id ASC LIMIT ?
                    """,
                    (cutoff, int(limit)),
                ).fetchall()
            return [dict(r) for r in rows]

    def recent_events(self, limit: int = 50, chat: str = "") -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            if chat:
                rows = c.execute(
                    "SELECT * FROM events WHERE chat = ? ORDER BY id DESC LIMIT ?",
                    (chat, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    # ── Policies (ignore / draft / auto + kb_collections + profile + skills + persona) ─────
    @staticmethod
    def _normalize_skills(skills: str | list[str]) -> str:
        items = skills if isinstance(skills, list) else str(skills).split(",")
        seen: list[str] = []
        for x in items:
            s = str(x).strip()
            if s and s not in seen:
                seen.append(s)
        return ",".join(seen)

    @staticmethod
    def _decode_policy(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            cols = json.loads(d.pop("kb_collections_json", "[]"))
            d["kb_collections"] = [str(x).strip() for x in cols if str(x).strip()] if isinstance(cols, list) else []
        except Exception:
            d["kb_collections"] = []
        d["profile"] = (d.get("profile") or "readonly").strip() or "readonly"
        d["skills"] = (d.get("skills") or "").strip()
        d["persona_prompt"] = (d.get("persona_prompt") or "").strip()
        return d

    def get_policy(self, chat: str) -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT * FROM policies WHERE chat = ?", (chat,)).fetchone()
            return self._decode_policy(row) if row else None

    def set_policy(
        self,
        chat: str,
        mode: str,
        chat_name: str = "",
        note: str = "",
        kb_collections: list[str] | None = None,
        profile: str | None = None,
        skills: str | list[str] | None = None,
        persona_prompt: str | None = None,
    ) -> dict[str, Any]:
        if mode not in ("ignore", "draft", "auto"):
            raise ValueError(f"无效策略 mode: {mode}（可选 ignore / draft / auto）")
        if profile is not None and profile not in ("readonly", "assistant"):
            raise ValueError(f"无效 profile: {profile}（可选 readonly / assistant）")

        clean_cols: list[str] | None = None
        if kb_collections is not None:
            clean_cols = [str(x).strip() for x in kb_collections if str(x).strip()]
        clean_skills = self._normalize_skills(skills) if skills is not None else None
        clean_persona = str(persona_prompt).strip() if persona_prompt is not None else None

        now = int(time.time())
        with _LOCK, self._conn() as c:
            existing = c.execute("SELECT * FROM policies WHERE chat = ?", (chat,)).fetchone()
            if existing:
                cols_json = (
                    json.dumps(clean_cols, ensure_ascii=False)
                    if clean_cols is not None
                    else existing["kb_collections_json"]
                )
                eff_profile = profile if profile is not None else (existing["profile"] or "readonly")
                eff_skills = clean_skills if clean_skills is not None else (existing["skills"] or "")
                eff_persona = (
                    clean_persona if clean_persona is not None else (existing["persona_prompt"] or "")
                )
            else:
                cols_json = json.dumps(clean_cols or [], ensure_ascii=False)
                eff_profile = profile or "readonly"
                eff_skills = clean_skills or ""
                eff_persona = clean_persona or ""

            c.execute(
                """
                INSERT INTO policies(chat, chat_name, mode, note, kb_collections_json, profile, skills, persona_prompt, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat) DO UPDATE SET
                  mode = excluded.mode,
                  chat_name = CASE WHEN excluded.chat_name != '' THEN excluded.chat_name ELSE policies.chat_name END,
                  note = CASE WHEN excluded.note != '' THEN excluded.note ELSE policies.note END,
                  kb_collections_json = excluded.kb_collections_json,
                  profile = excluded.profile,
                  skills = excluded.skills,
                  persona_prompt = excluded.persona_prompt,
                  updated_at = excluded.updated_at
                """,
                (chat, chat_name, mode, note, cols_json, eff_profile, eff_skills, eff_persona, now),
            )
            row = c.execute("SELECT * FROM policies WHERE chat = ?", (chat,)).fetchone()
            return self._decode_policy(row)  # type: ignore[arg-type]

    def list_policies(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            rows = c.execute("SELECT * FROM policies ORDER BY updated_at DESC").fetchall()
            return [self._decode_policy(r) for r in rows]

    def delete_policy(self, chat: str):
        with _LOCK, self._conn() as c:
            c.execute("DELETE FROM policies WHERE chat = ?", (chat,))

    # ── Drafts & Approvals ──────────────────────────────────────────────
    def create_draft(
        self,
        chat: str,
        trigger_text: str,
        reply_text: str,
        chat_name: str = "",
        sender_name: str = "",
        kb_refs: list[dict[str, Any]] | None = None,
        backend: str = "",
        status: str = "pending",
        send_result: dict[str, Any] | None = None,
        trace: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = int(time.time())
        with _LOCK, self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO drafts(
                  created_at, updated_at, chat, chat_name, sender_name,
                  trigger_text, reply_text, kb_refs_json, backend, status, send_result_json, trace_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    now,
                    chat,
                    chat_name,
                    sender_name,
                    trigger_text,
                    reply_text,
                    json.dumps(kb_refs or [], ensure_ascii=False),
                    backend,
                    status,
                    json.dumps(send_result or {}, ensure_ascii=False),
                    json.dumps(trace or {}, ensure_ascii=False),
                ),
            )
            row = c.execute("SELECT * FROM drafts WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            return self._decode_draft(row)  # type: ignore[arg-type]

    def get_draft(self, draft_id: int) -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT * FROM drafts WHERE id = ?", (int(draft_id),)).fetchone()
            return self._decode_draft(row) if row else None

    def list_drafts(self, status: str = "", limit: int = 50) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            if status:
                rows = c.execute(
                    "SELECT * FROM drafts WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM drafts ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [self._decode_draft(r) for r in rows]

    def update_draft(
        self,
        draft_id: int,
        status: str | None = None,
        reply_text: str | None = None,
        send_result: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT * FROM drafts WHERE id = ?", (int(draft_id),)).fetchone()
            if not row:
                return None
            c.execute(
                """
                UPDATE drafts SET
                  updated_at = ?,
                  status = COALESCE(?, status),
                  reply_text = COALESCE(?, reply_text),
                  send_result_json = COALESCE(?, send_result_json)
                WHERE id = ?
                """,
                (
                    now,
                    status,
                    reply_text,
                    json.dumps(send_result, ensure_ascii=False) if send_result is not None else None,
                    int(draft_id),
                ),
            )
            updated = c.execute("SELECT * FROM drafts WHERE id = ?", (int(draft_id),)).fetchone()
            return self._decode_draft(updated) if updated else None

    @staticmethod
    def _decode_draft(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["kb_refs"] = json.loads(d.pop("kb_refs_json", "[]"))
        except Exception:
            d["kb_refs"] = []
        try:
            d["send_result"] = json.loads(d.pop("send_result_json", "{}"))
        except Exception:
            d["send_result"] = {}
        try:
            d["trace"] = json.loads(d.pop("trace_json", "{}"))
        except Exception:
            d["trace"] = {}
        return d

    # ── Rate Limiting Ledger ────────────────────────────────────────────
    def record_send(self, chat: str):
        with _LOCK, self._conn() as c:
            c.execute("INSERT INTO send_ledger(chat, sent_at) VALUES (?, ?)", (chat, int(time.time())))

    def send_stats(self, chat: str) -> tuple[int, int]:
        """Returns (last_sent_ts_for_chat, total_sent_last_hour)."""
        now = int(time.time())
        with _LOCK, self._conn() as c:
            r1 = c.execute(
                "SELECT MAX(sent_at) AS m FROM send_ledger WHERE chat = ?", (chat,)
            ).fetchone()
            r2 = c.execute(
                "SELECT COUNT(*) AS cnt FROM send_ledger WHERE sent_at >= ?", (now - 3600,)
            ).fetchone()
            return int((r1["m"] if r1 and r1["m"] else 0)), int(r2["cnt"] if r2 else 0)

    # ── Hermes Per-Chat Sessions & Run Traces ───────────────────────────
    def get_session(self, chat: str) -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT * FROM sessions WHERE chat = ?", (chat,)).fetchone()
            return dict(row) if row else None

    def set_session(self, chat: str, hermes_session_id: str, backend: str = "hermes"):
        if not hermes_session_id:
            return
        now = int(time.time())
        with _LOCK, self._conn() as c:
            c.execute(
                """
                INSERT INTO sessions(chat, hermes_session_id, backend, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat) DO UPDATE SET
                  hermes_session_id = excluded.hermes_session_id,
                  backend = excluded.backend,
                  updated_at = excluded.updated_at
                """,
                (chat, hermes_session_id, backend, now),
            )

    def delete_session(self, chat: str) -> int:
        with _LOCK, self._conn() as c:
            cur = c.execute("DELETE FROM sessions WHERE chat = ?", (chat,))
            return cur.rowcount

    def list_sessions(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            rows = c.execute("SELECT * FROM sessions ORDER BY updated_at DESC").fetchall()
            return [dict(r) for r in rows]

    def record_run(
        self,
        chat: str,
        backend: str,
        trigger_text: str,
        reply_text: str,
        draft_id: int = 0,
        session_id: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        tokens: dict[str, Any] | None = None,
        duration_ms: int = 0,
        error: str = "",
    ) -> int:
        now = int(time.time())
        with _LOCK, self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO runs(
                  created_at, chat, draft_id, backend, session_id,
                  trigger_text, reply_text, tool_calls_json, tokens_json, duration_ms, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    chat,
                    int(draft_id),
                    backend,
                    session_id,
                    trigger_text,
                    reply_text,
                    json.dumps(tool_calls or [], ensure_ascii=False),
                    json.dumps(tokens or {}, ensure_ascii=False),
                    int(duration_ms or 0),
                    error or "",
                ),
            )
            return int(cur.lastrowid)

    def list_runs(self, limit: int = 40, chat: str = "") -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            if chat:
                rows = c.execute(
                    "SELECT * FROM runs WHERE chat = ? ORDER BY id DESC LIMIT ?",
                    (chat, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM runs ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                try:
                    d["tool_calls"] = json.loads(d.pop("tool_calls_json", "[]"))
                except Exception:
                    d["tool_calls"] = []
                try:
                    d["tokens"] = json.loads(d.pop("tokens_json", "{}"))
                except Exception:
                    d["tokens"] = {}
                out.append(d)
            return out

    # ── Knowledge Base Documents, Chunks, FTS5 & Vectors ────────────────
    def get_kb_document(self, source: str, collection: str = "default") -> dict[str, Any] | None:
        col = (collection or "default").strip() or "default"
        with _LOCK, self._conn() as c:
            row = c.execute(
                "SELECT * FROM kb_documents WHERE source = ? AND collection = ?", (source, col)
            ).fetchone()
            return self._decode_kb_doc(row) if row else None

    @staticmethod
    def _decode_kb_doc(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["tags"] = json.loads(d.pop("tags_json", "[]"))
        except Exception:
            d["tags"] = []
        return d

    def upsert_kb_document(
        self,
        source: str,
        collection: str,
        title: str,
        doc_type: str,
        content_hash: str,
        tags: list[str] | None,
        chunks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Atomically replace a document, its chunks, and its FTS5 entries."""
        now = int(time.time())
        col = (collection or "default").strip() or "default"
        total_chars = sum(len(ch.get("content") or "") for ch in chunks)
        with _LOCK, self._conn() as c:
            c.execute(
                """
                INSERT INTO kb_documents(
                  source, collection, title, doc_type, content_hash, tags_json, chunk_count, char_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, collection) DO UPDATE SET
                  title = excluded.title,
                  doc_type = excluded.doc_type,
                  content_hash = excluded.content_hash,
                  tags_json = excluded.tags_json,
                  chunk_count = excluded.chunk_count,
                  char_count = excluded.char_count,
                  updated_at = excluded.updated_at
                """,
                (
                    source,
                    col,
                    title,
                    doc_type,
                    content_hash,
                    json.dumps(tags or [], ensure_ascii=False),
                    len(chunks),
                    total_chars,
                    now,
                ),
            )
            doc_row = c.execute(
                "SELECT id FROM kb_documents WHERE source = ? AND collection = ?", (source, col)
            ).fetchone()
            doc_id = int(doc_row["id"])

            old_ids = [
                r["id"]
                for r in c.execute(
                    "SELECT id FROM kb_chunks WHERE (source = ? AND collection = ?) OR doc_id = ?",
                    (source, col, doc_id),
                ).fetchall()
            ]
            if old_ids:
                ph = ",".join("?" for _ in old_ids)
                c.execute(f"DELETE FROM kb_fts WHERE chunk_id IN ({ph})", old_ids)
                c.execute(f"DELETE FROM kb_chunks WHERE id IN ({ph})", old_ids)

            for idx, ch in enumerate(chunks):
                ch_title = ch.get("title") or title or ""
                heading_path = ch.get("heading_path") or ch_title
                content = ch.get("content") or ""
                emb = ch.get("embedding")
                emb_json = json.dumps(emb) if emb else ""
                toks = tokenize(f"{ch_title} {heading_path} {content}")
                cur = c.execute(
                    """
                    INSERT INTO kb_chunks(
                      doc_id, source, title, heading_path, collection, chunk_index,
                      content, token_count, embedding_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (doc_id, source, ch_title, heading_path, col, idx, content, len(toks), emb_json, now),
                )
                cid = int(cur.lastrowid)
                c.execute(
                    "INSERT INTO kb_fts(chunk_id, collection, title_tok, heading_tok, content_tok) VALUES (?, ?, ?, ?, ?)",
                    (
                        cid,
                        col,
                        tokenize_for_fts(ch_title),
                        tokenize_for_fts(heading_path),
                        tokenize_for_fts(content),
                    ),
                )
            row = c.execute("SELECT * FROM kb_documents WHERE id = ?", (doc_id,)).fetchone()
            return self._decode_kb_doc(row)  # type: ignore[arg-type]

    def replace_kb_source(
        self, source: str, chunks: list[tuple[str, str]], collection: str = "default"
    ) -> int:
        structured = [{"title": t, "heading_path": t, "content": txt} for t, txt in chunks]
        title = chunks[0][0] if chunks else source
        self.upsert_kb_document(
            source=source,
            collection=collection,
            title=title,
            doc_type="markdown",
            content_hash="",
            tags=[],
            chunks=structured,
        )
        return len(structured)

    def delete_kb_source(self, source: str, collection: str = "") -> int:
        with _LOCK, self._conn() as c:
            if collection:
                rows = c.execute(
                    "SELECT id FROM kb_chunks WHERE source = ? AND collection = ?", (source, collection)
                ).fetchall()
                c.execute("DELETE FROM kb_documents WHERE source = ? AND collection = ?", (source, collection))
            else:
                rows = c.execute("SELECT id FROM kb_chunks WHERE source = ?", (source,)).fetchall()
                c.execute("DELETE FROM kb_documents WHERE source = ?", (source,))
            ids = [r["id"] for r in rows]
            if ids:
                ph = ",".join("?" for _ in ids)
                c.execute(f"DELETE FROM kb_fts WHERE chunk_id IN ({ph})", ids)
                cur = c.execute(f"DELETE FROM kb_chunks WHERE id IN ({ph})", ids)
                return cur.rowcount
            return 0

    def list_kb_documents(self, collection: str = "") -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            if collection:
                rows = c.execute(
                    "SELECT * FROM kb_documents WHERE collection = ? ORDER BY updated_at DESC, id DESC",
                    (collection,),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM kb_documents ORDER BY updated_at DESC, id DESC"
                ).fetchall()
            return [self._decode_kb_doc(r) for r in rows]

    def list_kb_chunks(self, doc_id: int = 0, source: str = "", collection: str = "") -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            if doc_id:
                rows = c.execute(
                    "SELECT id, doc_id, source, title, heading_path, collection, chunk_index, content, token_count, "
                    "(embedding_json != '') AS has_embedding, updated_at FROM kb_chunks WHERE doc_id = ? ORDER BY chunk_index",
                    (int(doc_id),),
                ).fetchall()
            elif source:
                q = "SELECT id, doc_id, source, title, heading_path, collection, chunk_index, content, token_count, (embedding_json != '') AS has_embedding, updated_at FROM kb_chunks WHERE source = ?"
                args: list[Any] = [source]
                if collection:
                    q += " AND collection = ?"
                    args.append(collection)
                q += " ORDER BY chunk_index"
                rows = c.execute(q, args).fetchall()
            else:
                rows = c.execute(
                    "SELECT id, doc_id, source, title, heading_path, collection, chunk_index, content, token_count, "
                    "(embedding_json != '') AS has_embedding, updated_at FROM kb_chunks ORDER BY id DESC LIMIT 200"
                ).fetchall()
            return [dict(r) for r in rows]

    def list_kb_sources(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            rows = c.execute(
                """
                SELECT id AS doc_id, source, collection, title, doc_type, chunk_count AS chunks, char_count, updated_at
                FROM kb_documents
                ORDER BY updated_at DESC, id DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def all_kb_chunks(self, collections: list[str] | None = None) -> list[dict[str, Any]]:
        clean = [c.strip() for c in (collections or []) if c and c.strip()]
        with _LOCK, self._conn() as c:
            if clean and "all" not in clean and "*" not in clean:
                placeholders = ",".join("?" for _ in clean)
                rows = c.execute(
                    f"SELECT id, doc_id, source, title, heading_path, collection, chunk_index, content, token_count, embedding_json, updated_at "
                    f"FROM kb_chunks WHERE collection IN ({placeholders}) ORDER BY id",
                    clean,
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT id, doc_id, source, title, heading_path, collection, chunk_index, content, token_count, embedding_json, updated_at "
                    "FROM kb_chunks ORDER BY id"
                ).fetchall()
            return [dict(r) for r in rows]

    def search_kb_fts(
        self, query: str, collections: list[str] | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        fts_q = build_fts_query(query)
        if not fts_q:
            return []
        clean = [c.strip() for c in (collections or []) if c and c.strip()]
        with _LOCK, self._conn() as c:
            if clean and "all" not in clean and "*" not in clean:
                ph = ",".join("?" for _ in clean)
                rows = c.execute(
                    f"""
                    SELECT k.id, k.doc_id, k.source, k.title, k.heading_path, k.collection, k.chunk_index,
                           k.content, k.token_count, bm25(kb_fts, 2.0, 1.5, 1.0) AS fts_rank
                    FROM kb_fts
                    JOIN kb_chunks k ON k.id = kb_fts.chunk_id
                    WHERE kb_fts MATCH ? AND k.collection IN ({ph})
                    ORDER BY fts_rank ASC
                    LIMIT ?
                    """,
                    [fts_q, *clean, int(limit)],
                ).fetchall()
            else:
                rows = c.execute(
                    """
                    SELECT k.id, k.doc_id, k.source, k.title, k.heading_path, k.collection, k.chunk_index,
                           k.content, k.token_count, bm25(kb_fts, 2.0, 1.5, 1.0) AS fts_rank
                    FROM kb_fts
                    JOIN kb_chunks k ON k.id = kb_fts.chunk_id
                    WHERE kb_fts MATCH ?
                    ORDER BY fts_rank ASC
                    LIMIT ?
                    """,
                    (fts_q, int(limit)),
                ).fetchall()
            return [dict(r) for r in rows]

    def neighbor_chunks(self, doc_id: int, chunk_index: int, window: int = 1) -> list[dict[str, Any]]:
        if not doc_id or window <= 0:
            return []
        with _LOCK, self._conn() as c:
            rows = c.execute(
                """
                SELECT id, chunk_index, heading_path, content FROM kb_chunks
                WHERE doc_id = ? AND chunk_index BETWEEN ? AND ? AND chunk_index != ?
                ORDER BY chunk_index
                """,
                (int(doc_id), int(chunk_index) - int(window), int(chunk_index) + int(window), int(chunk_index)),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_chunk_embedding(self, chunk_id: int, embedding: list[float]):
        with _LOCK, self._conn() as c:
            c.execute(
                "UPDATE kb_chunks SET embedding_json = ? WHERE id = ?",
                (json.dumps(embedding), int(chunk_id)),
            )

    def rebuild_fts(self) -> int:
        with _LOCK, self._conn() as c:
            c.execute("DELETE FROM kb_fts")
            rows = c.execute("SELECT id, collection, title, heading_path, content FROM kb_chunks").fetchall()
            for r in rows:
                c.execute(
                    "INSERT INTO kb_fts(chunk_id, collection, title_tok, heading_tok, content_tok) VALUES (?, ?, ?, ?, ?)",
                    (
                        r["id"],
                        r["collection"] or "default",
                        tokenize_for_fts(r["title"] or ""),
                        tokenize_for_fts(r["heading_path"] or ""),
                        tokenize_for_fts(r["content"] or ""),
                    ),
                )
            return len(rows)

    def get_sync_state(self, chat: str) -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT * FROM kb_sync_state WHERE chat = ?", (chat,)).fetchone()
            return dict(row) if row else None

    def set_sync_state(self, chat: str, last_event_ts: int, collection: str, doc_source: str):
        now = int(time.time())
        with _LOCK, self._conn() as c:
            c.execute(
                """
                INSERT INTO kb_sync_state(chat, last_event_ts, collection, doc_source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat) DO UPDATE SET
                  last_event_ts = excluded.last_event_ts,
                  collection = excluded.collection,
                  doc_source = excluded.doc_source,
                  updated_at = excluded.updated_at
                """,
                (chat, int(last_event_ts), collection, doc_source, now),
            )

    def stats(self) -> dict[str, Any]:
        with _LOCK, self._conn() as c:
            return {
                "events": c.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                "policies": c.execute("SELECT COUNT(*) FROM policies").fetchone()[0],
                "pending_drafts": c.execute("SELECT COUNT(*) FROM drafts WHERE status='pending'").fetchone()[0],
                "pending_approvals": c.execute("SELECT COUNT(*) FROM tool_approvals WHERE status='pending'").fetchone()[0],
                "kb_docs": c.execute("SELECT COUNT(*) FROM kb_documents").fetchone()[0],
                "kb_chunks": c.execute("SELECT COUNT(*) FROM kb_chunks").fetchone()[0],
                "kb_vectors": c.execute("SELECT COUNT(*) FROM kb_chunks WHERE embedding_json != ''").fetchone()[0],
                "sessions": c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "runs": c.execute("SELECT COUNT(*) FROM runs").fetchone()[0],
                "mood_snapshots": c.execute("SELECT COUNT(*) FROM mood_snapshots").fetchone()[0],
            }

    # ── High-Risk Tool Approval Gate ────────────────────────────────────
    @staticmethod
    def _decode_approval(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["args"] = json.loads(d.pop("args_json", "{}"))
        except Exception:
            d["args"] = {}
        return d

    def create_approval(
        self, tool_name: str, args: dict[str, Any] | None = None, chat: str = "", reason: str = ""
    ) -> dict[str, Any]:
        now = int(time.time())
        with _LOCK, self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO tool_approvals(created_at, updated_at, chat, tool_name, args_json, reason, status)
                VALUES (?, ?, ?, ?, ?, ?, 'pending')
                """,
                (now, now, chat, tool_name, json.dumps(args or {}, ensure_ascii=False), reason),
            )
            row = c.execute("SELECT * FROM tool_approvals WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            return self._decode_approval(row)  # type: ignore[arg-type]

    def get_approval(self, approval_id: int) -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT * FROM tool_approvals WHERE id = ?", (int(approval_id),)).fetchone()
            return self._decode_approval(row) if row else None

    def list_approvals(self, status: str = "", limit: int = 40) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            if status:
                rows = c.execute(
                    "SELECT * FROM tool_approvals WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM tool_approvals ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [self._decode_approval(r) for r in rows]

    # ── Real-Time & Daily Mood Snapshots ────────────────────────────────
    @staticmethod
    def _decode_mood(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            sigs = json.loads(d.pop("signals_json", "[]"))
            d["signals"] = [str(x).strip() for x in sigs if str(x).strip()] if isinstance(sigs, list) else []
        except Exception:
            d["signals"] = []
        return d

    @staticmethod
    def _apply_mood_decay(item: dict[str, Any], now_ts: int | None = None) -> dict[str, Any]:
        now = int(now_ts or time.time())
        age = max(0, now - int(item.get("ts") or now))
        decay = 0.5 ** (age / 43200.0)  # 12h half-life
        raw_val = int(item.get("valence") or 0)
        raw_str = int(item.get("stress") or 0)
        eff_val = round(raw_val * decay)
        eff_str = round(12 + (raw_str - 12) * decay)
        item["effective_valence"] = eff_val
        item["effective_stress"] = eff_str
        item["is_alert"] = bool(eff_str >= 50 or eff_val <= -20)
        item["age_hours"] = round(age / 3600.0, 1)
        return item

    def has_mood_snapshot(self, chat: str, ts: int, sample_text: str) -> bool:
        with _LOCK, self._conn() as c:
            row = c.execute(
                "SELECT 1 FROM mood_snapshots WHERE chat = ? AND ts = ? AND sample_text = ? LIMIT 1",
                (chat, int(ts or 0), sample_text),
            ).fetchone()
            return bool(row)

    def record_mood_snapshot(
        self,
        chat: str,
        mood: str,
        valence: int,
        energy: int,
        stress: int,
        warmth: int,
        chat_name: str = "",
        sender: str = "",
        sender_name: str = "",
        intent: str = "",
        signals: list[str] | None = None,
        summary: str = "",
        sample_text: str = "",
        source: str = "realtime",
        ts: int = 0,
    ) -> dict[str, Any]:
        import datetime

        eff_ts = int(ts or time.time())
        day = datetime.datetime.fromtimestamp(eff_ts).strftime("%Y-%m-%d")
        with _LOCK, self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO mood_snapshots(
                    ts, day, chat, chat_name, sender, sender_name,
                    mood, intent, valence, energy, stress, warmth,
                    signals_json, summary, sample_text, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eff_ts,
                    day,
                    chat,
                    chat_name,
                    sender,
                    sender_name,
                    mood,
                    intent,
                    int(valence),
                    int(energy),
                    int(stress),
                    int(warmth),
                    json.dumps(signals or [], ensure_ascii=False),
                    summary,
                    sample_text,
                    source,
                ),
            )
            row = c.execute("SELECT * FROM mood_snapshots WHERE id = ?", (int(cur.lastrowid),)).fetchone()
            return self._apply_mood_decay(self._decode_mood(row))  # type: ignore[arg-type]

    def latest_mood_for_chat(self, chat: str, sender: str = "") -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            if sender and sender != chat:
                row = c.execute(
                    "SELECT * FROM mood_snapshots WHERE chat = ? AND sender = ? ORDER BY ts DESC, id DESC LIMIT 1",
                    (chat, sender),
                ).fetchone()
                if row:
                    return self._apply_mood_decay(self._decode_mood(row))
            row = c.execute(
                "SELECT * FROM mood_snapshots WHERE chat = ? ORDER BY ts DESC, id DESC LIMIT 1",
                (chat,),
            ).fetchone()
            return self._apply_mood_decay(self._decode_mood(row)) if row else None

    def list_latest_moods(self, day: str = "", limit: int = 50) -> list[dict[str, Any]]:
        import datetime

        eff_day = day or datetime.datetime.now().strftime("%Y-%m-%d")
        now_ts = int(time.time())
        with _LOCK, self._conn() as c:
            rows = c.execute(
                """
                SELECT m.*
                FROM mood_snapshots m
                INNER JOIN (
                    SELECT chat, MAX(id) AS max_id
                    FROM mood_snapshots
                    GROUP BY chat
                ) latest ON m.id = latest.max_id
                ORDER BY m.ts DESC, m.id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                item = self._apply_mood_decay(self._decode_mood(r), now_ts=now_ts)
                day_stats = c.execute(
                    """
                    SELECT COUNT(*) AS cnt, ROUND(AVG(valence)) AS avg_val, ROUND(AVG(stress)) AS avg_str
                    FROM mood_snapshots WHERE chat = ? AND day = ?
                    """,
                    (item["chat"], eff_day),
                ).fetchone()
                item["today_count"] = int(day_stats["cnt"] or 0) if day_stats else 0
                item["today_avg_valence"] = int(day_stats["avg_val"] or item["valence"]) if day_stats and day_stats["avg_val"] is not None else item["valence"]
                item["today_avg_stress"] = int(day_stats["avg_str"] or item["stress"]) if day_stats and day_stats["avg_str"] is not None else item["stress"]
                if not item.get("chat_name"):
                    ev = c.execute(
                        "SELECT chat_name FROM events WHERE chat = ? AND chat_name != '' ORDER BY id DESC LIMIT 1",
                        (item["chat"],),
                    ).fetchone()
                    if ev:
                        item["chat_name"] = ev["chat_name"]
                out.append(item)
            return out

    def list_mood_timeline(self, chat: str = "", days: int = 7, limit: int = 120) -> list[dict[str, Any]]:
        cutoff = int(time.time()) - max(1, int(days)) * 86400
        with _LOCK, self._conn() as c:
            if chat:
                rows = c.execute(
                    "SELECT * FROM mood_snapshots WHERE chat = ? AND ts >= ? ORDER BY ts DESC, id DESC LIMIT ?",
                    (chat, cutoff, int(limit)),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM mood_snapshots WHERE ts >= ? ORDER BY ts DESC, id DESC LIMIT ?",
                    (cutoff, int(limit)),
                ).fetchall()
            return [self._decode_mood(r) for r in rows]

    def list_daily_mood_series(self, chat: str = "", days: int = 7) -> list[dict[str, Any]]:
        cutoff = int(time.time()) - max(1, int(days)) * 86400
        with _LOCK, self._conn() as c:
            if chat:
                rows = c.execute(
                    """
                    SELECT day,
                           COUNT(*) AS count,
                           ROUND(AVG(valence)) AS avg_valence,
                           ROUND(AVG(energy)) AS avg_energy,
                           ROUND(AVG(stress)) AS avg_stress,
                           ROUND(AVG(warmth)) AS avg_warmth
                    FROM mood_snapshots
                    WHERE chat = ? AND ts >= ?
                    GROUP BY day
                    ORDER BY day ASC
                    """,
                    (chat, cutoff),
                ).fetchall()
            else:
                rows = c.execute(
                    """
                    SELECT day,
                           COUNT(*) AS count,
                           ROUND(AVG(valence)) AS avg_valence,
                           ROUND(AVG(energy)) AS avg_energy,
                           ROUND(AVG(stress)) AS avg_stress,
                           ROUND(AVG(warmth)) AS avg_warmth
                    FROM mood_snapshots
                    WHERE ts >= ?
                    GROUP BY day
                    ORDER BY day ASC
                    """,
                    (cutoff,),
                ).fetchall()
            return [
                {
                    "day": r["day"],
                    "count": int(r["count"] or 0),
                    "avg_valence": int(r["avg_valence"] or 0),
                    "avg_energy": int(r["avg_energy"] or 50),
                    "avg_stress": int(r["avg_stress"] or 0),
                    "avg_warmth": int(r["avg_warmth"] or 50),
                }
                for r in rows
            ]

    def mood_overview(self, day: str = "") -> dict[str, Any]:
        import datetime

        eff_day = day or datetime.datetime.now().strftime("%Y-%m-%d")
        with _LOCK, self._conn() as c:
            agg = c.execute(
                """
                SELECT COUNT(DISTINCT chat) AS active_chats,
                       COUNT(*) AS snapshots_today,
                       ROUND(AVG(valence)) AS avg_valence,
                       ROUND(AVG(stress)) AS avg_stress
                FROM mood_snapshots
                WHERE day = ?
                """,
                (eff_day,),
            ).fetchone()
            alerts = c.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM mood_snapshots m
                INNER JOIN (
                    SELECT chat, MAX(id) AS max_id
                    FROM mood_snapshots
                    WHERE day = ?
                    GROUP BY chat
                ) l ON m.id = l.max_id
                WHERE m.stress >= 50 OR m.valence <= -20
                """,
                (eff_day,),
            ).fetchone()
            return {
                "day": eff_day,
                "active_chats": int((agg["active_chats"] if agg else 0) or 0),
                "snapshots_today": int((agg["snapshots_today"] if agg else 0) or 0),
                "avg_valence": int((agg["avg_valence"] if agg and agg["avg_valence"] is not None else 0)),
                "avg_stress": int((agg["avg_stress"] if agg and agg["avg_stress"] is not None else 0)),
                "alert_chats": int((alerts["cnt"] if alerts else 0) or 0),
            }

    def resolve_approval(self, approval_id: int, status: str, note: str = "") -> dict[str, Any] | None:
        if status not in ("approved", "rejected"):
            raise ValueError(f"无效审批状态: {status}")
        now = int(time.time())
        with _LOCK, self._conn() as c:
            cur = c.execute(
                "UPDATE tool_approvals SET updated_at = ?, status = ?, decision_note = ? WHERE id = ?",
                (now, status, note, int(approval_id)),
            )
            if cur.rowcount == 0:
                return None
            row = c.execute("SELECT * FROM tool_approvals WHERE id = ?", (int(approval_id),)).fetchone()
            return self._decode_approval(row) if row else None
