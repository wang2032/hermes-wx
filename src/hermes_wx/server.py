"""HTTP server (:9000) for hermes-wx: Webhook receiver + Admin REST API + Console UI."""
from __future__ import annotations

import json
import pathlib
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import brain, config as _cfg, kb
from .engine import AssistantEngine, verify_signature
from .kb_pipeline import memory_sync, mood_analyzer, persona_distill, social_digest

UI_DIR = pathlib.Path(__file__).resolve().parent / "ui"


def _parse_collections_arg(val: Any) -> list[str] | None:
    if val is None:
        return None
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str):
        return [x.strip() for x in val.split(",") if x.strip()]
    return None


def make_handler(engine: AssistantEngine):
    cfg = engine.cfg
    store = engine.store

    class Handler(BaseHTTPRequestHandler):
        server_version = "hermes-wx/0.2"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):
            if a and str(a[1]).startswith(("4", "5")):
                print(f"[hermes-wx] {self.address_string()} {fmt % a}", flush=True)

        def _json(self, obj: Any, code: int = 200):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _static(self, name: str, ctype: str):
            f = UI_DIR / name
            if not f.is_file():
                return self._json({"ok": False, "error": "asset missing"}, 404)
            raw = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _qs(self) -> tuple[str, dict[str, str]]:
            u = urllib.parse.urlparse(self.path)
            return u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

        def _read_raw(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n > 0 else b""

        def do_GET(self):
            path, qs = self._qs()
            if path in ("/", "/index.html"):
                return self._static("index.html", "text/html; charset=utf-8")
            if path == "/styles.css":
                return self._static("styles.css", "text/css; charset=utf-8")
            if path == "/app.js":
                return self._static("app.js", "application/javascript; charset=utf-8")

            if path == "/health":
                return self._json({"ok": True, "service": "hermes-wx", "stats": store.stats()})
            if path == "/api/status":
                wx_health = engine.wx.health()
                kb_h = kb.kb_health(store, cfg=cfg)
                kb_cfg = cfg.get("kb") or {}
                return self._json({
                    "ok": True,
                    "port": cfg.get("port"),
                    "sendapi_url": cfg.get("sendapi_url"),
                    "wechat": wx_health,
                    "hermes_available": brain.hermes_available(cfg),
                    "backend": (cfg.get("brain") or {}).get("backend"),
                    "kb_backend": kb_cfg.get("backend") or "local",
                    "kb_health": kb_h,
                    "defaults": {
                        "dm": cfg.get("default_dm_mode"),
                        "group": cfg.get("default_group_mode"),
                        "debounce_sec": cfg.get("debounce_sec"),
                        "dm_collections": kb_cfg.get("default_dm_collections") or [],
                        "group_collections": kb_cfg.get("default_group_collections") or [],
                    },
                    "stats": store.stats(),
                })
            if path == "/api/drafts":
                return self._json({
                    "ok": True,
                    "drafts": store.list_drafts(status=qs.get("status", ""), limit=int(qs.get("limit") or 50)),
                })
            if path == "/api/policies":
                return self._json({"ok": True, "policies": store.list_policies()})
            if path == "/api/personas":
                return self._json(persona_distill.list_distilled_personas())
            if path == "/api/events":
                return self._json({
                    "ok": True,
                    "events": store.recent_events(limit=int(qs.get("limit") or 60), chat=qs.get("chat", "")),
                })
            if path == "/api/runs":
                return self._json({
                    "ok": True,
                    "runs": store.list_runs(limit=int(qs.get("limit") or 40), chat=qs.get("chat", "")),
                })
            if path == "/api/sessions":
                return self._json({"ok": True, "sessions": store.list_sessions()})
            if path == "/api/approvals":
                return self._json({
                    "ok": True,
                    "approvals": store.list_approvals(status=qs.get("status", ""), limit=int(qs.get("limit") or 40)),
                })
            if path.startswith("/api/approvals/"):
                try:
                    aid = int(path.split("/")[3])
                except Exception:
                    return self._json({"ok": False, "error": "bad approval id"}, 400)
                rec = store.get_approval(aid)
                return self._json({"ok": True, "approval": rec}, 200) if rec else self._json({"ok": False, "error": "not found"}, 404)
            if path == "/api/kb":
                return self._json({"ok": True, "sources": kb.list_sources(store, cfg=cfg)})
            if path == "/api/kb/docs":
                return self._json({
                    "ok": True,
                    "documents": store.list_kb_documents(collection=qs.get("collection", "")),
                })
            if path == "/api/kb/chunks":
                return self._json({
                    "ok": True,
                    "chunks": store.list_kb_chunks(
                        doc_id=int(qs.get("doc_id") or 0),
                        source=qs.get("source", ""),
                        collection=qs.get("collection", ""),
                    ),
                })
            if path == "/api/friends":
                return self._json(engine.wx.friends(kind=qs.get("kind") or "all", q=qs.get("q") or "", limit=100))
            if path == "/api/moods":
                day = (qs.get("day") or "").strip()
                chat = (qs.get("chat") or "").strip()
                days = int(qs.get("days") or 7)
                latest = store.list_latest_moods(day=day, limit=60)
                if not latest and store.stats().get("events", 0) > 0 and qs.get("autoscanned") != "0":
                    mood_analyzer.scan_recent_events_mood(store, limit=200)
                    latest = store.list_latest_moods(day=day, limit=60)
                sel_chat = chat or (latest[0]["chat"] if latest else "")
                return self._json({
                    "ok": True,
                    "day": day or store.mood_overview(day=day)["day"],
                    "selected_chat": sel_chat,
                    "overview": store.mood_overview(day=day),
                    "latest": latest,
                    "timeline": store.list_mood_timeline(chat=sel_chat, days=days, limit=80),
                    "daily_series": store.list_daily_mood_series(chat=sel_chat, days=days),
                    "dynamics": mood_analyzer.compute_chat_dynamics(store, sel_chat, days=max(days, 14)) if sel_chat else None,
                })
            if path == "/api/digest":
                day = (qs.get("day") or "").strip()
                days = int(qs.get("days") or 3)
                silent_days = int(qs.get("silent_days") or 14)
                return self._json(
                    social_digest.generate_daily_digest(
                        store, cfg, day=day, days=days, silent_days=silent_days, use_llm=False
                    )
                )
            return self._json({"ok": False, "error": "Not found"}, 404)

        def do_DELETE(self):
            path, qs = self._qs()
            if path == "/api/policies":
                chat = (qs.get("chat") or "").strip()
                if not chat:
                    return self._json({"ok": False, "error": "missing chat"}, 400)
                store.delete_policy(chat)
                return self._json({"ok": True})
            if path == "/api/sessions":
                chat = (qs.get("chat") or "").strip()
                if not chat:
                    return self._json({"ok": False, "error": "missing chat"}, 400)
                return self._json({"ok": True, "deleted": store.delete_session(chat)})
            if path == "/api/kb":
                src = (qs.get("source") or "").strip()
                if not src:
                    return self._json({"ok": False, "error": "missing source"}, 400)
                col = (qs.get("collection") or "").strip()
                return self._json({"ok": True, "deleted": kb.delete_source(store, src, collection=col, cfg=cfg)})
            return self._json({"ok": False, "error": "Not found"}, 404)

        def do_POST(self):
            path, _ = self._qs()
            raw = self._read_raw()
            if path == "/wechat-hook":
                secret = cfg.get("webhook_secret") or ""
                sig = self.headers.get("X-WXR-Signature") or ""
                if not verify_signature(raw, sig, secret):
                    return self._json({"ok": False, "error": "invalid webhook signature"}, 401)
                try:
                    ev = json.loads(raw.decode("utf-8") or "{}")
                except Exception as e:
                    return self._json({"ok": False, "error": f"bad json: {e}"}, 400)
                ev_hdr = self.headers.get("X-WXR-Event") or "message"
                return self._json(engine.ingest_webhook(ev, event_header=ev_hdr))

            try:
                body = json.loads(raw.decode("utf-8") or "{}") if raw else {}
            except Exception as e:
                return self._json({"ok": False, "error": f"bad json: {e}"}, 400)

            if path == "/api/policies":
                chat = (body.get("chat") or "").strip()
                mode = (body.get("mode") or "draft").strip()
                if not chat:
                    return self._json({"ok": False, "error": "缺 chat"}, 400)
                cols = _parse_collections_arg(body.get("kb_collections"))
                profile = body.get("profile")
                if profile is not None:
                    profile = str(profile).strip()
                skills = body.get("skills") if "skills" in body else None
                persona_prompt = (
                    body.get("persona_prompt")
                    if "persona_prompt" in body
                    else (body.get("persona") if "persona" in body else None)
                )
                try:
                    p = store.set_policy(
                        chat,
                        mode,
                        chat_name=body.get("chat_name") or "",
                        note=body.get("note") or "",
                        kb_collections=cols,
                        profile=profile,
                        skills=skills,
                        persona_prompt=persona_prompt,
                    )
                    return self._json({"ok": True, "policy": p})
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e)}, 400)

            if path.startswith("/api/drafts/") and path.endswith("/approve"):
                try:
                    did = int(path.split("/")[3])
                except Exception:
                    return self._json({"ok": False, "error": "bad draft id"}, 400)
                res = engine.approve_draft(did, edited_text=body.get("reply_text"), dry=bool(body.get("dry")))
                return self._json(res, 200 if res.get("ok") else 400)

            if path.startswith("/api/drafts/") and path.endswith("/reject"):
                try:
                    did = int(path.split("/")[3])
                except Exception:
                    return self._json({"ok": False, "error": "bad draft id"}, 400)
                res = engine.reject_draft(did)
                return self._json(res, 200 if res.get("ok") else 404)

            if path == "/api/approvals":
                tool_name = (body.get("tool_name") or "").strip()
                if not tool_name:
                    return self._json({"ok": False, "error": "缺 tool_name"}, 400)
                rec = engine.request_tool_approval(
                    tool_name=tool_name,
                    args=body.get("args") if isinstance(body.get("args"), dict) else {},
                    chat=(body.get("chat") or "").strip(),
                    reason=(body.get("reason") or "").strip(),
                )
                return self._json({"ok": True, "approval": rec})

            if path.startswith("/api/approvals/") and (path.endswith("/approve") or path.endswith("/reject")):
                try:
                    aid = int(path.split("/")[3])
                except Exception:
                    return self._json({"ok": False, "error": "bad approval id"}, 400)
                res = engine.resolve_tool_approval(
                    aid, approved=path.endswith("/approve"), note=(body.get("note") or "ui").strip()
                )
                return self._json(res, 200 if res.get("ok") else 404)

            if path == "/api/kb/ingest":
                col = (body.get("collection") or "default").strip() or "default"
                force = bool(body.get("force", False))
                if body.get("path"):
                    try:
                        return self._json({"ok": True, **kb.ingest_path(store, body["path"], collection=col, cfg=cfg, force=force)})
                    except Exception as e:
                        return self._json({"ok": False, "error": str(e)}, 400)
                src = (body.get("source") or "inline.md").strip()
                txt = body.get("text") or ""
                if not txt.strip():
                    return self._json({"ok": False, "error": "缺 path 或 text"}, 400)
                tags = body.get("tags") if isinstance(body.get("tags"), list) else None
                return self._json({
                    "ok": True,
                    **kb.ingest_inline(
                        store, src, txt, title=body.get("title") or src, collection=col, cfg=cfg, tags=tags, force=force
                    ),
                })

            if path == "/api/kb/reindex":
                return self._json(kb.reindex_kb(store, cfg=cfg))

            if path == "/api/kb/sync-chat":
                chat = (body.get("chat") or "").strip()
                if not chat:
                    return self._json({"ok": False, "error": "缺 chat"}, 400)
                res = memory_sync.sync_chat_memory(
                    store=store,
                    cfg=cfg,
                    wx=engine.wx,
                    chat=chat,
                    chat_name=(body.get("chat_name") or "").strip(),
                    limit=int(body.get("limit") or 40),
                    collection=(body.get("collection") or "memory").strip() or "memory",
                    use_llm=bool(body.get("use_llm", True)),
                )
                return self._json(res, 200 if res.get("ok") else 400)

            if path == "/api/personas/distill":
                chat = (body.get("chat") or "").strip()
                if not chat:
                    return self._json({"ok": False, "error": "缺 chat"}, 400)
                try:
                    res = persona_distill.distill_chat_persona(
                        store=store,
                        cfg=cfg,
                        wx=engine.wx,
                        chat=chat,
                        chat_name=(body.get("chat_name") or "").strip(),
                        target=(body.get("target") or "all").strip() or "all",
                        limit=int(body.get("limit") or 120),
                        file_path=(body.get("file_path") or "").strip(),
                        slug=(body.get("slug") or "").strip(),
                        collection=(body.get("collection") or "").strip(),
                        write_skill=bool(body.get("write_skill", True)),
                        bind_policy=bool(body.get("bind_policy", False)),
                        bind_mode=(body.get("bind_mode") or "draft").strip(),
                        base_skills=(body.get("base_skills") or "wechat-chat-core").strip(),
                        use_llm=bool(body.get("use_llm", True)),
                    )
                    return self._json(res, 200 if res.get("ok") else 400)
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)}, 400)

            if path == "/api/moods/scan":
                limit = int(body.get("limit") or 200)
                return self._json(mood_analyzer.scan_recent_events_mood(store, limit=limit))

            if path == "/api/moods/analyze":
                chat = (body.get("chat") or "").strip()
                if not chat:
                    return self._json({"ok": False, "error": "缺 chat"}, 400)
                try:
                    res = mood_analyzer.analyze_chat_mood_deep(
                        store=store,
                        cfg=cfg,
                        wx=engine.wx,
                        chat=chat,
                        chat_name=(body.get("chat_name") or "").strip(),
                        limit=int(body.get("limit") or 60),
                        use_llm=bool(body.get("use_llm", True)),
                    )
                    return self._json(res, 200 if res.get("ok") else 400)
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)}, 400)

            if path == "/api/digest/generate":
                try:
                    res = social_digest.generate_daily_digest(
                        store=store,
                        cfg=cfg,
                        day=(body.get("day") or "").strip(),
                        days=int(body.get("days") or 1),
                        silent_days=int(body.get("silent_days") or 14),
                        use_llm=bool(body.get("use_llm", True)),
                    )
                    return self._json(res)
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)}, 400)

            if path == "/api/recall":
                q = (body.get("query") or body.get("q") or "").strip()
                if not q:
                    return self._json({"ok": False, "error": "缺 query"}, 400)
                try:
                    res = social_digest.answer_recall_query(
                        store=store,
                        cfg=cfg,
                        query=q,
                        chat=(body.get("chat") or "").strip(),
                        limit=int(body.get("limit") or 20),
                        use_llm=bool(body.get("use_llm", True)),
                    )
                    return self._json(res)
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)}, 400)

            if path == "/api/kb/search":
                q = (body.get("q") or "").strip()
                if not q:
                    return self._json({"ok": False, "error": "缺 q"}, 400)
                cols = _parse_collections_arg(body.get("collections"))
                res = kb.search_with_meta(store, q, top_k=int(body.get("top_k") or 4), collections=cols, cfg=cfg)
                return self._json({"ok": True, **res})

            if path == "/api/simulate":
                chat = (body.get("chat") or "filehelper").strip()
                text = (body.get("text") or "").strip()
                if not text:
                    return self._json({"ok": False, "error": "缺 text"}, 400)
                draft = engine._process_turn(
                    {
                        "chat": chat,
                        "chat_name": body.get("chat_name") or chat,
                        "sender_name": body.get("sender_name") or chat,
                        "texts": [text],
                    },
                    force_dry=True,
                )
                return self._json({"ok": True, "result": draft})

            if path == "/api/bind-webhook":
                hook_url = f"http://{cfg.get('host', '127.0.0.1')}:{cfg.get('port', 9000)}/wechat-hook"
                r = engine.wx.bind_webhook(hook_url, secret=cfg.get("webhook_secret") or "")
                t = engine.wx.test_webhook() if r.get("ok") else {}
                return self._json({"ok": bool(r.get("ok")), "bind": r, "test": t})

            return self._json({"ok": False, "error": "Not found"}, 404)

    return Handler


def serve(cfg: dict[str, Any] | None = None, bind_webhook: bool = False):
    c = cfg or _cfg.load_config()
    engine = AssistantEngine(c)
    host = c.get("host", "127.0.0.1")
    port = int(c.get("port", 9000))
    srv = ThreadingHTTPServer((host, port), make_handler(engine))
    srv.daemon_threads = True
    kb_backend = (c.get("kb") or {}).get("backend") or "local"
    print(f"hermes-wx → http://{host}:{port}  (webhook: /wechat-hook, sendapi: {c.get('sendapi_url')})", flush=True)
    print(
        f"brain: {(c.get('brain') or {}).get('backend')} (hermes={brain.hermes_available(c)})  |  kb: {kb_backend}",
        flush=True,
    )
    if bind_webhook:
        r = engine.wx.bind_webhook(f"http://{host}:{port}/wechat-hook", secret=c.get("webhook_secret") or "")
        print("bind webhook:", "OK" if r.get("ok") else r, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
