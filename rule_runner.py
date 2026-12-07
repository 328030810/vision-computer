#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rule_runner.py —— 规则模式:本地高速盯屏,"看到什么就做什么";遇到不认识的画面才叫 Claude 帮忙。

    1. Claude(或你)负责慢的部分:定规则、处理意外。
    2. 本机负责快的部分:每隔几十毫秒截一次屏,用模板匹配判断画面,命中规则就直接点击/按键,不经过 API。
    3. 需要时才叫 Claude:加上 --ask-claude 后,如果有一段时间(unknown_after 秒)既没有规则命中、
       也认不出任何"待机画面"(规则文件里的 idle 列表,即正常等待时屏幕上一定有的标志),
       就把当前屏幕交给 Claude 处理(比如关掉意外弹窗),处理完本地循环继续。

Phase 4:盯屏循环由 ``automation.rule_engine.RuleEngine`` 完成,只依赖
ComputerInterface / LocatorInterface;Anthropic SDK 只在真正使用 --ask-claude
时按需导入,--ask-claude 关闭时本地规则模式完全不需要 anthropic。

用法:
    python rule_runner.py rules.json                  # 开始盯屏
    python rule_runner.py rules.json --dry-run        # 只打印"会触发哪条规则",不真的点(调规则时用)
    python rule_runner.py rules.json --ask-claude     # 开启"不认识的画面问 Claude"(会产生 API 费用)

紧急停止:把鼠标猛地甩到屏幕【左上角】,或在终端按 Ctrl+C。
规则文件格式见 README。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from argparse import Namespace
from pathlib import Path

from vision_computer.automation.actions import describe
from vision_computer.automation.rule_engine import Rule, RuleEngine, RuleEngineError
from vision_computer.computer import get_computer
from vision_computer.core.errors import ComputerConnectionError, ComputerError, LocatorError, RuleError
from vision_computer.locator.image_locator import ImageLocator, backend_name as match_backend_name

try:
    import pyautogui
except ImportError as e:
    # Never call sys.exit() at import time: this module is importable as a library.
    raise ImportError(
        f"缺少依赖:{e.name or e}。请先运行:pip install -r requirements.txt"
    ) from e

#: Kept as a module-level name for compatibility.  The Anthropic SDK itself is
#: imported lazily inside :func:`assist`, so local rule mode works without it.
DEFAULT_MODEL = os.environ.get("VISION_AGENT_MODEL", "claude-sonnet-5-5")


def assist(args, ex_assist, screen, goal: str, rules, unknown_after: float,
           n: int, rules_path: Path) -> None:
    """长时间没有规则命中:把当前屏幕交给 Claude 处理一小段,并把它做的动作录到 *_assistN.json 供你查看。

    The Anthropic SDK and the legacy agent loop are imported only here, when
    ``--ask-claude`` actually needs them.
    """
    try:
        import anthropic
        from vision_agent import Recorder, agent_loop
    except ImportError as e:  # noqa: BLE001
        raise RuleError(f"--ask-claude 需要额外依赖: {e.name}") from e
    if screen is None or ex_assist is None:
        from vision_computer.computer.desktop import PyAutoGUIScreen, PyAutoGUIExecutor
        screen = screen if screen is not None else PyAutoGUIScreen()
        ex_assist = (ex_assist if ex_assist is not None
                     else PyAutoGUIExecutor(screen, delay=0.5))
    names = "、".join(r.name for r in rules) or "(无)"
    prompt = (
        f"A local rule engine is running this task: {goal or '(no description given)'}\n"
        f"For the last {unknown_after:g} seconds none of its rules recognised the current screen. "
        f"The screens it knows how to handle are: {names}.\n"
        "Take a screenshot, work out what is going on, and handle it so the task can continue "
        "(for example close an unexpected popup, wait for loading to finish, or dismiss an error). "
        "Do not do anything consequential or irreversible without asking me. "
        "When the screen is back to a normal state, or you cannot fix it, reply briefly with what you did."
    )
    client = anthropic.Anthropic(max_retries=4)
    log_path = rules_path.with_name(f"{rules_path.stem}_assist{n}.json")
    ex_assist.recorder = Recorder(log_path, f"assist #{n}: {goal}")
    try:
        agent_loop(client, Namespace(model=args.model, max_steps=args.assist_steps,
                                     confirm=args.confirm),
                   ex_assist, [{"role": "user", "content": prompt}])
    finally:
        ex_assist.recorder.save(screen)


