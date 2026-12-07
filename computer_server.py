#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
computer_server.py —— 把"纯视觉电脑控制"做成给任何 agent 用的服务:MCP(stdio / HTTP)+ 普通 HTTP(REST、OpenAPI)

    # 1) MCP over stdio(Claude Desktop / Cursor / Cline / OpenAI Agents SDK / Gemini CLI 等都是这样启动它)
    python computer_server.py

    # 2) HTTP 服务:同一个端口同时提供 MCP(POST /mcp)和 REST(/tools、/call、/openapi.json)
    python computer_server.py --http 8765          # 只监听本机 127.0.0.1;启动时会打印一次性令牌

    # 3) 命令行直接试(不启动服务)
    python computer_server.py --list-tools openai
    python computer_server.py --call screenshot --out shot.jpg

安全默认值:HTTP 只绑 127.0.0.1 + 必须带令牌 + 检查 Host/Origin(防 DNS 重绑定);--read-only 只给"看"的工具;
限速;鼠标甩到屏幕左上角 = 紧急停止(之后一切动作被拒绝,直到人工 POST /resume 或重启)。

MCP 协议:同时支持最新的无状态版本(2026-07-28:每个请求自带 _meta,server/discover,无 initialize)
和旧的握手版本(2024-11-05 ~ 2025-11-25:initialize / initialized),老客户端也能用。
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import ipaddress
import json
import os
import queue
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import computer_tools as ct

SERVER_NAME = "vision-computer"
SERVER_VERSION = "1.0.0"
MODERN_VERSIONS = ["2026-07-28"]
LEGACY_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]  # 新→旧
DEFAULT_LEGACY = "2025-03-26"  # 旧版规范:没带版本头的请求按这个版本处理

PV_KEY = "io.modelcontextprotocol/protocolVersion"
CAPS_KEY = "io.modelcontextprotocol/clientCapabilities"
SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"

# JSON-RPC / MCP 错误码
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
HEADER_MISMATCH, UNSUPPORTED_VERSION = -32020, -32022
HTTP_STATUS = {PARSE_ERROR: 400, INVALID_REQUEST: 400, INVALID_PARAMS: 400, HEADER_MISMATCH: 400, -32021: 400,
               UNSUPPORTED_VERSION: 400, METHOD_NOT_FOUND: 404}  # 其它错误码 → 200

MAX_BODY = 1_000_000
B64_SENTINEL = re.compile(r"^=\?base64\?(?P<p>.*)\?=$")


def _decode_header_value(v):
    if v is None:
        return None
    m = B64_SENTINEL.fullmatch(v)
    if not m:
        return v
    try:
        raw = base64.b64decode(m.group("p"), validate=True)
        if base64.b64encode(raw).decode() != m.group("p"):
            return None
        return raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None


def err(id_, code: int, message: str, data=None) -> dict:
    e = {"code": code, "message": message}
    if data is not None:
        e["data"] = data
    return {"jsonrpc": "2.0", "id": id_, "error": e}


