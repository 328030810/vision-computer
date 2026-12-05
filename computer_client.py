#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
computer_client.py —— 调用 computer_server.py(HTTP 模式)的最小客户端,只用标准库。

    from computer_client import ComputerClient
    pc = ComputerClient("http://127.0.0.1:8765", token="启动时打印的令牌")
    tools = pc.tools("openai")                      # 或 gemini / anthropic / openai-responses / mcp
    res = pc.call("screenshot")                     # → {"ok":..., "text":..., "images":[{"mime","data"}], "data":...}
    res = pc.call("click", {"x": 100, "y": 200}, fmt="openai", call_id="call_1")   # res["formatted"] 是可直接追加进对话的消息
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request


class ComputerError(Exception):
    pass


class ComputerClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8765", token: str | None = None, timeout: float = 700.0):
        self.base = base_url.rstrip("/")
        self.token = token if token is not None else os.environ.get("COMPUTER_TOKEN")
        self.timeout = timeout  # run_rules 最长可跑 600 秒

    def _req(self, method: str, path: str, body=None, raw: bool = False):
        data = None if body is None else json.dumps(body).encode()
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                b = r.read()
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")[:300]
            raise ComputerError(f"HTTP {e.code}: {msg}") from None
        except urllib.error.URLError as e:
            raise ComputerError(f"连不上 {self.base}: {e.reason}") from None
        return b if raw else json.loads(b)

    def health(self) -> dict:
        return self._req("GET", "/health")

    def tools(self, fmt: str = "openai", *, strict: bool = False, prefix: str = ""):
        q = f"?format={fmt}" + ("&strict=1" if strict else "") + (f"&prefix={prefix}" if prefix else "")
        return self._req("GET", "/tools" + q)

    def call(self, name: str, arguments=None, *, fmt: str | None = None, call_id: str = "call_0") -> dict:
        """arguments 可以是 dict,也可以是模型给的 JSON 字符串(OpenAI 的 tool_calls 就是字符串)。"""
        body = {"name": name, "arguments": arguments if arguments is not None else {}, "id": call_id}
        if fmt:
            body["format"] = fmt
        return self._req("POST", "/call", body)

    def screenshot_jpeg(self) -> bytes:
        return self._req("GET", "/screenshot.jpg", raw=True)

    def resume(self) -> dict:
        return self._req("POST", "/resume", {})


def save_first_image(res: dict, path: str) -> bool:
    if not res.get("images"):
        return False
    with open(path, "wb") as f:
        f.write(base64.b64decode(res["images"][0]["data"]))
    return True
