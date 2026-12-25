"""Smoke and integration tests for hermes-wx v0.2 (no running WeChat/Hermes/QMD required)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hermes_wx import brain, cli, config as cfg_mod, kb, server  # noqa: E402
from hermes_wx.engine import AssistantEngine, split_human_bubbles, split_message_chunks  # noqa: E402
from hermes_wx.kb_adapters.qmd_adapter import QmdKBAdapter  # noqa: E402
from hermes_wx.kb_pipeline import memory_sync, mood_analyzer, persona_distill, social_digest  # noqa: E402
from hermes_wx.kb_pipeline.chunker import chunk_hierarchical  # noqa: E402
from hermes_wx.store import Store  # noqa: E402
from hermes_wx.wechat import WeChatClient  # noqa: E402

sys.path.insert(0, str(ROOT / "integrations"))
from hermes_plugin_wxr_wechat import adapter as wxr_plugin  # noqa: E402


class HermesWxCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(pathlib.Path(self.tmp.name) / "test.db")

    def test_kb_ingest_and_chinese_search(self):
        sample_doc = pathlib.Path(self.tmp.name) / "faq.md"
        sample_doc.write_text(
            "# 测试知识库\n\n## 约球偏好\n- 羽毛球约球偏好：通常周四或周六晚上 19:00 后有空，偏好双打局。\n",
            encoding="utf-8",
        )
        res = kb.ingest_path(self.store, str(sample_doc))
        self.assertGreaterEqual(res["files"], 1)
        self.assertGreaterEqual(res["chunks"], 1)

        hits = kb.search_kb(self.store, "羽毛球什么时候有空", top_k=2)
        self.assertTrue(hits)
        self.assertIn("周四或周六", hits[0]["content"])

    def test_kb_namespace_isolation(self):
        kb.ingest_inline(self.store, "public_faq.md", "标准版对外报价为 199 元/月。", collection="public")
        kb.ingest_inline(self.store, "internal_cost.md", "内部底价仅 49 元，禁止外传。", collection="private")

        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "local"
        eng = AssistantEngine(cfg, store=self.store, wx=WeChatClient("http://127.0.0.1:1"))
        eng.store.set_policy("wxid_client", "draft", kb_collections=["public"], profile="readonly")

        draft = eng._process_turn(
            {"chat": "wxid_client", "chat_name": "外部客户", "sender_name": "客户A", "texts": ["报价多少"]},
            force_dry=True,
        )
        self.assertIn("199 元", draft["reply_text"])
        self.assertNotIn("49 元", draft["reply_text"])
        self.assertTrue(all(r["collection"] == "public" for r in draft["kb_refs"]))
        self.assertEqual(draft["trace"]["collections"], ["public"])

    def test_qmd_adapter_and_fallback(self):
        sample_json = json.dumps(
            [
                {
                    "docid": "q1",
                    "file": "notes/faq.md",
                    "title": "FAQ",
                    "score": 0.912,
                    "snippet": "支持每周四晚打羽毛球。",
                }
            ],
            ensure_ascii=False,
        )
        adapter = QmdKBAdapter({"bin": "qmd", "mode": "query"})
        with mock.patch("shutil.which", return_value="/usr/local/bin/qmd"), mock.patch(
            "subprocess.run"
        ) as mrun:
            mrun.return_value = mock.Mock(returncode=0, stdout=sample_json, stderr="")
            hits = adapter.search("羽毛球", top_k=3, collections=["public"])
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["collection"], "public")
            self.assertEqual(hits[0]["score"], 0.912)
            called_cmd = mrun.call_args[0][0]
            self.assertIn("-c", called_cmd)
            self.assertIn("public", called_cmd)

        # Fallback to local when qmd binary is missing
        kb.ingest_inline(self.store, "local.md", "周六晚上有空打球。", collection="default")
        cfg = cfg_mod.load_config()
        cfg["kb"]["backend"] = "qmd"
        cfg["kb"]["fallback_to_local"] = True
        with mock.patch("shutil.which", return_value=None):
            res = kb.search_with_meta(self.store, "周六打球", cfg=cfg)
        self.assertEqual(res["backend"], "hybrid-fts5 (fallback)")
        self.assertIn("FileNotFoundError", res["error"])
        self.assertTrue(res["hits"])

    def test_hermes_stream_json_resume_and_runs(self):
        jsonl = "\n".join([
            json.dumps({"type": "system", "subtype": "init", "model": "claude", "session_id": "sess-001"}),
            json.dumps({"type": "tool_use", "name": "kb_lookup", "tool_call_id": "tc1", "input": {"q": "时间"}}),
            json.dumps({"type": "tool_result", "name": "kb_lookup", "tool_call_id": "tc1", "output": "周四晚上", "duration_ms": 18, "is_error": False}),
            json.dumps({"type": "text", "text": "周四晚上"}),
            json.dumps({"type": "text", "text": "可以。"}),
            json.dumps({"type": "result", "session_id": "sess-001", "exit_code": 0, "text": "周四晚上可以。", "tokens": {"input": 100, "output": 12, "total": 112}, "duration_ms": 340}),
        ])
        parsed = brain.parse_stream_json(jsonl)
        self.assertEqual(parsed["session_id"], "sess-001")
        self.assertEqual(parsed["text"], "周四晚上可以。")
        self.assertEqual(len(parsed["tool_calls"]), 1)
        self.assertEqual(parsed["tool_calls"][0]["name"], "kb_lookup")
        self.assertEqual(parsed["tokens"]["total"], 112)

        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "hermes"
        cfg["brain"]["hermes_format"] = "stream-json"
        cfg["brain"]["use_resume"] = True

        eng = AssistantEngine(cfg, store=self.store, wx=WeChatClient("http://127.0.0.1:1"))
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "--resume" in cmd and "sess-001" in cmd and len(calls) == 2:
                # Simulate stale session on first resume attempt -> triggers transparent retry without --resume
                return mock.Mock(returncode=1, stdout="", stderr="session not found")
            sid = "sess-001" if len(calls) == 1 else "sess-002"
            out = "\n".join([
                json.dumps({"type": "system", "subtype": "init", "session_id": sid}),
                json.dumps({"type": "result", "session_id": sid, "exit_code": 0, "text": f"回复:{sid}", "tokens": {"total": 55}, "duration_ms": 120}),
            ])
            return mock.Mock(returncode=0, stdout=out, stderr="")

        with mock.patch("shutil.which", return_value="/usr/local/bin/hermes"), mock.patch("subprocess.run", side_effect=fake_run):
            d1 = eng._process_turn({"chat": "wxid_u1", "texts": ["你好"]}, force_dry=True)
            self.assertEqual(d1["reply_text"], "回复:sess-001")
            self.assertEqual(self.store.get_session("wxid_u1")["hermes_session_id"], "sess-001")

            d2 = eng._process_turn({"chat": "wxid_u1", "texts": ["再问一下"]}, force_dry=True)
            self.assertEqual(d2["reply_text"], "回复:sess-002")
            self.assertEqual(self.store.get_session("wxid_u1")["hermes_session_id"], "sess-002")
            self.assertIn("--resume", calls[1])
            self.assertNotIn("--resume", calls[2])

        runs = self.store.list_runs(chat="wxid_u1")
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0]["session_id"], "sess-002")

    def test_webhook_hmac_debounce_policy_approval_and_remote_control(self):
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

        kb.ingest_inline(
            self.store,
            "faq.md",
            "## 常用业务问答\n- 工作时间：周一至周五 09:30 - 18:30。\n- 羽毛球约球偏好：通常周四或周六晚上 19:00 后有空。\n",
            collection="default",
        )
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

        # /api/simulate on auto chat must NOT trigger real send
        before_sends = len(sent_calls)
        sim_req = urllib.request.Request(
            f"http://127.0.0.1:{app_port}/api/simulate",
            data=json.dumps({"chat": "wxid_auto", "text": "模拟测试"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(sim_req, timeout=5) as r:
            sim_res = json.loads(r.read())
        self.assertTrue(sim_res["ok"])
        self.assertEqual(sim_res["result"]["status"], "pending")
        self.assertEqual(len(sent_calls), before_sends)

        # Remote control via filehelper edits & approves the pending draft
        sim_id = sim_res["result"]["id"]
        _, rc = post_hook({
            "chat": "filehelper", "mine": True, "msg_type": 1, "new_msg_id": 301,
            "text": f"改 {sim_id}: 好的已收到，稍后联系",
        })
        self.assertEqual(rc["action"], f"remote-cmd:edit:{sim_id}")
        self.assertEqual(self.store.get_draft(sim_id)["status"], "sent")
        self.assertEqual(self.store.get_draft(sim_id)["reply_text"], "好的已收到，稍后联系")

        # Approve original pending draft via HTTP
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

        # New endpoints: /api/runs, /api/sessions, /api/policies
        with urllib.request.urlopen(f"http://127.0.0.1:{app_port}/api/runs", timeout=5) as r:
            rj = json.loads(r.read())
            self.assertGreaterEqual(len(rj["runs"]), 2)
        with urllib.request.urlopen(f"http://127.0.0.1:{app_port}/api/sessions", timeout=5) as r:
            sj = json.loads(r.read())
            self.assertTrue(sj["ok"])

        # UI served
        with urllib.request.urlopen(f"http://127.0.0.1:{app_port}/", timeout=5) as r:
            html = r.read().decode()
            self.assertIn("Hermes-WX", html)
            self.assertIn("执行轨迹", html)

    def test_hermes_cli_flags_and_profile_toolsets(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "hermes"
        cfg["brain"]["hermes_model"] = "deepseek-v4.1-flash"
        cfg["brain"]["hermes_base_url"] = "https://llm-api.blueneo.cloud/v1"
        cfg["brain"]["hermes_api_key"] = "tk-test"
        cfg["brain"]["hermes_reasoning"] = "low"
        cfg["brain"]["hermes_skills"] = "github"
        cfg["brain"]["hermes_max_turns"] = 3
        cfg["brain"]["hermes_accept_hooks"] = True
        cfg["brain"]["readonly_toolsets"] = "web"
        cfg["brain"]["assistant_toolsets"] = "web,terminal"

        eng = AssistantEngine(cfg, store=self.store, wx=WeChatClient("http://127.0.0.1:1"))
        eng.store.set_policy("wxid_boss", "draft", profile="assistant")
        seen_cmds = []

        def fake_hermes(cmd, **kwargs):
            seen_cmds.append(cmd)
            out = "\n".join([
                json.dumps({"type": "system", "subtype": "init", "session_id": "sess-flags"}),
                json.dumps({"type": "result", "session_id": "sess-flags", "exit_code": 0, "text": "收到"}),
            ])
            return mock.Mock(returncode=0, stdout=out, stderr="")

        with mock.patch("shutil.which", return_value="/usr/local/bin/hermes"), mock.patch("subprocess.run", side_effect=fake_hermes):
            eng._process_turn({"chat": "wxid_guest", "texts": ["你好"]}, force_dry=True)
            eng._process_turn({"chat": "wxid_boss", "texts": ["帮查下"]}, force_dry=True)

        self.assertEqual(len(seen_cmds), 2)
        guest_cmd, boss_cmd = seen_cmds
        self.assertIn("--accept-hooks", guest_cmd)
        self.assertIn("--reasoning", guest_cmd)
        self.assertIn("--skills", guest_cmd)
        self.assertIn("--max-turns", guest_cmd)
        self.assertEqual(guest_cmd[guest_cmd.index("--provider") + 1], "custom")
        self.assertEqual(guest_cmd[guest_cmd.index("--base-url") + 1], "https://llm-api.blueneo.cloud/v1")
        self.assertEqual(guest_cmd[guest_cmd.index("--api-key") + 1], "tk-test")
        self.assertNotIn("--source", guest_cmd)
        self.assertEqual(guest_cmd[guest_cmd.index("--toolsets") + 1], "web")
        self.assertEqual(boss_cmd[boss_cmd.index("--toolsets") + 1], "web,terminal")

    def test_per_chat_serialization_chunking_notify_and_approvals(self):
        # Chunking preserves paragraph boundaries under max_chars
        long_msg = ("第一段内容。" * 40) + "\n\n" + ("第二段内容。" * 40)
        parts = split_message_chunks(long_msg, max_chars=260)
        self.assertGreaterEqual(len(parts), 2)
        self.assertTrue(all(len(p) <= 260 for p in parts))

        # Per-chat serialization: two concurrent turns on the same chat cannot overlap
        active = 0
        max_concurrent = 0
        lock = threading.Lock()
        sent_to_wx = []

        class DummyWx:
            def recent_messages(self, chat, limit=10):
                return {"ok": True, "messages": []}

            def send_text(self, chat, text, via="core", dry=False):
                sent_to_wx.append((chat, text))
                return {"ok": True, "local_id": len(sent_to_wx)}

        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "local"
        cfg["notify_control_chat"] = True
        eng = AssistantEngine(cfg, store=self.store, wx=DummyWx())  # type: ignore[arg-type]

        orig_gen = brain.generate_reply

        def slow_gen(*args, **kwargs):
            nonlocal active, max_concurrent
            with lock:
                active += 1
                max_concurrent = max(max_concurrent, active)
            time.sleep(0.08)
            with lock:
                active -= 1
            return orig_gen(*args, **kwargs)

        with mock.patch("hermes_wx.brain.generate_reply", side_effect=slow_gen):
            t1 = threading.Thread(target=eng._process_turn, args=({"chat": "wxid_race", "texts": ["hi1"]},))
            t2 = threading.Thread(target=eng._process_turn, args=({"chat": "wxid_race", "texts": ["hi2"]},))
            t1.start()
            t2.start()
            t1.join()
            t2.join()

        self.assertEqual(max_concurrent, 1)
        # notify_control_chat pushed draft notifications to filehelper
        self.assertTrue(any(c == "filehelper" and "新草稿 #" in txt for c, txt in sent_to_wx))

        # High-risk tool approval gate + remote allow via filehelper
        ap = eng.request_tool_approval("group_broadcast", {"count": 12}, chat="wxid_all", reason="群发提醒")
        self.assertEqual(ap["status"], "pending")
        self.assertTrue(any(c == "filehelper" and f"#A{ap['id']}" in txt for c, txt in sent_to_wx))

        res = eng.ingest_webhook({
            "chat": "filehelper", "mine": True, "msg_type": 1, "new_msg_id": 9901,
            "text": f"放行 A{ap['id']}",
        })
        self.assertEqual(res["action"], f"remote-cmd:allow-tool:{ap['id']}")
        self.assertEqual(eng.store.get_approval(ap["id"])["status"], "approved")

    def test_wxr_wechat_plugin_helpers_and_install(self):
        self.assertEqual(wxr_plugin.should_skip_event({"chat": "gh_123", "text": "hi"}), "official_account")
        self.assertEqual(wxr_plugin.should_skip_event({"chat": "wxid_1", "mine": True, "text": "hi"}), "self_message")
        norm = wxr_plugin.normalize_wxr_event({
            "chat": "123@chatroom", "chat_name": "测试群", "sender": "wxid_u", "sender_name": "小明",
            "text": "你好", "msg_type": 1, "new_msg_id": 77,
        })
        self.assertTrue(norm["is_group"])
        self.assertEqual(norm["chat_id"], "123@chatroom")
        self.assertEqual(norm["message_id"], "77")

        # install-plugin helper creates symlink cleanly in target hermes home
        res = cli._install_hermes_plugin(self.tmp.name)
        self.assertTrue(res["ok"])
        self.assertTrue((pathlib.Path(self.tmp.name) / "plugins" / "wxr_wechat" / "plugin.yaml").is_file())

    def test_group_member_policy_override(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "local"
        cfg["debounce_sec"] = 0
        eng = AssistantEngine(cfg, store=self.store, wx=WeChatClient("http://127.0.0.1:1"))
        eng.store.set_policy("50350806261@chatroom/wxid_vip", "draft", profile="readonly")

        r1 = eng.ingest_webhook({
            "chat": "50350806261@chatroom", "sender": "wxid_other",
            "msg_type": 1, "new_msg_id": 1, "text": "大家好",
        })
        self.assertEqual(r1["action"], "ignored")

        r2 = eng.ingest_webhook({
            "chat": "50350806261@chatroom", "sender": "wxid_vip",
            "msg_type": 1, "new_msg_id": 2, "text": "在吗",
        })
        self.assertEqual(r2["action"], "buffered:draft")
        self.assertEqual(len(self.store.list_drafts(status="pending")), 1)

    def test_auto_mode_never_sends_fallback_on_model_error(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "hermes"
        cfg["brain"]["hermes_model"] = "glm-5.3-flash"
        cfg["brain"]["hermes_fallback_models"] = []
        cfg["brain"]["fallback_to_openai"] = False
        sent = []

        class DummyWx:
            def recent_messages(self, chat, limit=10):
                return {"ok": True, "messages": []}

            def send_text(self, chat, text, via="core", dry=False):
                sent.append((chat, text))
                return {"ok": True}

        eng = AssistantEngine(cfg, store=self.store, wx=DummyWx())  # type: ignore[arg-type]
        eng.store.set_policy("wxid_vip", "auto")

        with mock.patch("shutil.which", return_value="/usr/local/bin/hermes"), mock.patch(
            "subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="HTTP 404: No available channel")
        ):
            d = eng._process_turn({"chat": "wxid_vip", "texts": ["你是谁啊"]})

        # Fallback reply must stay in pending draft and NEVER auto-send
        self.assertEqual(d["status"], "pending")
        self.assertIn("fallback", d["backend"])
        self.assertEqual(sent, [])

    def test_hermes_error_aggregation_and_openai_fallback(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "hermes"
        cfg["brain"]["hermes_model"] = "glm-5.3-flash"
        cfg["brain"]["hermes_fallback_models"] = ["backup-model"]
        cfg["brain"]["fallback_to_openai"] = True
        cfg["brain"]["openai_base_url"] = "https://maas-test.10rig.com/v1"
        cfg["brain"]["openai_api_key"] = "sk-test"
        cfg["brain"]["openai_model"] = "glm-5.3-flash"

        # 1. Hermes fails -> falls back transparently to direct OpenAI-compat on glm-5.3-flash
        with mock.patch("shutil.which", return_value="/usr/local/bin/hermes"), mock.patch(
            "subprocess.run", side_effect=[
                mock.Mock(returncode=1, stdout="", stderr="primary timeout"),
                mock.Mock(returncode=1, stdout="", stderr="backup 404"),
            ]
        ), mock.patch(
            "hermes_wx.brain._run_openai_compat",
            return_value={"text": "好的，马上看下", "backend": "openai:glm-5.3-flash", "session_id": "", "tool_calls": [], "tokens": {"total": 20}, "duration_ms": 120},
        ) as moa:
            res = brain.generate_reply(cfg, "wxid_u", "好友", "好友", "在吗", [])
        self.assertEqual(res["text"], "好的，马上看下")
        self.assertEqual(res["backend"], "openai:glm-5.3-flash (hermes->openai)")
        self.assertEqual(res["error"], "")
        moa.assert_called_once()

        # 2. Both Hermes and OpenAI fail -> primary + backup errors are preserved together
        with mock.patch("shutil.which", return_value="/usr/local/bin/hermes"), mock.patch(
            "subprocess.run", side_effect=[
                mock.Mock(returncode=1, stdout="", stderr="primary timeout"),
                mock.Mock(returncode=1, stdout="", stderr="backup 404"),
            ]
        ), mock.patch("hermes_wx.brain._run_openai_compat", side_effect=RuntimeError("oa 502")):
            res2 = brain.generate_reply(cfg, "wxid_u", "好友", "好友", "在吗", [])
        self.assertIn("fallback", res2["backend"])
        self.assertIn("glm-5.3-flash", res2["error"])
        self.assertIn("primary timeout", res2["error"])
        self.assertIn("backup-model", res2["error"])
        self.assertIn("oa 502", res2["error"])

    def test_kb_pipeline_siyuan_overlap_incremental_and_fts5_hybrid(self):
        # 1. Hierarchical chunker preserves heading breadcrumbs & overlap
        long_md = "---\ntitle: 产品手册\ntags: [vip, pricing]\n---\n# 总览\n## 报价体系\n" + ("标准报价 299 元/月，含全套客服支持。" * 25) + "\n\n" + ("企业版支持私有化部署，具体请联系架构师。" * 10)
        r1 = kb.ingest_inline(self.store, "manual.md", long_md, collection="sales")
        self.assertGreaterEqual(r1["chunks"], 2)
        self.assertEqual(r1["doc_type"], "markdown")

        # 2. Second ingest with identical content skips re-indexing
        r2 = kb.ingest_inline(self.store, "manual.md", long_md, collection="sales")
        self.assertTrue(r2.get("skipped"))

        # 3. Chunks carry heading_path & neighbor expansion
        hits = kb.search_kb(self.store, "私有化部署", top_k=2, collections=["sales"])
        self.assertTrue(hits)
        self.assertIn("报价体系", hits[0]["heading_path"])
        self.assertTrue(hits[0]["neighbor_before"] or hits[0]["neighbor_after"])

        # 4. SiYuan .sy JSON parser
        sy_doc = {
            "Type": "NodeDocument",
            "Properties": {"title": "思源项目备忘"},
            "Children": [
                {"Type": "NodeHeading", "HeadingLevel": 2, "Children": [{"Type": "NodeText", "Data": "交付规范"}]},
                {"Type": "NodeParagraph", "Children": [{"Type": "NodeText", "Data": "所有对外交付必须包含完整测试报告。"}]},
            ],
        }
        sy_path = pathlib.Path(self.tmp.name) / "note.sy"
        sy_path.write_text(json.dumps(sy_doc, ensure_ascii=False), encoding="utf-8")
        ing_sy = kb.ingest_path(self.store, str(sy_path), collection="siyuan")
        self.assertEqual(ing_sy["files"], 1)
        sy_hits = kb.search_kb(self.store, "测试报告", collections=["siyuan"])
        self.assertTrue(sy_hits)
        self.assertEqual(sy_hits[0]["title"], "交付规范")

    def test_kb_hybrid_vector_rrf_and_chat_memory_sync(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "local"
        cfg["kb"]["embeddings"] = {
            "enabled": True,
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "sk-embed",
            "model": "text-embedding-3-small",
        }

        def fake_embed(self_cli, texts, batch_size=32):
            out = []
            for t in texts:
                if "羽毛球" in t or "运动" in t:
                    out.append([1.0, 0.0, 0.0])
                elif "报销" in t or "财务" in t:
                    out.append([0.0, 1.0, 0.0])
                else:
                    out.append([0.0, 0.0, 1.0])
            return out

        with mock.patch("hermes_wx.kb_pipeline.embeddings.EmbeddingClient.embed_texts", new=fake_embed):
            kb.ingest_inline(self.store, "sport.md", "周末约球去汉跃馆打羽毛球。", collection="life", cfg=cfg)
            kb.ingest_inline(self.store, "finance.md", "每月5号前提交差旅报销单。", collection="work", cfg=cfg)
            # Semantic-only query ("运动") finds "羽毛球" even with 0 keyword overlap!
            res = kb.search_with_meta(self.store, "运动", top_k=2, cfg=cfg)
            self.assertEqual(res["backend"], "hybrid-fts5+vec")
            self.assertTrue(res["hits"])
            self.assertIn("羽毛球", res["hits"][0]["content"])
            self.assertGreater(res["hits"][0]["vec_score"], 0.9)

        # Chat-to-KB memory extraction from events
        self.store.record_event({"chat": "wxid_friend", "sender_name": "老王", "text": "下周三下午三点在软件园咖啡厅见"}, action="enqueue:draft")
        with mock.patch("hermes_wx.config.data_dir", return_value=pathlib.Path(self.tmp.name)):
            mem_res = memory_sync.sync_chat_memory(
                self.store, cfg, wx=None, chat="wxid_friend", chat_name="老王", collection="memory", use_llm=False
            )
        self.assertTrue(mem_res["ok"])
        self.assertEqual(mem_res["collection"], "memory")
        mem_hits = kb.search_kb(self.store, "软件园咖啡厅", collections=["memory"])
        self.assertTrue(mem_hits)

    def test_image_message_vision_and_smart_no_reply(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "hermes"
        cfg["debounce_sec"] = 0
        cfg["smart_silence"] = True
        cfg["enable_image_vision"] = True
        sent = []
        decode_calls = []

        class MockWx:
            def recent_messages(self, chat, limit=15):
                return {"ok": True, "messages": [{"ts": 1700000000, "mine": False, "from_name": "小明", "text": "刚才拍了张菜单"}]}

            def decode_media(self, md5="", path="", kind="image", return_b64=True):
                decode_calls.append(md5)
                return {"ok": True, "mime": "image/jpeg", "output_b64": "AQID"}

            def send_text(self, chat, text, via="core", dry=False):
                sent.append((chat, text))
                return {"ok": True, "local_id": 1}

        eng = AssistantEngine(cfg, store=self.store, wx=MockWx())  # type: ignore[arg-type]
        eng.store.set_policy("wxid_img", "auto")

        # 1. Image message decoded -> described -> replied
        with mock.patch(
            "hermes_wx.brain.describe_image",
            return_value={"ok": True, "text": "一家川菜馆菜单，麻婆豆腐28元", "model": "glm-5.3-flash", "error": ""},
        ), mock.patch(
            "hermes_wx.brain.generate_reply",
            return_value={"text": "麻婆豆腐28元挺实惠，就点这个吧！", "backend": "hermes:stream-json", "error": "", "session_id": "s1", "tool_calls": [], "tokens": {}, "duration_ms": 100},
        ):
            r1 = eng.ingest_webhook({
                "chat": "wxid_img", "sender": "wxid_img", "sender_name": "小明",
                "msg_type": 3, "kind": "图片", "new_msg_id": 5001,
                "text": '<msg><img md5="aabbccddeeff00112233445566778899" /></msg>',
            })
        self.assertEqual(r1["action"], "buffered:auto")
        self.assertEqual(decode_calls, ["aabbccddeeff00112233445566778899"])
        self.assertEqual(len(sent), 1)
        self.assertIn("麻婆豆腐28元", sent[0][1])

        # 2. Trivial filler -> Hermes returns [NO_REPLY] -> NO message sent, NO pending draft created
        with mock.patch(
            "hermes_wx.brain.generate_reply",
            return_value={"text": "[NO_REPLY]", "backend": "hermes:stream-json", "error": "", "session_id": "s1", "tool_calls": [], "tokens": {}, "duration_ms": 80},
        ):
            r2 = eng._process_turn({"chat": "wxid_img", "sender": "wxid_img", "texts": ["哈哈哈"]})
        self.assertEqual(r2["action"], "no_reply")
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(self.store.list_drafts(status="pending")), 0)
        runs = self.store.list_runs(chat="wxid_img")
        self.assertEqual(runs[0]["reply_text"], "[NO_REPLY]")

        # 3. Failed image decode + accompanying text must stay pending (not auto-sent)
        with mock.patch.object(
            MockWx, "decode_media", return_value={"ok": False, "error": "aes_key mismatch"}
        ), mock.patch(
            "hermes_wx.brain.generate_reply",
            return_value={"text": "我看不到图", "backend": "hermes:stream-json", "error": "", "session_id": "s1", "tool_calls": [], "tokens": {}, "duration_ms": 50},
        ), mock.patch("time.sleep"):
            r3 = eng.ingest_webhook({
                "chat": "wxid_img", "sender": "wxid_img", "sender_name": "小明",
                "msg_type": 3, "kind": "图片", "new_msg_id": 5002,
                "text": '<msg><img md5="11111111111111111111111111111111" /></msg>',
            })
        self.assertEqual(r3["action"], "buffered:auto")
        self.assertEqual(len(sent), 1)
        pending = self.store.list_drafts(status="pending")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["trace"]["images"]["errors"], ["aes_key mismatch"])

    def test_up_cli_wxr_root_discovery(self):
        wxr_sibling = ROOT.parent / "wechat-macos-reverse"
        if wxr_sibling.is_dir():
            self.assertEqual(cli._find_wxr_root(), wxr_sibling.resolve())
        with self.assertRaises(FileNotFoundError):
            cli._find_wxr_root("/nonexistent/wxr_path")

    def test_per_chat_and_sender_skills_and_persona_routing(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "hermes"
        cfg["brain"]["hermes_skills"] = "wechat-chat-core"
        cfg["brain"]["default_dm_skills"] = "wechat-chat-core,wechat-social-eq"
        cfg["brain"]["default_group_skills"] = "wechat-chat-core,wechat-humor-banter"
        cfg["kb"]["default_dm_collections"] = ["default", "social_eq"]
        cfg["kb"]["default_group_collections"] = ["memes"]
        cfg["debounce_sec"] = 0

        class DummyWx:
            def recent_messages(self, chat, limit=15):
                return {"ok": True, "messages": []}

        eng = AssistantEngine(cfg, store=self.store, wx=DummyWx())  # type: ignore[arg-type]

        # 1. Default DM vs Group routing
        self.assertEqual(eng.resolve_skills("wxid_someone"), "wechat-chat-core,wechat-social-eq")
        self.assertEqual(eng.resolve_skills("999@chatroom", sender="wxid_a"), "wechat-chat-core,wechat-humor-banter")

        # 2. Group-level policy + per-sender override stack cleanly
        eng.store.set_policy(
            "999@chatroom",
            "draft",
            kb_collections=["memes", "persona_999"],
            skills="wechat-chat-core, wechat-humor-banter, wechat-chat-core",
            persona_prompt="老友吹水群：说话随意点，适当玩梗。",
        )
        eng.store.set_policy(
            "999@chatroom/wxid_boss",
            "draft",
            persona_prompt="群里遇到老板发言：收起吐槽，保持稳重尊重。",
            skills="wechat-chat-core,wechat-social-eq",
            kb_collections=["social_eq"],
        )
        # Other member inherits group skills/collections/persona
        self.assertEqual(eng.resolve_skills("999@chatroom", sender="wxid_buddy"), "wechat-chat-core,wechat-humor-banter")
        self.assertEqual(eng.resolve_collections("999@chatroom", sender="wxid_buddy"), ["memes", "persona_999"])
        self.assertEqual(eng.resolve_persona_prompt("999@chatroom", sender="wxid_buddy"), "老友吹水群：说话随意点，适当玩梗。")

        # Specific sender overrides skills/collections and stacks persona
        self.assertEqual(eng.resolve_skills("999@chatroom", sender="wxid_boss"), "wechat-chat-core,wechat-social-eq")
        self.assertEqual(eng.resolve_collections("999@chatroom", sender="wxid_boss"), ["social_eq"])
        boss_persona = eng.resolve_persona_prompt("999@chatroom", sender="wxid_boss")
        self.assertIn("老友吹水群", boss_persona)
        self.assertIn("老板发言", boss_persona)

        # 3. Updating mode preserves skills/persona when omitted, and clears when "" passed
        eng.store.set_policy("999@chatroom", "auto")
        pol = eng.store.get_policy("999@chatroom")
        self.assertEqual(pol["skills"], "wechat-chat-core,wechat-humor-banter")
        self.assertIn("老友吹水群", pol["persona_prompt"])
        eng.store.set_policy("999@chatroom", "draft", skills="", persona_prompt="")
        pol2 = eng.store.get_policy("999@chatroom")
        self.assertEqual(pol2["skills"], "")
        self.assertEqual(pol2["persona_prompt"], "")

        # 4. End-to-end _process_turn passes --skills and persona_prompt to hermes CLI & trace
        captured_cmds = []
        captured_prompts = []

        def fake_subproc(cmd, input="", **kwargs):
            captured_cmds.append(cmd)
            captured_prompts.append(input)
            out = json.dumps({"type": "result", "session_id": "s_boss", "text": "好的老板，这块我马上核对一下。"})
            return mock.Mock(returncode=0, stdout=out, stderr="")

        with mock.patch("shutil.which", return_value="/usr/local/bin/hermes"), mock.patch(
            "subprocess.run", side_effect=fake_subproc
        ):
            res = eng._process_turn(
                {
                    "chat": "999@chatroom",
                    "chat_name": "吹水群",
                    "sender": "wxid_boss",
                    "sender_name": "张总",
                    "texts": ["这个方案今天能给个准信吗"],
                }
            )
        self.assertEqual(res["status"], "pending")
        self.assertEqual(res["trace"]["skills"], "wechat-chat-core,wechat-social-eq")
        self.assertIn("老板发言", res["trace"]["persona_prompt"])
        self.assertIn("--skills", captured_cmds[0])
        s_idx = captured_cmds[0].index("--skills")
        self.assertEqual(captured_cmds[0][s_idx + 1], "wechat-chat-core,wechat-social-eq")
        self.assertIn("## 当前会话专属人设与风格要求", captured_prompts[0])
        self.assertIn("老板发言", captured_prompts[0])

    def test_persona_distill_fingerprint_llm_and_auto_bind(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "hermes"

        sample_msgs = [
            {"ts": 1700000010, "mine": True, "from": "me", "from_name": "我", "text": "笑死 我刚吃完夜宵"},
            {"ts": 1700000020, "mine": False, "from": "wxid_a", "from_name": "老李", "text": "又点烧烤了？"},
            {"ts": 1700000030, "mine": True, "from": "me", "from_name": "我", "text": "确实 烧烤才是深夜灵魂哈哈"},
            {"ts": 1700000040, "mine": True, "from": "me", "from_name": "我", "text": "明晚去不去打球"},
            {"ts": 1700000050, "mine": False, "from": "wxid_a", "from_name": "老李", "text": "看下班早不早呗"},
        ]

        class MockWx:
            def recent_messages(self, chat, limit=120):
                return {"ok": True, "messages": sample_msgs}

        fake_llm_json = json.dumps(
            {
                "persona_prompt": "和老李吹水时用超短口语，不加句号，爱用“笑死/确实/哈哈”，夜宵打球话题随便接。",
                "kb_markdown": "## 关系定位与称呼\n熟人损友，互称直接。\n\n## 群内黑话与常见梗\n常聊深夜烧烤与下班打球。",
                "skill_body": "# 老李吹水风格\n- 短句不加句号。\n- 示例：笑死 这点还没睡",
            },
            ensure_ascii=False,
        )

        tmp_home = pathlib.Path(self.tmp.name) / "hermes_home"
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(tmp_home)}), mock.patch(
            "hermes_wx.kb_pipeline.persona_distill._personas_dir",
            return_value=pathlib.Path(self.tmp.name) / "personas",
        ), mock.patch(
            "hermes_wx.brain.generate_reply",
            return_value={"text": f"```json\n{fake_llm_json}\n```", "backend": "hermes:stream-json", "error": ""},
        ):
            res = persona_distill.distill_chat_persona(
                store=self.store,
                cfg=cfg,
                wx=MockWx(),  # type: ignore[arg-type]
                chat="888@chatroom",
                chat_name="夜宵小分队",
                target="me",
                bind_policy=True,
                bind_mode="draft",
                use_llm=True,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["messages_analyzed"], 3)
        self.assertIn("哈哈", res["fingerprint"]["top_fillers"])
        self.assertTrue(pathlib.Path(res["kb_file"]).is_file())
        self.assertTrue(pathlib.Path(res["skill_file"]).is_file())
        skill_txt = pathlib.Path(res["skill_file"]).read_text(encoding="utf-8")
        self.assertIn("老李吹水风格", skill_txt)

        # KB collection ingested & searchable
        hits = kb.search_kb(self.store, "深夜烧烤", collections=[res["collection"]])
        self.assertTrue(hits)

        # Auto-bound policy includes base + distilled skill + isolated collection + persona_prompt
        pol = self.store.get_policy("888@chatroom")
        self.assertIsNotNone(pol)
        self.assertIn(res["slug"], pol["skills"])
        self.assertIn("wechat-chat-core", pol["skills"])
        self.assertIn(res["collection"], pol["kb_collections"])
        self.assertIn("笑死", pol["persona_prompt"])

    def test_realtime_and_daily_mood_radar_api(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "local"
        cfg["debounce_sec"] = 0
        eng = AssistantEngine(cfg, store=self.store, wx=WeChatClient("http://127.0.0.1:1"))

        # Even an ignored group/DM still records real-time mood snapshots
        eng.ingest_webhook({
            "chat": "wxid_friend_tired",
            "chat_name": "小林",
            "sender": "wxid_friend_tired",
            "sender_name": "小林",
            "msg_type": 1,
            "new_msg_id": 8801,
            "text": "加班到现在好累，明天还要交ddl急死了",
        })
        eng.ingest_webhook({
            "chat": "wxid_friend_happy",
            "chat_name": "阿凯",
            "sender": "wxid_friend_happy",
            "sender_name": "阿凯",
            "msg_type": 1,
            "new_msg_id": 8802,
            "text": "哈哈哈笑死我了，周末去吃火锅太爽了",
        })

        latest = self.store.list_latest_moods()
        self.assertEqual(len(latest), 2)
        tired_rec = next(x for x in latest if x["chat"] == "wxid_friend_tired")
        happy_rec = next(x for x in latest if x["chat"] == "wxid_friend_happy")
        self.assertLess(tired_rec["valence"], 0)
        self.assertGreaterEqual(tired_rec["stress"], 45)
        self.assertGreater(happy_rec["valence"], 25)
        self.assertEqual(happy_rec["mood"], "开心/松弛")

        ov = self.store.mood_overview()
        self.assertEqual(ov["active_chats"], 2)
        self.assertGreaterEqual(ov["alert_chats"], 1)

        # Prompt hint picks up stressed friend automatically
        hint = mood_analyzer.build_mood_context_hint(self.store, "wxid_friend_tired")
        self.assertIn("不要硬抖机灵", hint)

        # HTTP /api/moods and /api/moods/analyze work cleanly
        app_srv = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(eng))
        port = app_srv.server_address[1]
        threading.Thread(target=app_srv.serve_forever, daemon=True).start()
        self.addCleanup(app_srv.server_close)
        self.addCleanup(app_srv.shutdown)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/moods?chat=wxid_friend_tired", timeout=5) as r:
            mdata = json.loads(r.read())
        self.assertTrue(mdata["ok"])
        self.assertEqual(len(mdata["latest"]), 2)
        self.assertTrue(mdata["daily_series"])
        self.assertTrue(mdata["timeline"])
        self.assertIn("dynamics", mdata)

    def test_mood_decay_dynamics_digest_drift_and_recall(self):
        cfg = cfg_mod.load_config()
        cfg["brain"]["backend"] = "local"
        cfg["debounce_sec"] = 0
        now = int(time.time())

        # 1. Time decay: 48h-old stressed mood decays so it does NOT stay red alert
        self.store.record_mood_snapshot(
            chat="wxid_old_stress",
            chat_name="老周",
            mood="焦虑/承压",
            intent="催促/同步",
            valence=-50,
            energy=55,
            stress=85,
            warmth=45,
            ts=now - 48 * 3600,
        )
        old_latest = self.store.latest_mood_for_chat("wxid_old_stress")
        self.assertIsNotNone(old_latest)
        self.assertFalse(old_latest["is_alert"])
        self.assertLess(old_latest["effective_stress"], 25)

        # 2. Bidirectional dynamics, unanswered follow-ups, silence drift, and fuzzy recall
        self.store.record_event({
            "chat": "wxid_pal", "chat_name": "小陈", "sender": "wxid_pal", "sender_name": "小陈",
            "ts": now - 600, "mine": False, "text": "笑死 周末去不去吃火锅？",
        }, action="enqueue:draft")
        self.store.record_event({
            "chat": "wxid_pal", "chat_name": "小陈", "sender": "me", "sender_name": "我",
            "ts": now - 480, "mine": True, "text": "可以呀 回头我确认下周六几点有空",
        }, action="ignore-mine")
        self.store.record_event({
            "chat": "wxid_pal", "chat_name": "小陈", "sender": "wxid_pal", "sender_name": "小陈",
            "ts": now - 120, "mine": False, "text": "好嘞 那下周去杭州出差前碰个面吗？",
        }, action="enqueue:draft")

        # Quiet friend from 20 days ago triggers drift alert
        for k in range(3):
            self.store.record_event({
                "chat": "wxid_quiet", "chat_name": "老同学阿哲", "sender": "wxid_quiet", "sender_name": "阿哲",
                "ts": now - 20 * 86400 + k * 60, "mine": False, "text": f"最近在忙啥呀 {k}",
            }, action="enqueue:ignore")

        dyn = mood_analyzer.compute_chat_dynamics(self.store, "wxid_pal", days=14)
        self.assertEqual(dyn["total_msgs"], 3)
        self.assertEqual(dyn["mine_msgs"], 1)
        self.assertEqual(dyn["other_msgs"], 2)
        self.assertEqual(dyn["bubbles"][0]["intent"], "邀约/约局")
        self.assertIn("幽默", dyn["radar"])

        dig = social_digest.generate_daily_digest(self.store, cfg, days=3, silent_days=14, use_llm=False)
        self.assertTrue(any(f["chat"] == "wxid_pal" and f["kind"] == "未回复询问" for f in dig["followups"]))
        self.assertTrue(any(f["chat"] == "wxid_pal" and f["kind"] == "我方待办承诺" for f in dig["followups"]))
        self.assertTrue(any(d["chat"] == "wxid_quiet" and d["silent_days"] >= 19.9 for d in dig["drift_alerts"]))

        # Fuzzy recall via module and remote filehelper command
        rec = social_digest.answer_recall_query(self.store, cfg, "谁说过杭州出差", use_llm=False)
        self.assertTrue(rec["hits"])
        self.assertIn("小陈", rec["answer"])

        sent_fc = []

        class DummyWx:
            def send_text(self, chat, text, via="core", dry=False):
                sent_fc.append((chat, text))
                return {"ok": True}

        eng = AssistantEngine(cfg, store=self.store, wx=DummyWx())  # type: ignore[arg-type]
        r_dig = eng.ingest_webhook({"chat": "filehelper", "mine": True, "msg_type": 1, "new_msg_id": 9910, "text": "今日简报"})
        r_rec = eng.ingest_webhook({"chat": "filehelper", "mine": True, "msg_type": 1, "new_msg_id": 9911, "text": "谁说过 杭州出差"})
        self.assertEqual(r_dig["action"], "remote-cmd:digest")
        self.assertTrue(r_rec["action"].startswith("remote-cmd:recall:"))
        self.assertTrue(any("未回复询问" in txt or "活跃会话" in txt for _, txt in sent_fc))
        self.assertTrue(any("杭州出差" in txt for _, txt in sent_fc))

        # WeChat XML quote-reply (type=57) extracts <title>, while <sysmsg> and <emoji> XML are ignored cleanly
        self.assertEqual(
            mood_analyzer.clean_wechat_text('<?xml version="1.0"?><msg><appmsg><title>周三能来打球吗</title><type>57</type></appmsg></msg>'),
            "周三能来打球吗",
        )
        self.assertEqual(mood_analyzer.clean_wechat_text('<sysmsg type="sysmsgtemplate"><plain/></sysmsg>'), "")
        self.assertEqual(mood_analyzer.clean_wechat_text('<msg><emoji md5="abc" /></msg>'), "[表情包]")

    def test_humanize_reply_and_human_bubble_splitting(self):
        # Strips robotic AI openers, markdown bold, and trailing '。' on short casual replies
        self.assertEqual(
            brain.humanize_wechat_reply("很高兴为您服务，**明天**下午三点可以。"),
            "明天下午三点可以",
        )
        self.assertEqual(brain.humanize_wechat_reply("收到，今天加班辛苦啦。"), "收到，今天加班辛苦啦")
        self.assertEqual(brain.humanize_wechat_reply("收到"), "收到")
        # Assistant profile keeps structured markdown intact
        self.assertEqual(brain.humanize_wechat_reply("**汇总**：一共3条", profile="assistant"), "**汇总**：一共3条")

        # Splits multi-line casual text into <=3 short WeChat bubbles
        bubbles = split_human_bubbles("哈哈笑死我了。\n这个点还没睡啊？\n快去休息吧。", max_bubbles=3)
        self.assertEqual(bubbles, ["哈哈笑死我了", "这个点还没睡啊？", "快去休息吧"])

        sent = []

        class DummyWx:
            def send_text(self, chat, text, via="core", dry=False):
                sent.append((chat, text, dry))
                return {"ok": True}

        cfg = cfg_mod.load_config()
        cfg["send_mode"] = "human"
        cfg["human_typing_delay"] = False
        eng = AssistantEngine(cfg, store=self.store, wx=DummyWx())  # type: ignore[arg-type]
        res = eng._send_outbound("wxid_pal", "刚忙完\n一会儿发你看看", dry=False)
        self.assertTrue(res["ok"])
        self.assertEqual(len(sent), 2)
        self.assertEqual([x[1] for x in sent], ["刚忙完", "一会儿发你看看"])


if __name__ == "__main__":
    unittest.main()