def ok(id_, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def build_instructions(tools: ct.ComputerTools) -> str:
    coords = ("Coordinates are normalized 0-1000 on both axes." if tools.coord_mode == "norm1000"
              else "Coordinates are pixels in the latest screenshot.")
    return (
        "Controls the user's computer purely by looking at the screen (pixels only; no DOM/accessibility data). "
        "Loop: screenshot -> decide -> act -> screenshot to verify. " + coords + " "
        "For repeated or fast reactions, do not poll with screenshots: save_template a button/icon, then use wait_for_image, "
        "click_image or run_rules, which run locally. Be careful with irreversible actions (sending, paying, deleting); "
        "never type passwords or payment details unless the user explicitly asked. If a tool reports an emergency stop, stop "
        "immediately and tell the user. Move the mouse to the top-left screen corner to emergency-stop."
        + (" This server is read-only: you can look but not act." if tools.read_only else "")
        + (f" The view is locked to a single application window ({tools.lock_window!r}); coordinates are relative to that window." if tools.lock_window else
           (" To work in one application only, call list_windows then screenshot(window=...): you then see and click only that window." if tools.wm is not None else "")))


# ----------------------------------------------------------------------------
# MCP 核心(与传输无关):handle(message, headers) → (HTTP 状态码, 响应 dict 或 None)
# ----------------------------------------------------------------------------

class McpCore:
    def __init__(self, tools: ct.ComputerTools, *, is_http: bool):
        self.tools = tools
        self.is_http = is_http
        self.legacy_session = False  # stdio 下:是否已经做过旧版 initialize 握手
        self.instructions = build_instructions(tools)
        self.stamp = {SERVER_INFO_KEY: {"name": SERVER_NAME, "version": SERVER_VERSION}}

    # ---- 辅助 ----
    @staticmethod
    def _status(resp: dict) -> int:
        return HTTP_STATUS.get(resp["error"]["code"], 200) if "error" in resp else 200

    def _reply_err(self, id_, code, message, data=None):
        r = err(id_, code, message, data)
        return self._status(r), r

    def _tool_list(self) -> list[dict]:
        return ct.to_provider_tools(self.tools.specs(), "mcp")

    def _call_tool(self, id_, params: dict, modern: bool):
        name = params.get("name")
        args = params.get("arguments")
        if not isinstance(name, str) or not any(s.name == name for s in self.tools.specs()):
            return self._reply_err(id_, INVALID_PARAMS, f"Unknown tool: {name}")
        if args is not None and not isinstance(args, dict):
            return self._reply_err(id_, INVALID_PARAMS, "arguments must be an object")
        result = ct.result_to_mcp(self.tools.call(name, args))
        if modern:
            result = {"resultType": "complete", **result, "_meta": self.stamp}
        return 200, ok(id_, result)

    # ---- 入口 ----
    def handle(self, msg, headers: dict | None = None):
        """headers:HTTP 下传入(键小写),stdio 传 None。"""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return self._reply_err(None, INVALID_REQUEST, "Body must be a single JSON-RPC request or notification object")
        method = msg.get("method")
        if "id" not in msg:  # 通知
            if method == "notifications/cancelled":
                self.tools.cancel()  # 无状态协议里没有"会话",只有一个正在被控制的电脑:取消当前长任务
            return 202, None
        id_ = msg["id"]
        if not isinstance(method, str):
            return self._reply_err(id_, INVALID_REQUEST, "missing method")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._reply_err(id_, INVALID_PARAMS, "params must be an object")
        meta = params.get("_meta")
        hdr_ver = (headers or {}).get("mcp-protocol-version")

        # 旧版握手
        if method == "initialize":
            return self._initialize(id_, params)

        modern = isinstance(meta, dict) and PV_KEY in meta
        if not modern:
            # 没带新版信封:HTTP 下,版本头缺失或是旧版 → 按旧版无会话处理;带了新版版本头却没信封 → 报错
            # stdio 下:必须先做过 initialize 才按旧版处理
            legacy_ok = (self.legacy_session if not self.is_http
                         else (hdr_ver is None or hdr_ver in LEGACY_VERSIONS))
            if not legacy_ok:
                return self._reply_err(id_, INVALID_PARAMS,
                                       f"params._meta must be an object carrying the required {PV_KEY!r} and {CAPS_KEY!r} keys "
                                       "(or call 'initialize' first if you speak a pre-2026-07-28 protocol version)")
            return self._legacy(id_, method, params)

        # 新版校验梯子:信封 → 请求头 → 版本
        missing = [k for k in (PV_KEY, CAPS_KEY) if k not in meta]
        if missing:
            return self._reply_err(id_, INVALID_PARAMS, f"params._meta is missing the required envelope key(s): {', '.join(missing)}")
        ver = meta[PV_KEY]
        if headers is not None:
            if hdr_ver is None or hdr_ver != ver:
                return self._reply_err(id_, HEADER_MISMATCH, "mcp-protocol-version header does not match the request envelope's protocol version")
            if headers.get("mcp-method") != method:
                return self._reply_err(id_, HEADER_MISMATCH, "mcp-method header does not match the request body's method")
            if method == "tools/call" and params.get("name") is not None:
                if _decode_header_value(headers.get("mcp-name")) != params["name"]:
                    return self._reply_err(id_, HEADER_MISMATCH, "mcp-name header does not match the request body's 'name' parameter")
        if not isinstance(ver, str):
            return self._reply_err(id_, INVALID_PARAMS, "the protocol-version envelope value must be a string")
        if ver not in MODERN_VERSIONS:
            return self._reply_err(id_, UNSUPPORTED_VERSION, "Unsupported protocol version",
                                   {"supported": MODERN_VERSIONS + LEGACY_VERSIONS, "requested": ver})

        if method == "server/discover":
            return 200, ok(id_, {"resultType": "complete", "supportedVersions": MODERN_VERSIONS + LEGACY_VERSIONS,
                                 "capabilities": {"tools": {}}, "instructions": self.instructions,
                                 "ttlMs": 300000, "cacheScope": "private", "_meta": self.stamp})
        if method == "tools/list":
            return 200, ok(id_, {"resultType": "complete", "tools": self._tool_list(), "ttlMs": 300000,
                                 "cacheScope": "private", "_meta": self.stamp})
        if method == "tools/call":
            return self._call_tool(id_, params, True)
        return self._reply_err(id_, METHOD_NOT_FOUND, f"Method not found: {method}")

    # ---- 旧版(initialize 握手时代)----
    def _initialize(self, id_, params):
        asked = params.get("protocolVersion")
        if not isinstance(asked, str):
            return self._reply_err(id_, INVALID_PARAMS, "initialize requires a protocolVersion string")
        if asked in MODERN_VERSIONS:
            return self._reply_err(id_, INVALID_REQUEST, f"This server speaks protocol version {MODERN_VERSIONS + LEGACY_VERSIONS}; "
                                   "for 2026-07-28 do not send 'initialize': send server/discover or any request carrying _meta.")
        version = asked if asked in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
        self.legacy_session = True
        return 200, ok(id_, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}, "instructions": self.instructions})

    def _legacy(self, id_, method, params):
        if method == "ping":
            return 200, ok(id_, {})
        if method == "tools/list":
            return 200, ok(id_, {"tools": self._tool_list()})
        if method == "tools/call":
            return self._call_tool(id_, params, False)
        return self._reply_err(id_, METHOD_NOT_FOUND, f"Method not found: {method}")


