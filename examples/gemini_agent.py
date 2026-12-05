#!/usr/bin/env python3
"""Gemini(google-genai SDK + 函数声明)通过 HTTP 接口控制电脑的最小循环。

先启动服务(Gemini 习惯 0~1000 归一化坐标):  python computer_server.py --http 8765 --coords norm1000
再运行:  GEMINI_API_KEY=... COMPUTER_TOKEN=令牌 python examples/gemini_agent.py --model <支持图片输入的模型名> "打开计算器算 12*34"

注意:和 Gemini API 的对接部分未用真实接口测试过(只用脚本化的假客户端验证过循环逻辑);以 Google 官方文档为准,模型名请自己填。
"""
import argparse
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from computer_client import ComputerClient  # noqa: E402

SYSTEM = ("You control the user's computer by looking at screenshots. Take a screenshot first, act step by step, "
          "and verify with a screenshot after actions. Stop and tell the user when done or if blocked.")


def run(genai_client, types, pc: ComputerClient, task: str, model: str, max_steps: int = 30) -> str:
    decls = pc.tools("gemini")["function_declarations"]
    config = types.GenerateContentConfig(system_instruction=SYSTEM, tools=[types.Tool(function_declarations=decls)])
    contents = [types.Content(role="user", parts=[types.Part.from_text(text=task)])]
    for _ in range(max_steps):
        resp = genai_client.models.generate_content(model=model, contents=contents, config=config)
        cand = resp.candidates[0].content
        contents.append(cand)
        calls = [p.function_call for p in cand.parts if getattr(p, "function_call", None)]
        if not calls:
            return "".join(p.text for p in cand.parts if getattr(p, "text", None))
        parts = []
        for fc in calls:
            res = pc.call(fc.name, dict(fc.args or {}))
            parts.append(types.Part.from_function_response(name=fc.name, response={"result": res["text"], "ok": res["ok"]}))
            for im in res["images"]:  # 截图作为紧跟着的图片 part 一起回给模型
                parts.append(types.Part.from_bytes(data=base64.b64decode(im["data"]), mime_type=im["mime"]))
        contents.append(types.Content(role="user", parts=parts))
    return "(达到最大步数)"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("task")
    ap.add_argument("--model", required=True)
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--max-steps", type=int, default=30)
    a = ap.parse_args()
    from google import genai
    from google.genai import types
    print(run(genai.Client(), types, ComputerClient(a.url), a.task, a.model, a.max_steps))
