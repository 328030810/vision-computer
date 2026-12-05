#!/usr/bin/env python3
"""OpenAI(Chat Completions + 函数调用)通过 HTTP 接口控制电脑的最小循环。

先启动服务:  python computer_server.py --http 8765          (记下打印的令牌;建议 --max-edge 1024 省 token)
再运行:      OPENAI_API_KEY=... COMPUTER_TOKEN=令牌 python examples/openai_agent.py --model <支持图片输入的模型名> "打开计算器算 12*34"

注意:本文件的"和模型 API 的对接部分"未用真实 OpenAI 接口测试过(只用脚本化的假客户端验证过循环逻辑);
以 OpenAI 官方文档为准,模型名请自己填。
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from computer_client import ComputerClient  # noqa: E402

SYSTEM = ("You control the user's computer by looking at screenshots. Take a screenshot first, act step by step, "
          "and verify with a screenshot after actions. Stop and tell the user when done or if blocked.")


def run(oa, pc: ComputerClient, task: str, model: str, max_steps: int = 30) -> str:
    tools = pc.tools("openai")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]
    for _ in range(max_steps):
        resp = oa.chat.completions.create(model=model, messages=messages, tools=tools, parallel_tool_calls=False)
        msg = resp.choices[0].message
        messages.append(msg if isinstance(msg, dict) else msg.model_dump(exclude_none=True))
        calls = (msg.get("tool_calls") if isinstance(msg, dict) else msg.tool_calls) or []
        if not calls:
            return (msg.get("content") if isinstance(msg, dict) else msg.content) or ""
        followups = []
        for tc in calls:
            tc = tc if isinstance(tc, dict) else tc.model_dump()
            res = pc.call(tc["function"]["name"], tc["function"]["arguments"], fmt="openai", call_id=tc["id"])
            tool_msg, *image_msgs = res["formatted"]     # tool 消息必须紧跟在 assistant 消息后面;图片放在后面的 user 消息里
            messages.append(tool_msg)
            followups += image_msgs
        messages += followups
    return "(达到最大步数)"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("task")
    ap.add_argument("--model", required=True)
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--max-steps", type=int, default=30)
    a = ap.parse_args()
    from openai import OpenAI
    print(run(OpenAI(), ComputerClient(a.url), a.task, a.model, a.max_steps))