# ----------------------------------------------------------------------------
# stdio:一行一个 JSON-RPC 消息
# ----------------------------------------------------------------------------

def serve_stdio(tools: ct.ComputerTools) -> None:
    core = McpCore(tools, is_http=False)
    out_lock = threading.Lock()
    inbox: queue.Queue = queue.Queue()
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer

    def send(obj):
        line = json.dumps(obj, ensure_ascii=True, separators=(",", ":")).encode() + b"\n"  # 不含换行
        with out_lock:
            stdout.write(line)
            stdout.flush()

    def reader():
        for raw in stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except (ValueError, RecursionError):
                send(err(None, PARSE_ERROR, "Parse error"))
                continue
            if isinstance(msg, dict) and msg.get("method") == "notifications/cancelled":
                tools.cancel()  # 不排队,马上打断正在跑的长任务
                continue
            inbox.put(msg)
        inbox.put(None)  # stdin 关闭 = 退出信号

    threading.Thread(target=reader, daemon=True).start()
    print(f"[{SERVER_NAME}] stdio 服务已就绪(工具 {len(tools.specs())} 个,坐标 {tools.coord_mode}"
          f"{',只读' if tools.read_only else ''})。把鼠标甩到屏幕左上角可紧急停止。", file=sys.stderr, flush=True)
    while True:
        msg = inbox.get()
        if msg is None:
            break
        _, resp = core.handle(msg, None)
        if resp is not None:
            send(resp)


# ----------------------------------------------------------------------------
# HTTP:/mcp(MCP)+ REST
# ----------------------------------------------------------------------------

def render_result(res: ct.ToolResult, fmt: str | None, call_id: str, name: str):
    """把工具结果转成指定模型家的"回给模型"的格式(REST 的 ?format=)。"""
    if fmt in (None, "", "plain"):
        return None
    if fmt == "openai":
        return ct.result_to_openai_messages(res, call_id)
    if fmt == "openai-responses":
        return ct.result_to_openai_responses_items(res, call_id)
    if fmt == "anthropic":
        return ct.result_to_anthropic(res, call_id)
    if fmt == "gemini":
        return ct.result_to_gemini_parts(res, name)
    if fmt == "mcp":
        return ct.result_to_mcp(res)
    raise ValueError(f"未知格式 {fmt!r};可选 plain / openai / openai-responses / anthropic / gemini / mcp")


