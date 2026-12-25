"""HTTP server (:9000) for hermes-wx: Webhook receiver + Admin REST API + Console UI."""
from __future__ import annotations

import json
import pathlib
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import brain, config as _cfg, kb
from .engine import AssistantEngine, verify_signature

UI_DIR = pathlib.Path(__file__).resolve().parent / "ui"


def make_handler(engine: AssistantEngine):
    cfg = engine.cfg
    store = engine.store

    class Handler(BaseHTTPRequestHandler):
        server_version = "hermes-wx/0.1"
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
                return self._json({
                    "ok": True,
                    "port": cfg.get("port"),
                    "sendapi_url": cfg.get("sendapi_url"),
                    "wechat": wx_health,
                    "hermes_available": brain.hermes_available(cfg),
                    "backend": (cfg.get("brain") or {}).get("backend"),
                    "defaults": {
                        "dm": cfg.get("default_dm_mode"),
                        "group": cfg.get("default_group_mode"),
                        "debounce_sec": cfg.get("debounce_sec"),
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
            if path == "/api/events":
                return self._json({
                    "ok": True,
                    "events": store.recent_events(limit=int(qs.get("limit") or 60), chat=qs.get("chat", "")),
                })
            if path == "/api/kb":
                return self._json({"ok": True, "sources": store.list_kb_sources()})
            if path == "/api/friends":
                return self._json(engine.wx.friends(kind=qs.get("kind") or "all", q=qs.get("q") or "", limit=100))
            return self._json({"ok": False, "error": "Not found"}, 404)

        def do_DELETE(self):
            path, qs = self._qs()
            if path == "/api/policies":
                chat = (qs.get("chat") or "").strip()
                if not chat:
                    return self._json({"ok": False, "error": "missing chat"}, 400)
                store.delete_policy(chat)
                return self._json({"ok": True})
            if path == "/api/kb":
                src = (qs.get("source") or "").strip()
                if not src:
                    return self._json({"ok": False, "error": "missing source"}, 400)
                return self._json({"ok": True, "deleted": store.delete_kb_source(src)})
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
                try:
                    p = store.set_policy(chat, mode, chat_name=body.get("chat_name") or "", note=body.get("note") or "")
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

            if path == "/api/kb/ingest":
                if body.get("path"):
                    try:
                        return self._json({"ok": True, **kb.ingest_path(store, body["path"])})
                    except Exception as e:
                        return self._json({"ok": False, "error": str(e)}, 400)
                src = (body.get("source") or "inline.md").strip()
                txt = body.get("text") or ""
                if not txt.strip():
                    return self._json({"ok": False, "error": "缺 path 或 text"}, 400)
                return self._json({"ok": True, **kb.ingest_inline(store, src, txt, title=body.get("title") or src)})

            if path == "/api/kb/search":
                q = (body.get("q") or "").strip()
                if not q:
                    return self._json({"ok": False, "error": "缺 q"}, 400)
                return self._json({"ok": True, "hits": kb.search_kb(store, q, top_k=int(body.get("top_k") or 4))})

            if path == "/api/simulate":
                chat = (body.get("chat") or "filehelper").strip()
                text = (body.get("text") or "").strip()
                if not text:
                    return self._json({"ok": False, "error": "缺 text"}, 400)
                draft = engine._process_turn({
                    "chat": chat,
                    "chat_name": body.get("chat_name") or chat,
                    "sender_name": body.get("sender_name") or chat,
                    "texts": [text],
                })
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
    print(f"hermes-wx → http://{host}:{port}  (webhook: /wechat-hook, sendapi: {c.get('sendapi_url')})", flush=True)
    print(f"brain backend: {(c.get('brain') or {}).get('backend')}  (hermes_bin_found={brain.hermes_available(c)})", flush=True)
    if bind_webhook:
        r = engine.wx.bind_webhook(f"http://{host}:{port}/wechat-hook", secret=c.get("webhook_secret") or "")
        print("bind webhook:", "OK" if r.get("ok") else r, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
