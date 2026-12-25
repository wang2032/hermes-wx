"""Smoke and integration tests for hermes-wx (no running WeChat required)."""
from __future__ import annotations

import hashlib
import hmac
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hermes_wx import config as cfg_mod, kb, server  # noqa: E402
from hermes_wx.engine import AssistantEngine, verify_signature  # noqa: E402
from hermes_wx.store import Store  # noqa: E402
from hermes_wx.wechat import WeChatClient  # noqa: E402


class HermesWxCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(pathlib.Path(self.tmp.name) / "test.db")

    def test_kb_ingest_and_chinese_search(self):
        res = kb.ingest_path(self.store, str(ROOT / "knowledge"))
        self.assertGreaterEqual(res["files"], 1)
        self.assertGreaterEqual(res["chunks"], 1)

        hits = kb.search_kb(self.store, "羽毛球什么时候有空", top_k=2)
        self.assertTrue(hits)
        self.assertIn("周四或周六", hits[0]["content"])

    def test_webhook_hmac_debounce_policy_and_approval(self):
        sent_calls = []

        class MockSendApi(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps({"ok": True, "messages": []}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(n).decode() or "{}")
                sent_calls.append((self.path, payload))
                body = json.dumps({"ok": True, "via": "core", "local_id": 42}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        mock_wx_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockSendApi)
        mock_wx_port = mock_wx_srv.server_address[1]
        threading.Thread(target=mock_wx_srv.serve_forever, daemon=True).start()
        self.addCleanup(mock_wx_srv.server_close)
        self.addCleanup(mock_wx_srv.shutdown)

        cfg = cfg_mod.load_config()
        cfg["sendapi_url"] = f"http://127.0.0.1:{mock_wx_port}"
        cfg["webhook_secret"] = "123456"
        cfg["debounce_sec"] = 0.25
        cfg["brain"]["backend"] = "local"

        kb.ingest_path(self.store, str(ROOT / "knowledge"))
        eng = AssistantEngine(cfg, store=self.store, wx=WeChatClient(cfg["sendapi_url"]))
        eng.store.set_policy("wxid_auto", "auto", chat_name="自动测试友")

        app_srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(eng))
        app_port = app_srv.server_address[1]
        threading.Thread(target=app_srv.serve_forever, daemon=True).start()
        self.addCleanup(app_srv.server_close)
        self.addCleanup(app_srv.shutdown)

        def post_hook(ev, sig_secret="123456"):
            raw = json.dumps(ev, ensure_ascii=False).encode("utf-8")
            sig = "sha256=" + hmac.new(sig_secret.encode(), raw, hashlib.sha256).hexdigest()
            req = urllib.request.Request(
                f"http://127.0.0.1:{app_port}/wechat-hook",
                data=raw,
                headers={"Content-Type": "application/json", "X-WXR-Signature": sig},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())

        # Bad signature rejected
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            post_hook({"chat": "wxid_a", "text": "hi"}, sig_secret="wrong")
        self.assertEqual(ctx.exception.code, 401)
        ctx.exception.close()

        # Two rapid messages to draft DM get debounced into 1 draft
        post_hook({"chat": "wxid_dm1", "chat_name": "张三", "sender": "wxid_dm1", "sender_name": "张三",
                   "msg_type": 1, "kind": "文本", "new_msg_id": 101, "text": "在吗"})
        post_hook({"chat": "wxid_dm1", "chat_name": "张三", "sender": "wxid_dm1", "sender_name": "张三",
                   "msg_type": 1, "kind": "文本", "new_msg_id": 102, "text": "周六打羽毛球吗"})
        # Duplicate ignored
        st, dup = post_hook({"chat": "wxid_dm1", "sender": "wxid_dm1", "msg_type": 1, "new_msg_id": 102, "text": "dup"})
        self.assertEqual((st, dup["action"]), (200, "duplicate"))

        # Auto chat sends automatically after debounce
        post_hook({"chat": "wxid_auto", "chat_name": "自动测试友", "sender": "wxid_auto",
                   "msg_type": 1, "kind": "文本", "new_msg_id": 201, "text": "工作时间几点"})

        time.sleep(0.55)

        pending = self.store.list_drafts(status="pending")
        self.assertEqual(len(pending), 1)
        self.assertIn("在吗\n周六打羽毛球吗", pending[0]["trigger_text"])
        self.assertIn("周四或周六", pending[0]["reply_text"])

        auto_sent = self.store.list_drafts(status="auto_sent")
        self.assertEqual(len(auto_sent), 1)
        self.assertTrue(any(p[0] == "/api/send" and p[1]["chat"] == "wxid_auto" for p in sent_calls))

        # Approve pending draft via HTTP
        req = urllib.request.Request(
            f"http://127.0.0.1:{app_port}/api/drafts/{pending[0]['id']}/approve",
            data=json.dumps({}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            aj = json.loads(r.read())
        self.assertTrue(aj["ok"])
        self.assertEqual(aj["draft"]["status"], "sent")

        # UI served
        with urllib.request.urlopen(f"http://127.0.0.1:{app_port}/", timeout=5) as r:
            self.assertIn("Hermes-WX", r.read().decode())


if __name__ == "__main__":
    unittest.main()
