#!/usr/bin/env python3
"""Claude(Messages API + 自定义工具)通过 HTTP 接口控制电脑的最小循环。

说明:Claude 另有官方的 computer_use 内置工具(见 vision_agent.py),那条路对 Claude 效果最好;
这个示例演示的是"把同一套通用工具给 Claude 用"——好处是和其它模型共用一套工具、一个服务,还能用本地快速盯屏(run_rules)。

先启动服务:  python computer_server.py --http 8765
再运行:      ANTHROPIC_API_KEY=... COMPUTER_TOKEN=令牌 python examples/anthropic_agent.py "打开计算器算 12*34"

注意:和 Anthropic API 的对接部分只用脚本化的假客户端验证过循环逻辑,没有用真实接口跑过。
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from computer_client import ComputerClient  # noqa: E402

SYSTEM = ("You control the user's computer by looking at screenshots. Take a screenshot first, act step by step, "
          "and verify with a screenshot after actions. Stop and tell the user when done or if blocked.")


def run(client, pc: ComputerClient, task: str, model: str, max_steps: int = 30) -> str:
    tools = pc.tools("anthropic")
    messages = [{"role": "user", "content": task}]
    for _ in range(max_steps):
        resp = client.messages.create(model=model, max_tokens=2048, system=SYSTEM, tools=tools, messages=messages)
        blocks = [b if isinstance(b, dict) else b.model_dump() for b in resp.content]
        messages.append({"role": "assistant", "content": blocks})
        uses = [b for b in blocks if b["type"] == "tool_use"]
        if not uses:
            return "".join(b.get("text", "") for b in blocks if b["type"] == "text")
        results = [pc.call(u["name"], u["input"], fmt="anthropic", call_id=u["id"])["formatted"] for u in uses]
        messages.append({"role": "user", "content": results})
    return "(达到最大步数)"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("task")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--max-steps", type=int, default=30)
    a = ap.parse_args()
    import anthropic
    print(run(anthropic.Anthropic(), ComputerClient(a.url), a.task, a.model, a.max_steps))
