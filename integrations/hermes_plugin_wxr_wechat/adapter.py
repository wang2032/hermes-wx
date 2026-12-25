"""WXR WeChat Gateway Platform Adapter for Hermes Agent (bridges wxr sendapi :8779)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

logger = logging.getLogger(__name__)

PLATFORM_NAME = "wxr_wechat"
DEFAULT_BASE_URL = "http://127.0.0.1:8779"
SYSTEM_CHATS = frozenset({"newsapp", "weixin", "brandsessionholder"})
MAX_MESSAGE_LENGTH = 1800

try:
    from gateway.platforms.base import BasePlatformAdapter, SendResult
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.platforms.helpers import MessageDeduplicator
    from gateway.platforms.send_targets import StandaloneSendPolicy, regex_groups_parser
    from gateway.platforms._shared import extra_or_secret, send_error
    from gateway.config import Platform
    HERMES_GATEWAY_AVAILABLE = True
except ImportError:  # pragma: no cover - allows pure-helper tests outside Hermes runtime
    HERMES_GATEWAY_AVAILABLE = False
    BasePlatformAdapter = object  # type: ignore[misc,assignment]


def should_skip_event(ev: dict[str, Any]) -> str | None:
    """Return skip reason if event should not trigger Hermes, else None."""
    chat = (ev.get("chat") or ev.get("from_user") or "").strip()
    if not chat:
        return "empty_chat"
    if ev.get("mine"):
        return "self_message"
    if chat.startswith("gh_"):
        return "official_account"
    if chat in SYSTEM_CHATS:
        return "system_account"
    text = (ev.get("text") or "").strip()
    if not text or int(ev.get("msg_type") or 1) != 1:
        return "non_text"
    return None


def chunk_text(text: str, max_chars: int = MAX_MESSAGE_LENGTH) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]
    parts = [p.strip() for p in re.split(r"\n\s*\n", clean) if p.strip()]
    out: list[str] = []
    acc = ""
    for p in parts:
        if len(p) > max_chars:
            if acc:
                out.append(acc)
                acc = ""
            for i in range(0, len(p), max_chars):
                out.append(p[i : i + max_chars])
            continue
        cand = f"{acc}\n\n{p}" if acc else p
        if len(cand) <= max_chars:
            acc = cand
        else:
            if acc:
                out.append(acc)
            acc = p
    if acc:
        out.append(acc)
    return out or [clean]


def http_json(
    method: str,
    base_url: str,
    path: str,
    token: str = "",
    body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + path
    headers = {"Accept": "application/json"}
    if token:
        headers["X-WXR-Token"] = token
    data = None
    if method != "GET" and body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else {"ok": True}


def send_wxr_text(base_url: str, chat_id: str, text: str, token: str = "") -> dict[str, Any]:
    chunks = chunk_text(text)
    if not chunks:
        return {"ok": False, "error": "empty text"}
    last: dict[str, Any] = {"ok": True}
    for part in chunks:
        last = http_json(
            "POST",
            base_url,
            "/api/send",
            token=token,
            body={"chat": chat_id, "text": part, "via": "core", "dry": False},
        )
        if not last.get("ok"):
            return last
    return last


def normalize_wxr_event(ev: dict[str, Any]) -> dict[str, Any] | None:
    if should_skip_event(ev):
        return None
    chat = (ev.get("chat") or ev.get("from_user") or "").strip()
    sender = (ev.get("sender") or chat).strip()
    is_group = chat.endswith("@chatroom")
    msg_id = str(ev.get("new_msg_id") or ev.get("msg_id") or f"{ev.get('ts')}:{ev.get('seq')}")
    return {
        "chat_id": chat,
        "chat_name": (ev.get("chat_name") or chat).strip(),
        "sender_id": sender,
        "sender_name": (ev.get("sender_name") or sender).strip(),
        "text": (ev.get("text") or "").strip(),
        "is_group": is_group,
        "message_id": msg_id,
    }


def check_wxr_requirements() -> bool:
    return True


if HERMES_GATEWAY_AVAILABLE:

    class WxrWechatAdapter(BasePlatformAdapter):
        MAX_MESSAGE_LENGTH = MAX_MESSAGE_LENGTH

        def __init__(self, config):
            super().__init__(config, Platform(PLATFORM_NAME))
            extra = getattr(config, "extra", None) or {}
            self.base_url = str(extra_or_secret(extra, "base_url", "WXR_SENDAPI_URL", DEFAULT_BASE_URL)).rstrip("/")
            self.token = str(getattr(config, "token", None) or extra_or_secret(extra, "token", "WXR_TOKEN", "")).strip()
            self._dedup = MessageDeduplicator(ttl_seconds=300)
            self._task: Optional[asyncio.Task] = None
            self._stop_event = asyncio.Event()

        async def connect(self) -> bool:
            try:
                h = await asyncio.to_thread(http_json, "GET", self.base_url, "/health", self.token, None, 5.0)
                if not h.get("ok"):
                    logger.warning("wxr_wechat: /health returned not ok: %s", h)
            except Exception as e:
                logger.warning("wxr_wechat: initial health check failed (%s), will keep reconnecting SSE", e)
            self._stop_event.clear()
            self._task = asyncio.create_task(self._sse_loop(), name="wxr_wechat_sse")
            return True

        async def disconnect(self) -> None:
            self._stop_event.set()
            if self._task:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._task
                self._task = None

        async def _sse_loop(self) -> None:
            loop = asyncio.get_running_loop()
            backoff = 1.0
            while not self._stop_event.is_set():
                try:
                    await asyncio.to_thread(self._consume_sse_blocking, loop)
                    backoff = 1.0
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.debug("wxr_wechat SSE reconnecting in %.1fs: %s", backoff, e)
                    await asyncio.sleep(backoff)
                    backoff = min(30.0, backoff * 2.0)

        def _consume_sse_blocking(self, loop: asyncio.AbstractEventLoop) -> None:
            url = f"{self.base_url}/api/events?mode=sync"
            headers = {"Accept": "text/event-stream"}
            if self.token:
                headers["X-WXR-Token"] = self.token
            req = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=65.0) as resp:
                data_lines: list[str] = []
                for raw_line in resp:
                    if self._stop_event.is_set():
                        break
                    ln = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                    if ln.startswith("data:"):
                        data_lines.append(ln[5:].strip())
                    elif ln == "" and data_lines:
                        payload_str = "\n".join(data_lines)
                        data_lines.clear()
                        try:
                            ev = json.loads(payload_str)
                        except Exception:
                            continue
                        norm = normalize_wxr_event(ev)
                        if not norm:
                            continue
                        dedup_key = f"{norm['chat_id']}:{norm['message_id']}"
                        if self._dedup.is_duplicate(dedup_key):
                            continue
                        source = self.build_source(
                            chat_id=norm["chat_id"],
                            chat_name=norm["chat_name"],
                            chat_type="group" if norm["is_group"] else "dm",
                            user_id=norm["sender_id"],
                            user_name=norm["sender_name"],
                        )
                        msg_ev = MessageEvent(
                            text=norm["text"],
                            message_type=MessageType.TEXT,
                            source=source,
                            message_id=norm["message_id"],
                            raw_message=ev,
                        )
                        asyncio.run_coroutine_threadsafe(self.handle_message(msg_ev), loop)

        async def send(self, chat_id: str, text: str, **kwargs: Any) -> SendResult:
            try:
                res = await asyncio.to_thread(send_wxr_text, self.base_url, chat_id, text, self.token)
                if res.get("ok"):
                    return SendResult(success=True, message_id=str(res.get("local_id") or ""))
                return SendResult(success=False, error=str(res.get("error") or res))
            except Exception as e:
                return SendResult(success=False, error=str(e))

        async def send_typing(self, chat_id: str, **kwargs: Any) -> None:
            return None

        async def send_image(self, chat_id: str, image_url: str, caption: str = "", **kwargs: Any) -> SendResult:
            msg = f"{caption}\n{image_url}".strip() if caption else image_url
            return await self.send(chat_id, msg)

        async def get_chat_info(self, chat_id: str) -> dict[str, Any]:
            return {
                "name": chat_id,
                "type": "group" if chat_id.endswith("@chatroom") else "dm",
                "chat_id": chat_id,
            }

    async def _standalone_send(pconfig: Any, chat_id: str, message: str, **kwargs: Any) -> dict[str, Any]:
        extra = getattr(pconfig, "extra", None) or {}
        base_url = str(extra_or_secret(extra, "base_url", "WXR_SENDAPI_URL", DEFAULT_BASE_URL))
        token = str(getattr(pconfig, "token", None) or extra_or_secret(extra, "token", "WXR_TOKEN", ""))
        try:
            res = await asyncio.to_thread(send_wxr_text, base_url, chat_id, message, token)
            if res.get("ok"):
                return {"success": True, "message_id": str(res.get("local_id") or "")}
            return send_error(str(res.get("error") or res))
        except Exception as e:
            return send_error(f"wxr_wechat send failed: {e}")

    def _is_connected(config: Any) -> bool:
        extra = getattr(config, "extra", None) or {}
        base_url = str(extra_or_secret(extra, "base_url", "WXR_SENDAPI_URL", ""))
        return bool(base_url)

    _PLATFORM_HINT = (
        "You are on personal WeChat via wxr_wechat (:8779). Keep messages concise, natural, and chat-friendly."
    )
    _SEND_TARGET_RE = re.compile(r"^\s*((?:wxid|gh|v\d+|wm|wb)_[A-Za-z0-9_-]+|[A-Za-z0-9._-]+@chatroom|filehelper)\s*$")

    def register(ctx) -> None:
        from . import gateway_env

        ctx.register_platform(
            name=PLATFORM_NAME,
            label="WeChat (WXR :8779)",
            adapter_factory=WxrWechatAdapter,
            check_fn=check_wxr_requirements,
            is_connected=_is_connected,
            config_connected_fn=_is_connected,
            standalone_send=StandaloneSendPolicy(label="WXR WeChat", media=False, all_sends=True),
            standalone_sender_fn=_standalone_send,
            cron_deliver_env_var="WXR_HOME_CHANNEL",
            target_ref_syntax_fn=regex_groups_parser(_SEND_TARGET_RE, thread_group=False),
            max_message_length=MAX_MESSAGE_LENGTH,
            platform_hint=_PLATFORM_HINT,
            env_overrides=gateway_env.ENV_OVERRIDES,
            env_enable_credentials=gateway_env.ENV_ENABLE_CREDENTIALS,
            **gateway_env.AUTHZ,
        )
else:

    def register(ctx) -> None:  # pragma: no cover
        raise RuntimeError("wxr_wechat plugin must be loaded inside Hermes Agent Gateway")
