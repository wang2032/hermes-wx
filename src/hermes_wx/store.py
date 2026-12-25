"""SQLite persistence layer for hermes-wx (events, policies, drafts, knowledge chunks)."""
from __future__ import annotations

import json
import pathlib
import sqlite3
import threading
import time
from typing import Any

from . import config as _cfg

_LOCK = threading.RLock()


class Store:
    def __init__(self, db_file: pathlib.Path | None = None):
        self.db_file = pathlib.Path(db_file or _cfg.db_path())
        self.db_file.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_file), timeout=15.0)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        return c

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
                    send_result_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status, id DESC);

                CREATE TABLE IF NOT EXISTS kb_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kb_source ON kb_chunks(source);

                CREATE TABLE IF NOT EXISTS send_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat TEXT NOT NULL,
                    sent_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_send_ledger_ts ON send_ledger(sent_at DESC);
                """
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

    # ── Policies (ignore / draft / auto) ────────────────────────────────
    def get_policy(self, chat: str) -> dict[str, Any] | None:
        with _LOCK, self._conn() as c:
            row = c.execute("SELECT * FROM policies WHERE chat = ?", (chat,)).fetchone()
            return dict(row) if row else None

    def set_policy(self, chat: str, mode: str, chat_name: str = "", note: str = "") -> dict[str, Any]:
        if mode not in ("ignore", "draft", "auto"):
            raise ValueError(f"无效策略 mode: {mode}（可选 ignore / draft / auto）")
        now = int(time.time())
        with _LOCK, self._conn() as c:
            c.execute(
                """
                INSERT INTO policies(chat, chat_name, mode, note, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat) DO UPDATE SET
                  mode = excluded.mode,
                  chat_name = CASE WHEN excluded.chat_name != '' THEN excluded.chat_name ELSE policies.chat_name END,
                  note = CASE WHEN excluded.note != '' THEN excluded.note ELSE policies.note END,
                  updated_at = excluded.updated_at
                """,
                (chat, chat_name, mode, note, now),
            )
            row = c.execute("SELECT * FROM policies WHERE chat = ?", (chat,)).fetchone()
            return dict(row)

    def list_policies(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            rows = c.execute("SELECT * FROM policies ORDER BY updated_at DESC").fetchall()
            return [dict(r) for r in rows]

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
    ) -> dict[str, Any]:
        now = int(time.time())
        with _LOCK, self._conn() as c:
            cur = c.execute(
                """
                INSERT INTO drafts(
                  created_at, updated_at, chat, chat_name, sender_name,
                  trigger_text, reply_text, kb_refs_json, backend, status, send_result_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    # ── Knowledge Base Chunks ───────────────────────────────────────────
    def replace_kb_source(self, source: str, chunks: list[tuple[str, str]]) -> int:
        now = int(time.time())
        with _LOCK, self._conn() as c:
            c.execute("DELETE FROM kb_chunks WHERE source = ?", (source,))
            for idx, (title, content) in enumerate(chunks):
                c.execute(
                    """
                    INSERT INTO kb_chunks(source, title, chunk_index, content, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (source, title, idx, content, now),
                )
            return len(chunks)

    def delete_kb_source(self, source: str) -> int:
        with _LOCK, self._conn() as c:
            cur = c.execute("DELETE FROM kb_chunks WHERE source = ?", (source,))
            return cur.rowcount

    def list_kb_sources(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            rows = c.execute(
                """
                SELECT source, COUNT(*) AS chunks, MAX(updated_at) AS updated_at
                FROM kb_chunks
                GROUP BY source
                ORDER BY updated_at DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def all_kb_chunks(self) -> list[dict[str, Any]]:
        with _LOCK, self._conn() as c:
            rows = c.execute(
                "SELECT id, source, title, chunk_index, content, updated_at FROM kb_chunks ORDER BY id"
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, Any]:
        with _LOCK, self._conn() as c:
            return {
                "events": c.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                "policies": c.execute("SELECT COUNT(*) FROM policies").fetchone()[0],
                "pending_drafts": c.execute("SELECT COUNT(*) FROM drafts WHERE status='pending'").fetchone()[0],
                "kb_chunks": c.execute("SELECT COUNT(*) FROM kb_chunks").fetchone()[0],
            }
