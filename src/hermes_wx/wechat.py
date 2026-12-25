"""HTTP client for wxr sendapi (:8779)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class WeChatClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8779", token: str = "", timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _req(self, method: str, path: str, query: dict[str, Any] | None = None,
             body: dict[str, Any] | None = None) -> dict[str, Any]:
        url = self.base_url + path
        if query:
            clean = {k: str(v) for k, v in query.items() if v is not None and str(v) != ""}
            if clean:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
        headers = {"Accept": "application/json"}
        if self.token:
            headers["X-WXR-Token"] = self.token
        data = None
        if method != "GET" and body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw) if raw else {"ok": True}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                err = json.loads(raw)
            except Exception:
                err = {"ok": False, "error": raw or str(e)}
            err.setdefault("http_status", int(e.code))
            return err
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def health(self) -> dict[str, Any]:
        return self._req("GET", "/health")

    def resolve(self) -> dict[str, Any]:
        return self._req("GET", "/api/resolve")

    def send_text(self, chat: str, text: str, via: str = "core", dry: bool = False) -> dict[str, Any]:
        return self._req("POST", "/api/send", body={"chat": chat, "text": text, "via": via, "dry": dry})

    def recent_messages(self, chat: str, limit: int = 15) -> dict[str, Any]:
        return self._req("GET", "/api/messages", query={"chat": chat, "limit": limit})

    def decode_media(
        self,
        md5: str = "",
        path: str = "",
        kind: str = "image",
        return_b64: bool = True,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"kind": kind, "return_b64": bool(return_b64)}
        if md5:
            body["md5"] = md5
        if path:
            body["path"] = path
        return self._req("POST", "/api/media/decode", body=body)

    def friends(self, kind: str = "all", q: str = "", limit: int = 100) -> dict[str, Any]:
        return self._req("GET", "/api/friends", query={"kind": kind, "q": q, "detail": 1, "limit": limit})

    def bind_webhook(self, url: str, secret: str = "", self_echo: bool = False) -> dict[str, Any]:
        body: dict[str, Any] = {"url": url, "self_echo": self_echo}
        if secret:
            body["secret"] = secret
        return self._req("POST", "/api/webhook", body=body)

    def test_webhook(self) -> dict[str, Any]:
        return self._req("POST", "/api/webhook/test", body={})
