"""CLI entrypoint for hermes-wx."""
from __future__ import annotations

import argparse
import json
import sys

from . import brain, config as _cfg, kb, server
from .engine import AssistantEngine
from .store import Store
from .wechat import WeChatClient


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="hermes-wx", description="Hermes + 知识库微信智能助手")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("serve", help="启动 :9000 Webhook + 管理台服务")
    s.add_argument("--host", default="")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--backend", default="", choices=["", "hermes", "openai", "local"])
    s.add_argument("--bind-webhook", action="store_true", help="启动时自动向 :8779 注册 Webhook")

    sub.add_parser("status", help="检查 :8779 通道、Hermes CLI 与数据库统计")

    s_kb = sub.add_parser("kb", help="本地知识库管理")
    kb_sub = s_kb.add_subparsers(dest="kb_cmd")
    s_in = kb_sub.add_parser("ingest", help="导入文件或目录")
    s_in.add_argument("path")
    s_sq = kb_sub.add_parser("search", help="检索知识库")
    s_sq.add_argument("query")
    s_sq.add_argument("--top-k", type=int, default=4)
    kb_sub.add_parser("list", help="列出已导入文档")

    s_pol = sub.add_parser("policy", help="会话策略管理")
    pol_sub = s_pol.add_subparsers(dest="pol_cmd")
    s_ps = pol_sub.add_parser("set", help="设置会话策略 (ignore/draft/auto)")
    s_ps.add_argument("chat")
    s_ps.add_argument("mode", choices=["ignore", "draft", "auto"])
    pol_sub.add_parser("list", help="查看全部会话策略")

    s_dr = sub.add_parser("drafts", help="查看待审批草稿")
    s_dr.add_argument("--status", default="pending")

    s_ap = sub.add_parser("approve", help="批准发送草稿")
    s_ap.add_argument("id", type=int)
    s_ap.add_argument("--dry", action="store_true")

    s_rj = sub.add_parser("reject", help="拒绝草稿")
    s_rj.add_argument("id", type=int)

    a = p.parse_args(argv)
    cfg = _cfg.load_config()
    store = Store()

    if a.cmd == "serve":
        if a.host:
            cfg["host"] = a.host
        if a.port:
            cfg["port"] = a.port
        if a.backend:
            cfg["brain"]["backend"] = a.backend
        server.serve(cfg, bind_webhook=a.bind_webhook)
        return 0

    if a.cmd == "status":
        wx = WeChatClient(cfg["sendapi_url"], cfg.get("sendapi_token") or "")
        out = {
            "sendapi_url": cfg["sendapi_url"],
            "wechat_health": wx.health(),
            "hermes_available": brain.hermes_available(cfg),
            "backend": cfg["brain"]["backend"],
            "stats": store.stats(),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "kb":
        if a.kb_cmd == "ingest":
            print(json.dumps(kb.ingest_path(store, a.path), ensure_ascii=False, indent=2))
            return 0
        if a.kb_cmd == "search":
            print(json.dumps(kb.search_kb(store, a.query, top_k=a.top_k), ensure_ascii=False, indent=2))
            return 0
        if a.kb_cmd == "list":
            print(json.dumps(store.list_kb_sources(), ensure_ascii=False, indent=2))
            return 0

    if a.cmd == "policy":
        if a.pol_cmd == "set":
            print(json.dumps(store.set_policy(a.chat, a.mode), ensure_ascii=False, indent=2))
            return 0
        if a.pol_cmd == "list":
            print(json.dumps(store.list_policies(), ensure_ascii=False, indent=2))
            return 0

    if a.cmd == "drafts":
        print(json.dumps(store.list_drafts(status=a.status), ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "approve":
        eng = AssistantEngine(cfg, store=store)
        res = eng.approve_draft(a.id, dry=a.dry)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if a.cmd == "reject":
        eng = AssistantEngine(cfg, store=store)
        res = eng.reject_draft(a.id)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    p.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
