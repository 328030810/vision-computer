#!/usr/bin/env python3
"""用官方 MCP Python SDK(pip install mcp)连接本服务,列出工具并截一张图。

    # 方式 A:SDK 自己用 stdio 启动服务
    python examples/mcp_client.py --stdio
    # 方式 B:连已经在跑的 HTTP 服务
    COMPUTER_TOKEN=令牌 python examples/mcp_client.py --url http://127.0.0.1:8765/mcp

这套连接方式(stdio / HTTP × 新旧协议)已用 mcp 2.3.0 在模拟屏幕上测试通过。
"""
import argparse
import asyncio
import base64
import os
import sys
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

SERVER = str(Path(__file__).resolve().parent.parent / "computer_server.py")


async def main(a) -> None:
    if a.url:
        import httpx2
        from mcp.client.streamable_http import streamable_http_client
        hc = httpx2.AsyncClient(headers={"Authorization": f"Bearer {os.environ.get('COMPUTER_TOKEN', '')}"})
        target = streamable_http_client(a.url, http_client=hc)
    else:
        target = StdioServerParameters(command=sys.executable, args=[SERVER])
    async with Client(target) as c:
        print("协议版本:", c.protocol_version, "  服务:", c.server_info.name if c.server_info else "?")
        print("工具:", [t.name for t in (await c.list_tools()).tools])
        r = await c.call_tool("screenshot", {})
        print(r.content[0].text)
        Path("mcp_shot.jpg").write_bytes(base64.b64decode(r.content[1].data))
        print("截图已保存到 mcp_shot.jpg")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--stdio", action="store_true")
    g.add_argument("--url")
    asyncio.run(main(ap.parse_args()))