def main() -> None:
    ap = argparse.ArgumentParser(description="规则模式:本地高速盯屏,看到什么做什么(不认识的画面可选问 Claude)")
    ap.add_argument("rules", help="规则文件(JSON)")
    ap.add_argument("--poll", type=float, default=0.1, help="两次检查之间的间隔秒数(默认 0.1)")
    ap.add_argument("--timeout", type=float, default=None, help="最长运行秒数(默认 600;--dry-run 默认 30)")
    ap.add_argument("--max-actions", type=int, default=10000, help="最多触发多少次规则(默认 10000)")
    ap.add_argument("--countdown", type=int, default=3, help="开始前的倒计时秒数(默认 3)")
    ap.add_argument("--dry-run", action="store_true", help="只打印会触发哪条规则,不真的操作鼠标键盘")
    ap.add_argument("--ask-claude", action="store_true", help="长时间没有规则命中时,叫 Claude 处理(需要 API Key,会产生费用)")
    ap.add_argument("--unknown-after", type=float, default=None, help="多少秒没有规则命中就算'不认识的画面'(默认取规则文件里的值,再默认 10)")
    ap.add_argument("--max-assists", type=int, default=3, help="最多叫 Claude 几次(默认 3,防止费用失控)")
    ap.add_argument("--assist-steps", type=int, default=8, help="每次叫 Claude,最多让它操作几轮(默认 8)")
    ap.add_argument("--model", default=os.environ.get("VISION_AGENT_MODEL", DEFAULT_MODEL))
    ap.add_argument("--confirm", action="store_true", help="Claude 处理意外时,每个动作执行前先问你")
    args = ap.parse_args()

    path = Path(args.rules)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw_rules = data["rules"]
    except Exception as e:  # noqa: BLE001
        sys.exit(f"读不了规则文件 {path}: {e}")
    del raw_rules
    base, rec = path.parent, data.get("screen")
    goal = data.get("goal") or data.get("task", "")
    unknown_after = args.unknown_after if args.unknown_after is not None else float(data.get("unknown_after", 10))
    timeout = args.timeout if args.timeout is not None else (30.0 if args.dry_run else 600.0)

    if args.ask_claude and not args.dry_run and not (
            os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        sys.exit("--ask-claude 需要 API Key。请先设置环境变量 ANTHROPIC_API_KEY(见 README)。")

    computer = None
    try:
        computer = get_computer(dry_run=args.dry_run, delay=0.0)
        computer.connect()
        locator = ImageLocator(base)
        engine = RuleEngine(
            computer, locator,
            base_dir=base,
            poll=args.poll,
            timeout=timeout,
            max_actions=args.max_actions,
            unknown_after=unknown_after if args.ask_claude else None,
            dry_run=args.dry_run,
        )
        try:
            ruleset = engine.load_rules(data, base_dir=base)
        except RuleError as e:
            sys.exit(f"[规则有误] {e}")
        rules = ruleset.rules
        stop = ruleset.stop
        idle = ruleset.idle
        if not rules:
            sys.exit("规则文件里没有规则。")

        print(f"规则文件: {path}   目标: {goal}")
        print(f"{len(rules)} 条规则   图像匹配后端: {match_backend_name()}   间隔 {args.poll}s   最长 {timeout:g}s"
              f"{'   dry-run' if args.dry_run else ''}{'   问Claude:开(' + str(unknown_after) + 's无命中)' if args.ask_claude else ''}")
        for r in rules:
            print(f"   - {r.name}  ←  {r.image or describe('condition', r.condition.to_dict())}  "
                  f"(阈值 {r.threshold}, 冷却 {r.cooldown}s"
                  f"{', 最多 ' + str(r.max_times) + ' 次' if r.max_times else ''})")
        if stop:
            print(f"   结束条件: 看到 {stop.image or 'condition'}")
        for r in idle:
            print(f"   待机画面: {r.name}  ←  {r.image}(认得它就不叫 Claude)")
        if args.ask_claude and not idle:
            print("   [提示] 没有配置 idle(待机画面):正常的等待时间也可能被当成'不认识的画面'。"
                  "建议加 idle,或把 unknown_after 设得比最长的正常等待更长。")
        print("紧急停止: 把鼠标甩到屏幕左上角;或在本终端按 Ctrl+C。")
        for i in range(args.countdown, 0, -1):
            print(f"  {i} 秒后开始,请切换到要操作的画面...", end="\r", flush=True)
            time.sleep(1)
        print(" " * 60, end="\r")

        limit_msg: list[str] = []

        def on_unknown(n: int) -> bool:
            if args.dry_run:
                print(f"  [{unknown_after:g} 秒没有规则命中:(dry-run)这里会叫 Claude 处理]")
                return True
            if n > args.max_assists:
                limit_msg.append(f"\n[停止] 已经叫过 Claude {n - 1} 次仍然没有规则命中,不再继续(可用 --max-assists 调整)。")
                return False
            print(f"\n  [{unknown_after:g} 秒没有规则命中 → 叫 Claude 处理(第 {n}/{args.max_assists} 次)")
            assist(args, None, None, goal, rules, unknown_after, n, path)
            print("  [Claude 处理完毕] 回到本地盯屏\n")
            return True

        res = engine.run(
            timeout=timeout,
            max_actions=args.max_actions,
            unknown_after=unknown_after if args.ask_claude else None,
            dry_run=args.dry_run,
            on_unknown=on_unknown if args.ask_claude else None,
            log=print,
        )
        st = res.status
        if st == "timeout":
            if stop:
                sys.exit(f"\n[超时] {timeout:g} 秒内没有等到结束条件。共触发 {res.fired} 次规则。")
            print(f"\n[到时间了] 运行满 {timeout:g} 秒,共触发 {res.fired} 次规则。")
        elif st == "max_actions":
            print(f"\n[停止] 已达到 --max-actions {args.max_actions}。")
        elif st == "assist_limit":
            sys.exit(limit_msg[0] if limit_msg else "\n[停止] 不再叫 Claude。")
        elif st in ("pause_timeout", "error", "cancelled"):
            sys.exit(f"\n[停止] {res.error or st}")
        print(f"共检查画面 {res.cycles} 次,单次最慢 {res.slowest_ms}ms,叫 Claude {res.unknowns} 次。")
        for r in rules:
            print(f"   「{r.name}」触发 {r.times} 次")
    except pyautogui.FailSafeException:
        sys.exit("\n[紧急停止] 检测到鼠标在屏幕左上角,已中止。")
    except KeyboardInterrupt:
        sys.exit("\n[已中止]")
    except LocatorError as e:
        sys.exit(f"\n[图像匹配出错] {e}")
    except ComputerConnectionError as e:
        sys.exit(f"\n[无法连接桌面] {e}")
    except (RuleEngineError, RuleError) as e:
        sys.exit(f"\n[规则引擎出错] {e}")
    except ComputerError as e:
        sys.exit(f"\n[电脑操作出错] {e}")
    except Exception as e:  # noqa: BLE001 - CLI boundary (includes lazy anthropic errors)
        sys.exit(f"\n[出错] {type(e).__name__}: {e}")
    finally:
        if computer is not None:
            try:
                computer.disconnect()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    main()
