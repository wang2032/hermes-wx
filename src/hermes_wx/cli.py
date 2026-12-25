"""CLI entrypoint for hermes-wx."""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from . import brain, config as _cfg, kb, server
from .engine import AssistantEngine
from .kb_pipeline import memory_sync, mood_analyzer, persona_distill, social_digest
from .store import Store
from .wechat import WeChatClient

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _install_hermes_plugin(hermes_home: str = "") -> dict[str, object]:
    src = ROOT / "integrations" / "hermes_plugin_wxr_wechat"
    if not src.is_dir():
        raise FileNotFoundError(f"未找到插件源码目录: {src}")
    home = pathlib.Path(hermes_home or os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()
    plugins_dir = home / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    dst = plugins_dir / "wxr_wechat"
    if dst.is_symlink() or dst.exists():
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        else:
            shutil.rmtree(dst)
    dst.symlink_to(src)
    return {"ok": True, "source": str(src), "target": str(dst)}


def _find_wxr_root(explicit: str = "") -> pathlib.Path:
    cand = pathlib.Path(explicit).expanduser().resolve() if explicit else (ROOT.parent / "wechat-macos-reverse").resolve()
    if not cand.is_dir():
        raise FileNotFoundError(f"未找到 wechat-macos-reverse 目录: {cand}")
    return cand


def _ensure_wechat_wxr(wxr_root: pathlib.Path, restart: bool = False) -> dict[str, object]:
    app_bin = pathlib.Path(os.environ.get("WXR_APP") or "~/Applications/WeChat-wxr.app").expanduser() / "Contents" / "MacOS" / "WeChat"
    dylib = wxr_root / "build" / "wxagent.dylib"
    if not app_bin.exists():
        raise FileNotFoundError(f"未找到 WeChat-wxr.app（请先在 {wxr_root} 执行 make agent-install）: {app_bin}")
    if not dylib.exists():
        raise FileNotFoundError(f"未找到 {dylib}（请先在 {wxr_root} 执行 make agent）")

    running = subprocess.run(["pgrep", "-f", str(app_bin)], capture_output=True, text=True)
    if running.returncode == 0 and not restart:
        return {"started": False, "already_running": True, "pids": running.stdout.split()}

    if running.returncode == 0 and restart:
        subprocess.run(["pkill", "-TERM", "-f", str(app_bin)], capture_output=True)
        for _ in range(20):
            chk = subprocess.run(["pgrep", "-f", str(app_bin)], capture_output=True)
            if chk.returncode != 0:
                break
            time.sleep(0.4)
        else:
            subprocess.run(["pkill", "-KILL", "-f", str(app_bin)], capture_output=True)
            time.sleep(0.5)

    log_file = pathlib.Path("/tmp/wechat-wxr.log")
    env = os.environ.copy()
    env["DYLD_INSERT_LIBRARIES"] = str(dylib)
    with log_file.open("ab") as lf:
        proc = subprocess.Popen(
            [str(app_bin), "--wxr-agent"],
            env=env,
            stdout=lf,
            stderr=lf,
            start_new_session=True,
        )
    return {"started": True, "pid": proc.pid, "dylib": str(dylib), "log": str(log_file)}


def _ensure_sendapi(wxr_root: pathlib.Path, wx: WeChatClient, port: int = 8779) -> subprocess.Popen[bytes] | None:
    h = wx.health()
    if h.get("ok"):
        return None
    log_path = _cfg.data_dir() / "sendapi.log"
    env = os.environ.copy()
    src_dir = str(wxr_root / "src")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir
    lf = log_path.open("ab")
    proc = subprocess.Popen(
        [sys.executable, "-m", "wxr.sendapi", "--port", str(port)],
        cwd=str(wxr_root),
        env=env,
        stdout=lf,
        stderr=lf,
        start_new_session=True,
    )
    for _ in range(25):
        if wx.health().get("ok"):
            return proc
        time.sleep(0.3)
    return proc


def _bg_refresh_media_keys(wx: WeChatClient):
    """Wait briefly for WeChat login & wxagent socket, then refresh .dat V2 AES key once."""
    for _ in range(45):
        try:
            res = wx._req("GET", "/api/media/keys", query={"refresh": 1})
            if res.get("ok") and res.get("has_aes_key"):
                print("[hermes-wx] .dat V2 AES 密钥已就绪（支持图片解密）", flush=True)
                return
        except Exception:
            pass
        time.sleep(2.0)


def _setup_hermes_mcp(cfg: dict, wxr_bin: str = "") -> dict[str, object]:
    hermes_bin = shutil.which((cfg.get("brain") or {}).get("hermes_bin") or "hermes")
    if not hermes_bin:
        return {"ok": False, "error": "未找到 hermes 命令"}
    wxr = wxr_bin or str((ROOT.parent / "wechat-macos-reverse" / "wxr").resolve())
    if not pathlib.Path(wxr).exists():
        found = shutil.which("wxr")
        if not found:
            return {"ok": False, "error": f"未找到 wxr 可执行文件: {wxr}"}
        wxr = found
    url = cfg.get("sendapi_url") or "http://127.0.0.1:8779"
    results = {}
    for name, profile in (("wxr_readonly", "readonly"), ("wxr_assistant", "assistant")):
        cmd = [hermes_bin, "mcp", "add", name, "--command", wxr, "--args", "mcp", "--url", url, "--profile", profile]
        p = subprocess.run(cmd, capture_output=True, text=True)
        results[name] = {"returncode": p.returncode, "stdout": p.stdout.strip(), "stderr": p.stderr.strip()}
    return {"ok": all(v["returncode"] == 0 for v in results.values()), "wxr": wxr, "results": results}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="hermes-wx", description="Hermes + 知识库微信智能助手")
    sub = p.add_subparsers(dest="cmd")

    s_up = sub.add_parser("up", help="一键启动：拉起/重启注入版微信 + :8779 + :9000 并打开管理台")
    s_up.add_argument("--restart-wx", action="store_true", help="若微信已在运行，先退出再重新注入启动（用于更新 dylib 或重登）")
    s_up.add_argument("--wxr-dir", default="", help="wechat-macos-reverse 仓库路径（默认 ../wechat-macos-reverse）")
    s_up.add_argument("--host", default="")
    s_up.add_argument("--port", type=int, default=0)
    s_up.add_argument("--no-open", action="store_true", help="不自动打开浏览器管理台")

    s = sub.add_parser("serve", help="启动 :9000 Webhook + 管理台服务")
    s.add_argument("--host", default="")
    s.add_argument("--port", type=int, default=0)
    s.add_argument("--backend", default="", choices=["", "hermes", "openai", "local"])
    s.add_argument("--kb-backend", default="", choices=["", "local", "qmd", "lightrag", "http"])
    s.add_argument("--bind-webhook", action="store_true", help="启动时自动向 :8779 注册 Webhook")

    sub.add_parser("status", help="检查 :8779 通道、Hermes CLI、知识库与数据库统计")

    s_kb = sub.add_parser("kb", help="知识库管理")
    kb_sub = s_kb.add_subparsers(dest="kb_cmd")
    s_in = kb_sub.add_parser("ingest", help="导入文件或目录（支持 md/txt/json/csv/sy/pdf）")
    s_in.add_argument("path")
    s_in.add_argument("--collection", default="default", help="目标命名空间 collection")
    s_in.add_argument("--force", action="store_true", help="忽略哈希去重强制重新切片")
    s_sq = kb_sub.add_parser("search", help="检索知识库")
    s_sq.add_argument("query")
    s_sq.add_argument("--top-k", type=int, default=4)
    s_sq.add_argument("--collection", default="", help="限制检索的 collection（逗号分隔）")
    kb_sub.add_parser("list", help="列出已导入文档")
    s_kd = kb_sub.add_parser("docs", help="按文档维度列出元数据")
    s_kd.add_argument("--collection", default="")
    kb_sub.add_parser("reindex", help="重建 FTS5 倒排索引与缺失向量")
    s_ksc = kb_sub.add_parser("sync-chat", help="从指定微信会话提炼记忆并写入知识库")
    s_ksc.add_argument("chat")
    s_ksc.add_argument("--limit", type=int, default=40)
    s_ksc.add_argument("--collection", default="memory")
    s_ksc.add_argument("--no-llm", action="store_true")

    s_pol = sub.add_parser("policy", help="会话策略管理")
    pol_sub = s_pol.add_subparsers(dest="pol_cmd")
    s_ps = pol_sub.add_parser("set", help="设置会话策略 (ignore/draft/auto)")
    s_ps.add_argument("chat")
    s_ps.add_argument("mode", choices=["ignore", "draft", "auto"])
    s_ps.add_argument("--collections", default=None, help="允许检索的知识库 collection 白名单（逗号分隔）")
    s_ps.add_argument("--profile", default="", choices=["", "readonly", "assistant"], help="Hermes 执行权限模式")
    s_ps.add_argument("--skills", default=None, help="专属挂载 Skills（逗号分隔，如 wechat-chat-core,wechat-humor-banter）")
    s_ps.add_argument("--persona", default=None, help="专属人设/语气提示词")
    s_ps.add_argument("--name", default="", help="会话名称备注")
    s_ps.add_argument("--note", default="", help="策略备注")
    pol_sub.add_parser("list", help="查看全部会话策略")

    s_per = sub.add_parser("persona", help="从聊天记录蒸馏特定群/特定人物说话人设")
    per_sub = s_per.add_subparsers(dest="per_cmd")
    s_pd = per_sub.add_parser("distill", help="蒸馏聊天记录为专属人设 KB + Skill")
    s_pd.add_argument("chat", help="目标微信会话 wxid / ...@chatroom")
    s_pd.add_argument("--target", default="all", help="蒸馏对象: all（整群氛围）/ me（模仿自己）/ other（对方）/ 具体成员wxid或昵称")
    s_pd.add_argument("--limit", type=int, default=120, help="拉取最近消息条数")
    s_pd.add_argument("--file", default="", help="可选：本地导出的聊天记录 txt/json 文件路径")
    s_pd.add_argument("--name", default="", help="会话名称备注")
    s_pd.add_argument("--slug", default="", help="生成 Skill 名称（默认自动生成 persona-...）")
    s_pd.add_argument("--collection", default="", help="导入 KB 的独立 collection 名")
    s_pd.add_argument("--no-skill", action="store_true", help="只写人设 KB 与 prompt，不写入 ~/.hermes/skills")
    s_pd.add_argument("--bind", action="store_true", help="蒸馏后自动绑定到对应会话/成员策略")
    s_pd.add_argument("--bind-mode", default="draft", choices=["ignore", "draft", "auto"], help="自动绑定时的策略模式")
    s_pd.add_argument("--base-skills", default="wechat-chat-core", help="自动绑定时保留的基础 Skills")
    s_pd.add_argument("--no-llm", action="store_true", help="仅使用本地统计指纹做确定性蒸馏")
    per_sub.add_parser("list", help="列出已蒸馏的专属人设 KB 与 Skill")

    s_md = sub.add_parser("mood", help="实时与每日情绪动态观察")
    md_sub = s_md.add_subparsers(dest="md_cmd")
    md_sub.add_parser("list", help="查看各会话最新情绪状态与今日概览")
    s_mda = md_sub.add_parser("analyze", help="对指定会话运行深度情绪与关系分析")
    s_mda.add_argument("chat")
    s_mda.add_argument("--limit", type=int, default=60)
    s_mda.add_argument("--no-llm", action="store_true")
    s_mds = md_sub.add_parser("scan", help="从历史入站事件补齐情绪快照")
    s_mds.add_argument("--limit", type=int, default=200)

    s_dig = sub.add_parser("digest", help="生成今日社交简报、待跟进事项与断联预警")
    s_dig.add_argument("--days", type=int, default=1)
    s_dig.add_argument("--silent-days", type=int, default=14)
    s_dig.add_argument("--push", action="store_true", help="推送到 filehelper")
    s_dig.add_argument("--no-llm", action="store_true")

    s_rec = sub.add_parser("recall", help="模糊回忆聊天记录（谁说过XX？）")
    s_rec.add_argument("query")
    s_rec.add_argument("--chat", default="")
    s_rec.add_argument("--no-llm", action="store_true")

    s_dr = sub.add_parser("drafts", help="查看待审批草稿")
    s_dr.add_argument("--status", default="pending")

    s_ap = sub.add_parser("approve", help="批准发送草稿")
    s_ap.add_argument("id", type=int)
    s_ap.add_argument("--dry", action="store_true")

    s_rj = sub.add_parser("reject", help="拒绝草稿")
    s_rj.add_argument("id", type=int)

    s_runs = sub.add_parser("runs", help="查看 Hermes 执行轨迹与 Token 统计")
    s_runs.add_argument("--chat", default="")
    s_runs.add_argument("--limit", type=int, default=20)

    s_sess = sub.add_parser("session", help="管理 per-chat Hermes 会话映射 (--resume)")
    sess_sub = s_sess.add_subparsers(dest="sess_cmd")
    sess_sub.add_parser("list", help="列出全部会话映射")
    s_sr = sess_sub.add_parser("reset", help="重置指定会话的 session_id")
    s_sr.add_argument("chat")

    s_ip = sub.add_parser("install-plugin", help="将 wxr_wechat 网关插件安装到 ~/.hermes/plugins/")
    s_ip.add_argument("--hermes-home", default="")

    s_mcp = sub.add_parser("setup-mcp", help="向 hermes mcp 注册 wxr_readonly / wxr_assistant")
    s_mcp.add_argument("--wxr", default="", help="wxr 可执行文件路径")

    a = p.parse_args(argv)
    cfg = _cfg.load_config()
    store = Store()

    if a.cmd == "up":
        if a.host:
            cfg["host"] = a.host
        if a.port:
            cfg["port"] = a.port
        wxr_root = _find_wxr_root(a.wxr_dir)
        wx_info = _ensure_wechat_wxr(wxr_root, restart=a.restart_wx)
        print("WeChat-wxr:", json.dumps(wx_info, ensure_ascii=False), flush=True)
        wx = WeChatClient(cfg["sendapi_url"], cfg.get("sendapi_token") or "")
        sendapi_proc = _ensure_sendapi(wxr_root, wx)
        if sendapi_proc:
            print(f"sendapi :8779 started (pid={sendapi_proc.pid}, log={_cfg.data_dir() / 'sendapi.log'})", flush=True)
        else:
            print("sendapi :8779 already running", flush=True)
        threading.Thread(target=_bg_refresh_media_keys, args=(wx,), daemon=True).start()
        if not a.no_open:
            url = f"http://{cfg.get('host', '127.0.0.1')}:{cfg.get('port', 9000)}/"
            threading.Timer(1.0, webbrowser.open, args=(url,)).start()
        server.serve(cfg, bind_webhook=True)
        return 0

    if a.cmd == "serve":
        if a.host:
            cfg["host"] = a.host
        if a.port:
            cfg["port"] = a.port
        if a.backend:
            cfg["brain"]["backend"] = a.backend
        if a.kb_backend:
            cfg["kb"]["backend"] = a.kb_backend
        server.serve(cfg, bind_webhook=a.bind_webhook)
        return 0

    if a.cmd == "status":
        wx = WeChatClient(cfg["sendapi_url"], cfg.get("sendapi_token") or "")
        out = {
            "sendapi_url": cfg["sendapi_url"],
            "wechat_health": wx.health(),
            "hermes_available": brain.hermes_available(cfg),
            "backend": cfg["brain"]["backend"],
            "kb_backend": (cfg.get("kb") or {}).get("backend") or "local",
            "kb_health": kb.kb_health(store, cfg=cfg),
            "stats": store.stats(),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "kb":
        if a.kb_cmd == "ingest":
            print(json.dumps(kb.ingest_path(store, a.path, collection=a.collection, cfg=cfg, force=a.force), ensure_ascii=False, indent=2))
            return 0
        if a.kb_cmd == "search":
            cols = [x.strip() for x in a.collection.split(",") if x.strip()] if a.collection else None
            print(json.dumps(kb.search_with_meta(store, a.query, top_k=a.top_k, collections=cols, cfg=cfg), ensure_ascii=False, indent=2))
            return 0
        if a.kb_cmd == "list":
            print(json.dumps(kb.list_sources(store, cfg=cfg), ensure_ascii=False, indent=2))
            return 0
        if a.kb_cmd == "docs":
            print(json.dumps(store.list_kb_documents(collection=a.collection), ensure_ascii=False, indent=2))
            return 0
        if a.kb_cmd == "reindex":
            print(json.dumps(kb.reindex_kb(store, cfg=cfg), ensure_ascii=False, indent=2))
            return 0
        if a.kb_cmd == "sync-chat":
            wx = WeChatClient(cfg["sendapi_url"], cfg.get("sendapi_token") or "")
            res = memory_sync.sync_chat_memory(
                store, cfg, wx, a.chat, limit=a.limit, collection=a.collection, use_llm=not a.no_llm
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1

    if a.cmd == "policy":
        if a.pol_cmd == "set":
            cols = [x.strip() for x in a.collections.split(",") if x.strip()] if a.collections is not None else None
            prof = a.profile or None
            print(
                json.dumps(
                    store.set_policy(
                        a.chat,
                        a.mode,
                        chat_name=a.name,
                        note=a.note,
                        kb_collections=cols,
                        profile=prof,
                        skills=a.skills,
                        persona_prompt=a.persona,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if a.pol_cmd == "list":
            print(json.dumps(store.list_policies(), ensure_ascii=False, indent=2))
            return 0

    if a.cmd == "persona":
        if a.per_cmd == "distill":
            wx = WeChatClient(cfg["sendapi_url"], cfg.get("sendapi_token") or "")
            res = persona_distill.distill_chat_persona(
                store=store,
                cfg=cfg,
                wx=wx,
                chat=a.chat,
                chat_name=a.name,
                target=a.target,
                limit=a.limit,
                file_path=a.file,
                slug=a.slug,
                collection=a.collection,
                write_skill=not a.no_skill,
                bind_policy=a.bind,
                bind_mode=a.bind_mode,
                base_skills=a.base_skills,
                use_llm=not a.no_llm,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        if a.per_cmd == "list":
            print(json.dumps(persona_distill.list_distilled_personas(), ensure_ascii=False, indent=2))
            return 0

    if a.cmd == "mood":
        if a.md_cmd == "list":
            print(json.dumps({"overview": store.mood_overview(), "latest": store.list_latest_moods()}, ensure_ascii=False, indent=2))
            return 0
        if a.md_cmd == "scan":
            print(json.dumps(mood_analyzer.scan_recent_events_mood(store, limit=a.limit), ensure_ascii=False, indent=2))
            return 0
        if a.md_cmd == "analyze":
            wx = WeChatClient(cfg["sendapi_url"], cfg.get("sendapi_token") or "")
            res = mood_analyzer.analyze_chat_mood_deep(store, cfg, wx, a.chat, limit=a.limit, use_llm=not a.no_llm)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1

    if a.cmd == "digest":
        res = social_digest.generate_daily_digest(
            store, cfg, days=a.days, silent_days=a.silent_days, use_llm=not a.no_llm
        )
        if a.push:
            wx = WeChatClient(cfg["sendapi_url"], cfg.get("sendapi_token") or "")
            target = (cfg.get("control_chats") or ["filehelper"])[0]
            res["push"] = wx.send_text(target, res["brief_markdown"][:1600], via="core", dry=False)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "recall":
        res = social_digest.answer_recall_query(store, cfg, a.query, chat=a.chat, use_llm=not a.no_llm)
        print(json.dumps(res, ensure_ascii=False, indent=2))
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

    if a.cmd == "runs":
        print(json.dumps(store.list_runs(limit=a.limit, chat=a.chat), ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "session":
        if a.sess_cmd == "list":
            print(json.dumps(store.list_sessions(), ensure_ascii=False, indent=2))
            return 0
        if a.sess_cmd == "reset":
            print(json.dumps({"ok": True, "deleted": store.delete_session(a.chat)}, ensure_ascii=False, indent=2))
            return 0

    if a.cmd == "install-plugin":
        print(json.dumps(_install_hermes_plugin(a.hermes_home), ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "setup-mcp":
        res = _setup_hermes_mcp(cfg, wxr_bin=a.wxr)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    p.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