def openapi_doc(tools: ct.ComputerTools, base_url: str) -> dict:
    paths = {}
    resp_schema = {"type": "object", "properties": {
        "ok": {"type": "boolean"}, "text": {"type": "string"},
        "images": {"type": "array", "items": {"type": "object", "properties": {"mime": {"type": "string"}, "data": {"type": "string", "description": "base64"}}}},
        "data": {"type": "object"}}}
    for s in tools.specs():
        paths[f"/call/{s.name}"] = {"post": {
            "operationId": s.name, "summary": s.name, "description": s.description,
            "requestBody": {"required": bool(s.parameters.get("required")), "content": {"application/json": {"schema": s.parameters}}},
            "responses": {"200": {"description": "Tool result", "content": {"application/json": {"schema": resp_schema}}}},
            "security": [{"bearer": []}]}}
    return {"openapi": "3.1.0", "info": {"title": "Vision computer control", "version": SERVER_VERSION,
                                          "description": build_instructions(tools)},
            "servers": [{"url": base_url}], "paths": paths,
            "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}}}


class App:
    """HTTP 服务的配置 + 校验逻辑(与 http.server 解耦,方便单测)。"""

    def __init__(self, tools: ct.ComputerTools, *, token: str | None, allowed_hosts=(), allowed_origins=(), bound_host="127.0.0.1"):
        self.tools = tools
        self.token = token
        self.core = McpCore(tools, is_http=True)
        self.allowed_origins = {o.rstrip("/").lower() for o in allowed_origins}
        hosts = {"localhost", "127.0.0.1", "[::1]", "::1"}
        if bound_host not in ("0.0.0.0", "::", ""):
            hosts.add(bound_host.lower())
        hosts |= {h.lower() for h in allowed_hosts}
        self.allowed_hosts = hosts

    @staticmethod
    def _host_only(hostport: str) -> str:
        h = hostport.strip().lower()
        if h.startswith("["):
            return h[: h.index("]") + 1] if "]" in h else h
        return h.rsplit(":", 1)[0] if ":" in h else h

    def check_request(self, headers: dict, path: str):
        """返回 None 表示放行,否则 (状态码, 说明)。"""
        host = headers.get("host", "")
        if self._host_only(host) not in self.allowed_hosts:
            return 403, f"Host {host!r} 不在允许列表里(防 DNS 重绑定)。用 --allowed-host 添加。"
        origin = headers.get("origin")
        if origin is not None and origin.rstrip("/").lower() not in self.allowed_origins:
            return 403, f"Origin {origin!r} 不被允许。用 --allowed-origin 添加。"
        if path != "/health" and self.token:
            given = ""
            auth = headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                given = auth[7:].strip()
            elif headers.get("x-api-key"):
                given = headers["x-api-key"].strip()
            if not hmac.compare_digest(given.encode(), self.token.encode()):
                return 401, "需要令牌:Authorization: Bearer <token>(或 X-API-Key)。"
        return None


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = SERVER_NAME

        def log_message(self, fmt, *a):  # 日志去 stdout,走 stderr 且简短
            sys.stderr.write(f"[http] {self.address_string()} {fmt % a}\n")

        # ---- 输出 ----
        _body_read = False

        def _settle_body(self):
            """回应之前,把没读的请求体读掉(太大就直接断开连接),否则 keep-alive 连接里残留的字节会被当成下一个请求。"""
            if self._body_read:
                return
            self._body_read = True
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0:
                return
            if n > MAX_BODY:
                self.close_connection = True
                return
            try:
                self.rfile.read(n)
            except OSError:
                self.close_connection = True

        def _send(self, status: int, body: bytes = b"", ctype="application/json", extra=None):
            self._settle_body()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, obj, extra=None):
            self._send(status, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), extra=extra)

        def _headers(self) -> dict:
            return {k.lower(): v for k, v in self.headers.items()}

        def _gate(self) -> bool:
            h = self._headers()
            bad = app.check_request(h, urlparse(self.path).path)
            if bad:
                extra = {"WWW-Authenticate": 'Bearer realm="vision-computer"'} if bad[0] == 401 else None
                self._json(bad[0], {"ok": False, "text": bad[1], "error": bad[1]}, extra)
                return False
            return True

        def _body(self):
            """读请求体。返回 (bytes|None);出错时已经回应过了。"""
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._json(400, {"ok": False, "text": "bad Content-Length"})
                return None
            if n > MAX_BODY:
                self.close_connection = True  # 没读的请求体还在连接里,不能再复用这条连接
                self._body_read = True
                self._json(413, {"ok": False, "text": f"请求体太大(最多 {MAX_BODY} 字节)"}, extra={"Connection": "close"})
                return None
            self._body_read = True
            return self.rfile.read(n) if n else b""

        # ---- 路由 ----
        def handle_one_request(self):
            self._body_read = False
            super().handle_one_request()

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/health":
                if not self._gate():
                    return
                return self._json(200, {"ok": True, "server": SERVER_NAME, "version": SERVER_VERSION,
                                        "halted": app.tools.halted, "read_only": app.tools.read_only,
                                        "coords": app.tools.coord_mode, "tools": len(app.tools.specs())})
            if not self._gate():
                return
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/mcp":
                return self._send(405, b"", extra={"Allow": "POST"})  # 无状态:没有 GET 事件流
            if u.path == "/tools":
                try:
                    fmt = q.get("format", "openai")
                    tl = ct.to_provider_tools(app.tools.specs(), fmt, strict=q.get("strict") in ("1", "true"), prefix=q.get("prefix", ""))
                except ValueError as e:
                    return self._json(400, {"ok": False, "text": str(e)})
                return self._json(200, tl)
            if u.path == "/openapi.json":
                host = self.headers.get("Host", "127.0.0.1")
                return self._json(200, openapi_doc(app.tools, q.get("server") or f"http://{host}"))
            if u.path in ("/screenshot.jpg", "/screenshot"):
                res = app.tools.call("screenshot")
                if res.is_error or not res.images:
                    return self._json(500, res.to_dict())
                return self._send(200, base64.b64decode(res.images[0][0]), ctype=res.images[0][1])
            return self._json(404, {"ok": False, "text": f"没有这个路径: {u.path}"})

        def do_POST(self):
            u = urlparse(self.path)
            if not self._gate():
                return
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            raw = self._body()
            if raw is None:
                return
            if u.path == "/mcp":
                try:
                    msg = json.loads(raw)
                except (ValueError, RecursionError):
                    status, resp = 400, err(None, PARSE_ERROR, "Parse error")
                else:
                    status, resp = app.core.handle(msg, self._headers())
                return self._send(status, b"" if resp is None else json.dumps(resp, ensure_ascii=False, separators=(",", ":")).encode())
            if u.path == "/resume":
                app.tools.resume()
                return self._json(200, {"ok": True, "text": "已解除紧急停止状态"})
            if u.path == "/call" or u.path.startswith("/call/"):
                try:
                    body = json.loads(raw) if raw.strip() else {}
                except (ValueError, RecursionError):
                    return self._json(400, {"ok": False, "text": "请求体不是合法 JSON"})
                if not isinstance(body, dict):
                    return self._json(400, {"ok": False, "text": "请求体必须是 JSON 对象"})
                if u.path == "/call":
                    name, args = body.get("name"), body.get("arguments", {})
                    call_id = str(body.get("id") or body.get("call_id") or q.get("call_id") or "call_0")
                    fmt = body.get("format") or q.get("format")
                else:
                    name, args, call_id, fmt = u.path[len("/call/"):], body, q.get("call_id", "call_0"), q.get("format")
                if isinstance(args, str):  # OpenAI 的 tool_calls[].function.arguments 是 JSON 字符串,直接兼容
                    try:
                        args = json.loads(args) if args.strip() else {}
                    except ValueError:
                        return self._json(400, {"ok": False, "text": "arguments 不是合法 JSON"})
                if not isinstance(name, str) or not any(s.name == name for s in app.tools.specs()):
                    return self._json(404, {"ok": False, "text": f"未知工具或当前被禁用: {name!r}。可用: {[s.name for s in app.tools.specs()]}"})
                res = app.tools.call(name, args)
                d = res.to_dict()
                if q.get("images") == "0":
                    d["images"] = [{"mime": i["mime"], "bytes": len(i["data"])} for i in d["images"]]
                try:
                    r = render_result(res, fmt, call_id, name)
                except ValueError as e:
                    return self._json(400, {"ok": False, "text": str(e)})
                if r is not None:
                    d["formatted"] = r
                return self._json(200, d)
            return self._json(404, {"ok": False, "text": f"没有这个路径: {u.path}"})

        def do_DELETE(self):
            if self._gate():
                self._send(405, b"", extra={"Allow": "POST"})

        do_PUT = do_PATCH = do_DELETE

    return Handler


