#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
macro_runner.py —— 本地回放脚本:不调用 API、不联网,直接用本地鼠标键盘高速执行。

脚本(JSON)可以由 vision_agent.py --record 录制,也可以手写(见 README)。

Phase 4:实际执行由 ``automation.macro_engine.MacroEngine`` 完成,只通过
ComputerInterface / LocatorInterface 两个抽象端口操作电脑;本文件是命令行外壳,
负责参数解析、倒计时、锚点校验和构建真实后端。

用法:
    python macro_runner.py demo.json                   # 按录制时的节奏回放
    python macro_runner.py demo.json --fast --speed 4  # 加速:去掉移动动画,等待时间缩到 1/4
    python macro_runner.py demo.json --loop 10         # 循环 10 次
    python macro_runner.py demo.json --verify          # 点击前先比对屏幕,不一致就停,防止点偏
    python macro_runner.py demo.json --dry-run         # 只列出步骤,不执行

紧急停止:把鼠标猛地甩到屏幕【左上角】。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from vision_computer.automation.actions import (
    IMAGE_STEPS,
    anchor_box,
    describe,
    render_arguments,
    scale_input,
)
from vision_computer.automation.macro_engine import MacroEngine, MacroError, MacroStep
from vision_computer.computer import get_computer
from vision_computer.core.errors import ComputerConnectionError
from vision_computer.core.models import ActionResult, Action, Device, Screenshot
from vision_computer.interfaces.computer import ComputerInterface
from vision_computer.locator.image_locator import ImageLocator

try:
    import pyautogui
    from PIL import Image, ImageChops, ImageStat
except ImportError as e:
    # Never call sys.exit() at import time: this module is importable as a library.
    raise ImportError(
        f"缺少依赖:{e.name or e}。请先运行:pip install -r requirements.txt"
    ) from e


# 本地专用步骤(不是 Claude 的电脑控制动作):靠图像匹配"等画面"或"按图片找位置点击"
CLICKS = {"left_click", "right_click", "middle_click", "double_click", "triple_click"}


class _ExecutorComputer(ComputerInterface):
    """Compatibility adapter: expose a legacy Screen/Executor as a Computer port.

    Deprecated.  It exists only so the historical ``run_image_step`` helper can
    keep its signature; the command-line path uses ``computer.get_computer()``
    and a real ComputerInterface backend.
    """

    def __init__(self, screen, executor):
        self._screen = screen
        self._executor = executor
        self._device = Device(id="legacy:macro", name="legacy macro executor",
                              platform="legacy", kind="desktop")

    @property
    def name(self) -> str:
        return "legacy-executor"

    @property
    def platform(self) -> str:
        return "legacy"

    @property
    def device(self) -> Device:
        return self._device

    @property
    def connected(self) -> bool:
        return True

    def connect(self) -> None:
        return None

    def disconnect(self) -> None:
        return None

    def get_screenshot(self, *, region=None, save_path=None) -> Screenshot:
        image = self._screen.grab_resized()
        return Screenshot(image=image, width=image.width, height=image.height,
                          version=int(getattr(self._screen, "version", 1) or 1))

    def _run(self, name: str, arguments: dict[str, Any]) -> ActionResult:
        output = self._executor.run(name, arguments)
        return ActionResult(action=Action(name=name, arguments=arguments),
                            ok=True, output=output)

    def click(self, x, y, *, button="left", count=1, hold_keys=None) -> ActionResult:
        name = {(("left", 1)): "left_click", ("right", 1): "right_click",
                ("middle", 1): "middle_click", ("left", 2): "double_click",
                ("left", 3): "triple_click"}.get((button, int(count)))
        if name is None:
            raise ValueError(f"unsupported click {button!r} x{count}")
        arguments: dict[str, Any] = {"coordinate": [x, y]}
        if hold_keys:
            arguments["text"] = hold_keys
        return self._run(name, arguments)

    def double_click(self, x, y, *, button="left", hold_keys=None) -> ActionResult:
        return self.click(x, y, button="left", count=2, hold_keys=hold_keys)

    def move(self, x, y) -> ActionResult:
        return self._run("mouse_move", {"coordinate": [x, y]})

    def drag(self, start, end, *, button="left", hold_keys=None) -> ActionResult:
        arguments: dict[str, Any] = {"start_coordinate": list(start),
                                     "coordinate": list(end)}
        if hold_keys:
            arguments["text"] = hold_keys
        return self._run("left_click_drag", arguments)

    def type_text(self, text) -> ActionResult:
        return self._run("type", {"text": text})

    def press_key(self, keys, *, repeat=1) -> ActionResult:
        return self._run("key", {"text": keys, "repeat": repeat})

    def scroll(self, direction, amount=3, *, x=None, y=None, hold_keys=None) -> ActionResult:
        arguments: dict[str, Any] = {"scroll_direction": direction,
                                     "scroll_amount": amount}
        if x is not None and y is not None:
            arguments["coordinate"] = [x, y]
        if hold_keys:
            arguments["text"] = hold_keys
        return self._run("scroll", arguments)

    def get_capabilities(self):
        return []


