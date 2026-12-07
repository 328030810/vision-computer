#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vision_match.py —— 本地图像匹配(兼容层 + CLI)

匹配算法已迁移到 ``locator/image_locator.py`` 并适配为 LocatorInterface。
本文件保留原模块的全部公共函数与 ``pick`` / ``find`` 命令行,现有代码
(``macro_runner.py``、``local_engine.py``、``rule_runner.py``)无需修改。

新代码请用:
    from vision_computer.locator import ImageLocator
    locator = ImageLocator("templates")
    result = locator.locate(screenshot, "ok_button")   # LocateResult(found, bbox, confidence, ...)

后端:优先 OpenCV(opencv-python,快);没有就退回纯 numpy;两个都没有会提示安装。
可用环境变量 VISION_MATCH_BACKEND=numpy 强制使用 numpy。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# All matching primitives now live in locator.image_locator.
from vision_computer.locator.image_locator import (  # noqa: F401
    Image,
    MatchError,
    _scores_cv2,
    _scores_numpy,
    backend_name,
    cv2,
    load_template,
    match_template,
    np,
    parse_screen_info,
    wait_for_image,
)


# ----------------------------------------------------------------------------
# CLI: pick (capture a template) / find (probe matching, tune threshold)
# ----------------------------------------------------------------------------

def _countdown(msg: str, n: int) -> None:
    for i in range(n, 0, -1):
        print(f"  {msg}  {i} 秒...", end="\r", flush=True)
        time.sleep(1)
    print(" " * 70, end="\r")


def cmd_pick(args) -> None:
    import pyautogui  # noqa: F401  (legacy import kept for side effects/parity)
    from computer_core import Screen

    screen = Screen(max_edge=args.max_edge)
    screen.capture()
    print("截取模板:要框住屏幕上的一个按钮/图标/文字。")
    print("  第 1 步:把鼠标放在目标的【左上角】,不要动。")
    _countdown("记录左上角", args.wait)
    p1 = screen.cursor_in_shot_space()
    print(f"  左上角 = {p1}")
    print("  第 2 步:把鼠标放在目标的【右下角】,不要动。")
    _countdown("记录右下角", args.wait)
    p2 = screen.cursor_in_shot_space()
    print(f"  右下角 = {p2}")
    img = screen.grab_resized()
    x0, x1 = sorted((p1[0], p2[0]))
    y0, y1 = sorted((p1[1], p2[1]))
    if x1 - x0 < 8 or y1 - y0 < 8:
        sys.exit("框选区域太小(至少 8x8 像素),请重试。")
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("screen", f"{img.width}x{img.height}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.crop((x0, y0, x1, y1)).save(out, pnginfo=info)
    print(f"已保存模板 {out}  大小 {x1 - x0}x{y1 - y0}  (录制时屏幕 {img.width}x{img.height})")
    print(f"检验一下:python vision_match.py find {out}")


def cmd_find(args) -> None:
    from computer_core import Screen

    tpl, rec = load_template(Path(args.template))
    screen = Screen(max_edge=args.max_edge)
    screen.capture()
    now = (screen.geo[4], screen.geo[5])
    scale = (now[0] / rec[0], now[1] / rec[1]) if rec else (1.0, 1.0)
    region = None
    if args.region:
        sx, sy = scale
        region = [args.region[0] * sx, args.region[1] * sy, args.region[2] * sx, args.region[3] * sy]
    print(f"后端: {backend_name()}   模板 {tpl.width}x{tpl.height}   当前截图 {now[0]}x{now[1]}"
          f"   缩放 {scale[0]:.2f}x{scale[1]:.2f}")
    _countdown("开始匹配", args.countdown)
    end = time.time() + max(args.watch, 0)
    while True:
        t0 = time.time()
        img = screen.grab_resized()
        score, cx, cy, _, _ = match_template(img, tpl, scale, region)
        verdict = "命中" if score >= args.threshold else "未命中"
        print(f"  相似度 {score:6.3f}  位置 ({cx:.0f},{cy:.0f})  {verdict}(阈值 {args.threshold})"
              f"  用时 {(time.time() - t0) * 1000:.0f}ms")
        if time.time() >= end:
            break
        time.sleep(0.3)
    print("提示:阈值太低会误触发,太高会漏掉。通常 0.85~0.95;界面有渐变/动画时适当调低。")


def main() -> None:
    ap = argparse.ArgumentParser(description="本地图像匹配工具")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pick", help="用鼠标框选屏幕上的一块区域,保存为模板图")
    p.add_argument("out", help="模板保存路径,如 demo/ok.png")
    p.add_argument("--wait", type=int, default=4, help="每个角落的倒计时秒数(默认 4)")
    p.add_argument("--max-edge", type=int, default=1280)
    p.set_defaults(fn=cmd_pick)
    f = sub.add_parser("find", help="在当前屏幕里找模板,打印相似度和位置")
    f.add_argument("template")
    f.add_argument("--threshold", type=float, default=0.85)
    f.add_argument("--region", type=float, nargs=4, metavar=("X0", "Y0", "X1", "Y1"), help="只在这块区域找(模板录制时的截图坐标)")
    f.add_argument("--watch", type=float, default=0, help="持续监视多少秒,实时打印相似度(默认只测一次)")
    f.add_argument("--countdown", type=int, default=3)
    f.add_argument("--max-edge", type=int, default=1280)
    f.set_defaults(fn=cmd_find)
    args = ap.parse_args()
    try:
        args.fn(args)
    except MatchError as e:
        sys.exit(f"[错误] {e}")
    except KeyboardInterrupt:
        sys.exit("\n[已中止]")


__all__ = [
    "MatchError", "backend_name", "match_template", "parse_screen_info", "load_template",
    "wait_for_image", "cmd_pick", "cmd_find", "main", "_scores_cv2", "_scores_numpy",
    "Image", "np", "cv2",
]


if __name__ == "__main__":
    main()