def is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return host == "localhost"
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def make_http_server(tools: ct.ComputerTools, host: str, port: int, *, token: str | None, allowed_hosts=(), allowed_origins=()):
    app = App(tools, token=token, allowed_hosts=allowed_hosts, allowed_origins=allowed_origins, bound_host=host)
    srv = ThreadingHTTPServer((host, port), make_handler(app))
    srv.daemon_threads = True
    srv.app = app
    return srv


# ----------------------------------------------------------------------------
# 命令行
# ----------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="纯视觉电脑控制:给任意 agent 用的 MCP / HTTP 服务")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--stdio", action="store_true", help="MCP over stdio(默认)")
    mode.add_argument("--http", metavar="[HOST:]PORT", help="启动 HTTP 服务(MCP + REST),例如 8765 或 127.0.0.1:8765")
    mode.add_argument("--list-tools", metavar="FORMAT", nargs="?", const="openai",
                      help="打印工具定义后退出。FORMAT: mcp / openai / openai-responses / anthropic / gemini")
    mode.add_argument("--call", metavar="TOOL", help="直接执行一个工具后退出,参数用 --args 传 JSON")
    ap.add_argument("--args", default="{}", help="--call 的参数(JSON),如 '{\"x\":100,\"y\":200}'")
    ap.add_argument("--out", help="--call 返回的第一张图保存到这个文件")
    ap.add_argument("--strict", action="store_true", help="--list-tools openai 时输出 strict 模式的 schema")
    ap.add_argument("--coords", choices=["pixel", "norm1000"], default="pixel", help="坐标系:截图像素(默认)或 0~1000 归一化(Gemini 习惯)")
    ap.add_argument("--read-only", action="store_true", help="只提供看屏幕/找图的工具,不提供任何会动鼠标键盘的工具")
    ap.add_argument("--tools", help="只开放这些工具(逗号分隔),如 screenshot,click,type_text,press_key")
    ap.add_argument("--templates", default=None,
                    help="模板图片目录(默认:本次运行的临时目录,VC 退出时自动删除)")
    ap.add_argument("--max-edge", type=int, default=1280, help="截图最长边像素(默认 1280;OpenAI 可用 1024 省 token)")
    ap.add_argument("--delay", type=float, default=0.4, help="每个动作之后等多久让界面反应(秒,默认 0.4)")
    ap.add_argument("--rate", type=int, default=300, help="每分钟最多多少次动作(默认 300)")
    ap.add_argument("--window", metavar="标题", help="锁定到一个软件窗口:agent 只能看到并点击这个窗口(标题/软件名的一部分)。"
                    "注意:键盘快捷键(如 alt+tab)仍可能影响其它窗口")
    ap.add_argument("--no-windows", action="store_true", help="关闭窗口功能(list_windows / focus_window / screenshot 的 window 参数)")
    ap.add_argument("--dry-run", action="store_true", help="动作只回应'已执行'但不真的操作(调试用)")
    ap.add_argument("--log", help="审计日志文件(JSON Lines)")
    ap.add_argument("--log-text", action="store_true", help="审计日志里也记录 type_text 输入的原文(默认只记长度,避免泄露密码)")
    ap.add_argument("--token", default=os.environ.get("COMPUTER_TOKEN"), help="HTTP 令牌(也可用环境变量 COMPUTER_TOKEN);不填则随机生成并打印")
    ap.add_argument("--no-auth", action="store_true", help="HTTP 不要令牌(只允许在 127.0.0.1 上用)")
    ap.add_argument("--allow-remote", action="store_true", help="允许绑定非本机地址(必须有令牌;建议再加 HTTPS 反向代理)")
    ap.add_argument("--allowed-host", action="append", default=[], help="额外允许的 Host 头(可多次)")
    ap.add_argument("--allowed-origin", action="append", default=[], help="额外允许的 Origin(可多次;默认带 Origin 的浏览器请求一律拒绝)")
    return ap