def run_image_step(name: str, inp: dict, rec, now, base: Path, screen, ex, idx: int) -> None:
    """Deprecated compatibility helper for one image step.

    Phase 4 executes image steps inside :class:`automation.macro_engine.MacroEngine`
    through the LocatorInterface.  This wrapper keeps the original signature for
    external callers and delegates to the engine.
    """
    adapter = _ExecutorComputer(screen, ex)
    engine = MacroEngine(adapter, ImageLocator(base), base_dir=base)
    target_now = tuple(now) if now else None
    engine.recorded_size = target_now
    engine.current_size = target_now
    step = MacroStep(index=int(idx), name=name, input=dict(inp))
    engine.steps = [step]
    result = engine.execute()
    if result.status != "completed":
        raise MacroError(result.error or f"step {idx} failed")


def _anchor_diff_image(img, inp: dict, anchor_file: Path, rec, now) -> float:
    w, h = img.size
    sx, sy = (now[0] / rec[0], now[1] / rec[1]) if rec else (1.0, 1.0)
    c = inp.get("start_coordinate") or inp.get("coordinate")
    if not c:
        raise MacroError("锚点校验需要 coordinate 字段")
    box = anchor_box(c[0], c[1], w, h, sx, sy)
    cur = img.crop(box).convert("L").resize((32, 32))
    ref = Image.open(anchor_file).convert("L").resize((32, 32))
    return ImageStat.Stat(ImageChops.difference(cur, ref)).mean[0]


def anchor_diff(screen, inp: dict, anchor_file: Path, rec, now) -> float:
    """点击处周围当前画面与录制时小图的平均灰度差(0=完全一样,255=完全相反)。"""
    return _anchor_diff_image(screen.grab_resized(), inp, anchor_file, rec, now)


def _scale_for_display(step: MacroStep, engine: MacroEngine) -> dict[str, Any]:
    rendered = render_arguments(step.input, engine.variables)
    return scale_input(rendered, engine.recorded_size, engine.current_size)


def main() -> None:
    ap = argparse.ArgumentParser(description="本地回放动作脚本(不调用 API)")
    ap.add_argument("macro", help="脚本文件(JSON)")
    ap.add_argument("--speed", type=float, default=1.0, help="加速倍数,作用于每步之间的等待(默认 1)")
    ap.add_argument("--fast", action="store_true", help="去掉鼠标移动动画和打字间隔,尽可能快")
    ap.add_argument("--loop", type=int, default=1, help="循环次数(默认 1)")
    ap.add_argument("--interval", type=float, default=1.0, help="两轮循环之间的间隔秒数(默认 1)")
    ap.add_argument("--start-at", type=int, default=1, help="从第几步开始(默认 1)")
    ap.add_argument("--verify", action="store_true", help="点击前比对屏幕,画面和录制时不一致就停下")
    ap.add_argument("--tolerance", type=float, default=25.0, help="--verify 的容差,越大越宽松(默认 25)")
    ap.add_argument("--verify-timeout", type=float, default=3.0, help="--verify 最多等多少秒让画面变对(默认 3)")
    ap.add_argument("--on-mismatch", choices=("stop", "warn"), default="stop", help="画面不一致时:停下(默认)或只警告")
    ap.add_argument("--countdown", type=int, default=3, help="开始前的倒计时秒数(默认 3)")
    ap.add_argument("--dry-run", action="store_true", help="只打印步骤,不操作鼠标键盘")
    args = ap.parse_args()
    if args.speed <= 0 or args.loop < 1:
        sys.exit("--speed 必须大于 0,--loop 至少为 1。")

    path = Path(args.macro)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        steps_raw = data["steps"]
    except Exception as e:  # noqa: BLE001
        sys.exit(f"读不了脚本 {path}: {e}")
    del steps_raw
    rec = data.get("screen")
    base = path.parent

    computer = None
    engine = None
    try:
        computer = get_computer(dry_run=args.dry_run, delay=0.0)
        if args.fast:
            executor = getattr(computer, "executor", None)
            if executor is not None:
                executor.move_duration, executor.drag_duration, executor.type_interval = 0.0, 0.15, 0.0
        computer.connect()
        engine = MacroEngine(
            computer,
            ImageLocator(base),
            base_dir=base,
            dry_run=args.dry_run,
            speed=args.speed,
            on_error="stop",
        )
        engine.load_macro(path, base_dir=base)
        selected = [step for step in engine.steps if step.index >= max(1, args.start_at)]
        if not selected:
            sys.exit("没有要执行的步骤。")

        # Establish the current screenshot size once, like the legacy runner.
        if not args.dry_run:
            engine.capture(force=True)
            now = engine.current_size
            if rec and now and abs(rec[0] / rec[1] - now[0] / now[1]) > 0.02:
                print(f"[警告] 录制时屏幕比例 {rec[0]}x{rec[1]} 与现在 {now[0]}x{now[1]} 不同,坐标可能不准。")
        else:
            engine.current_size = (tuple(rec) if isinstance(rec, (list, tuple)) and len(rec) == 2
                                   else engine.current_size)

        total = len(selected)
        print(f"脚本: {path}  任务: {data.get('task', '')}")
        print(f"{total} 步 × {args.loop} 轮   speed={args.speed}{'  fast' if args.fast else ''}"
              f"{'  verify' if args.verify else ''}{'  dry-run' if args.dry_run else ''}")
        print("紧急停止: 把鼠标甩到屏幕左上角;或在本终端按 Ctrl+C。")
        for i in range(args.countdown, 0, -1):
            print(f"  {i} 秒后开始,请切换到要操作的画面...", end="\r", flush=True)
            time.sleep(1)
        print(" " * 60, end="\r")

        def on_loop_start(repeat: int, loops: int) -> None:
            if loops > 1:
                print(f"=== 第 {repeat}/{loops} 轮 ===")

        def on_step_start(step: MacroStep) -> None:
            print(f"  [{step.index}] {describe(step.name, _scale_for_display(step, engine))}")

        def on_step_finish(record) -> None:
            if record.name in IMAGE_STEPS and record.output:
                print(f"       {record.output}")

        def guard(step: MacroStep, _context) -> None:
            anchor = step.raw.get("anchor")
            if args.dry_run or not (args.verify and anchor):
                return
            anchor_file = base / anchor
            if not anchor_file.exists():
                print(f"       [警告] 找不到锚点图 {anchor_file},跳过校验")
                return
            deadline = time.time() + args.verify_timeout
            while True:
                shot = engine.capture(force=True)
                image = getattr(shot, "image", shot)
                now_size = (image.width, image.height)
                prepared = scale_input(
                    render_arguments(step.input, engine.variables),
                    engine.recorded_size, now_size,
                )
                distance = _anchor_diff_image(image, prepared, anchor_file, rec, now_size)
                if distance <= args.tolerance:
                    return
                if time.time() >= deadline:
                    msg = (f"第 {step.index} 步:点击位置周围的画面和录制时不一致"
                           f"(差异 {distance:.1f} > 容差 {args.tolerance})。"
                           "窗口可能挪了位置、还没加载完,或界面变了。")
                    if args.on_mismatch == "stop":
                        raise MacroError(msg)
                    print(f"       [警告] {msg}")
                    return
                time.sleep(0.3)

        t0 = time.time()
        result = engine.execute(
            on_loop_start=on_loop_start,
            on_step_start=on_step_start,
            on_step_finish=on_step_finish,
            guard=guard,
        )
        if result.status == "completed":
            print(f"\n完成:{total} 步 × {args.loop} 轮,用时 {time.time() - t0:.1f} 秒。")
        elif result.status == "cancelled":
            sys.exit(f"\n[已中止] {result.error or ''}".rstrip())
        elif result.status == "timeout":
            sys.exit(f"\n[已停止] {result.error or '步骤超时'}")
        else:
            sys.exit(f"\n[已停止] {result.error or '执行失败'}")
    except pyautogui.FailSafeException:
        sys.exit("\n[紧急停止] 检测到鼠标在屏幕左上角,已中止。")
    except KeyboardInterrupt:
        sys.exit("\n[已中止]")
    except MacroError as e:
        sys.exit(f"\n[已停止] {e}")
    except ComputerConnectionError as e:
        sys.exit(f"\n[无法连接桌面] {e}")
    except Exception as e:  # noqa: BLE001 - CLI boundary
        sys.exit(f"\n[已停止] {type(e).__name__}: {e}")
    finally:
        if computer is not None:
            try:
                computer.disconnect()
            except Exception:  # noqa: BLE001 - never mask the real error
                pass


if __name__ == "__main__":
    main()