def build_tools(args) -> ct.ComputerTools:
    log_fh = None
    audit = None
    if args.log:
        log_fh = open(args.log, "a", encoding="utf-8", buffering=1)
        lock = threading.Lock()

        def audit(rec):
            with lock:
                log_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    allowed = {t.strip() for t in args.tools.split(",") if t.strip()} if args.tools else None
    return ct.ComputerTools(coord_mode=args.coords, template_dir=args.templates, max_edge=args.max_edge, read_only=args.read_only,
                            allowed=allowed, delay=args.delay, dry_run=args.dry_run, max_actions_per_min=args.rate,
                            audit=audit, log_text=args.log_text,
                            window_manager=None if args.no_windows else "auto", lock_window=args.window)


def main(argv=None) -> None:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass
    args = build_parser().parse_args(argv)
    try:
        tools = build_tools(args)
    except ValueError as e:
        sys.exit(f"参数错误: {e}")

    if tools.window_unavailable_reason and not args.no_windows:
        print(f"[{SERVER_NAME}] 提示:窗口功能不可用({tools.window_unavailable_reason}),只能操作整个屏幕。", file=sys.stderr)

    if args.list_tools is not None:
        try:
            print(json.dumps(ct.to_provider_tools(tools.specs(), args.list_tools, strict=args.strict), ensure_ascii=False, indent=2))
        except ValueError as e:
            sys.exit(str(e))
        return

    if args.call:
        try:
            a = json.loads(args.args)
        except ValueError:
            sys.exit("--args 不是合法 JSON")
        res = tools.call(args.call, a)
        print(res.text)
        if res.data is not None:
            print(json.dumps(res.data, ensure_ascii=False))
        if args.out and res.images:
            Path(args.out).write_bytes(base64.b64decode(res.images[0][0]))
            print(f"图片已保存到 {args.out}")
        sys.exit(1 if res.is_error else 0)

    if args.http:
        hp = args.http
        host, _, port = hp.rpartition(":") if ":" in hp else ("", "", hp)
        host = host or "127.0.0.1"
        try:
            port = int(port)
        except ValueError:
            sys.exit("--http 的端口不对,应为 8765 或 127.0.0.1:8765")
        remote = not is_loopback(host)
        if remote and not args.allow_remote:
            sys.exit(f"拒绝绑定到 {host}:这会让局域网/公网上的人都能控制你的电脑。确实需要的话加 --allow-remote(并务必使用令牌 + HTTPS)。")
        if args.no_auth and remote:
            sys.exit("--no-auth 只能用在 127.0.0.1 上。")
        token = None if args.no_auth else (args.token or secrets.token_urlsafe(24))
        srv = make_http_server(tools, host, port, token=token, allowed_hosts=args.allowed_host, allowed_origins=args.allowed_origin)
        shown = f"http://{host}:{srv.server_address[1]}"
        print(f"[{SERVER_NAME}] HTTP 服务已启动:{shown}")
        print(f"  MCP 端点:  POST {shown}/mcp         (Streamable HTTP,协议 {MODERN_VERSIONS[0]};兼容旧版 {LEGACY_VERSIONS[-1]}~{LEGACY_VERSIONS[0]})")
        print(f"  REST:      GET {shown}/tools?format=openai|gemini|anthropic|mcp   POST {shown}/call/<工具名>")
        print(f"  OpenAPI:   {shown}/openapi.json       健康检查: {shown}/health")
        if token:
            print(f"  令牌:      {token}" + ("   (随机生成,每次启动都会变;固定用 --token 或环境变量 COMPUTER_TOKEN)" if not args.token else ""))
            print("             请求头:Authorization: Bearer <令牌>")
        else:
            print("  [注意] 已关闭令牌校验(--no-auth)。本机上任何程序都能控制这台电脑。")
        print(f"  工具 {len(tools.specs())} 个,坐标 {tools.coord_mode}{',只读' if tools.read_only else ''}。紧急停止:鼠标甩到屏幕左上角;解除:POST /resume 或重启。")
        sys.stdout.flush()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止。")
        finally:
            tools.cancel()
            srv.server_close()
            tools.close()
        return

    if sys.stdin.isatty():
        print("这是 MCP stdio 服务,通常由 MCP 客户端启动(把本命令填进客户端配置)。想直接试用请看 --help(--call / --list-tools / --http)。", file=sys.stderr)
    try:
        serve_stdio(tools)
    finally:
        tools.close()


if __name__ == "__main__":
    main()
