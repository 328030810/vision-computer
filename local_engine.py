#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
local_engine.py —— 本地"看到什么就做什么"的规则引擎(与具体模型无关,不依赖 anthropic)

rule_runner.py(命令行)和 computer_tools.py(通用 agent 工具 / MCP / HTTP)共用这里的代码:
    - scale_input / scale_region:分辨率不同时换算坐标
    - Rule:一条规则(画面里出现 image → 执行 actions)
    - build_rules:把规则文件/规则 JSON 变成 Rule 列表
    - run_rule_loop:盯屏循环。遇到"不认识的画面"时,要么回调 on_unknown(命令行叫 Claude),
      要么直接返回 status="unknown_screen",把现场交还给调用它的 agent。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import vision_match as vm
from computer_core import Executor, Screen


def describe(name: str, inp: dict) -> str:
    s = f"{name} {json.dumps(inp, ensure_ascii=False)}" if inp else name
    return s if len(s) <= 110 else s[:107] + "..."


def scale_input(inp: dict, rec: list | None, now: tuple[int, int]) -> dict:
    """录制时的截图坐标 → 当前截图坐标(分辨率不同时按比例换算)。"""
    out = dict(inp)
    if not rec or tuple(rec) == tuple(now):
        return out
    sx, sy = now[0] / rec[0], now[1] / rec[1]
    for k in ("coordinate", "start_coordinate"):
        if out.get(k):
            out[k] = [out[k][0] * sx, out[k][1] * sy]
    if out.get("region"):
        r = out["region"]
        out["region"] = [r[0] * sx, r[1] * sy, r[2] * sx, r[3] * sy]
    return out


class RuleError(Exception):
    pass


def scale_region(region, rec, now):
    if not region:
        return None
    if not rec:
        return list(region)
    sx, sy = now[0] / rec[0], now[1] / rec[1]
    return [region[0] * sx, region[1] * sy, region[2] * sx, region[3] * sy]


class Rule:
    """一条规则:画面里出现 image → 执行 actions。"""

    def __init__(self, d: dict, base: Path, rec, idx: int, is_stop: bool = False):
        if not d.get("image"):
            raise RuleError(f"第 {idx} 条规则缺少 image 字段")
        self.name = d.get("name") or (f"规则{idx}" if not is_stop else "stop_when")
        try:
            self.tpl, self.tpl_rec = vm.load_template(Path(base) / d["image"], rec)
        except vm.MatchError as e:
            raise RuleError(f"规则「{self.name}」:{e}") from e
        self.image = d["image"]
        self.threshold = float(d.get("threshold", 0.85))
        self.region = d.get("region")
        self.actions = d.get("actions", [])
        self.cooldown = float(d.get("cooldown", 1.0))  # 同一条规则两次触发之间至少隔多少秒,防止重复连点
        self.max_times = int(d.get("max_times", 0))  # 最多触发几次,0 表示不限
        self.after = float(d.get("after", 0.3))  # 执行完动作后等一会儿再继续盯屏
        self.times = 0
        self.last = 0.0
        if not is_stop:
            if not self.actions:
                raise RuleError(f"规则「{self.name}」没有 actions")
            for a in self.actions:
                if a.get("name") not in Executor.NAMES or a.get("name") in ("screenshot", "zoom", "cursor_position"):
                    raise RuleError(f"规则「{self.name}」里有不支持的动作: {a.get('name')!r}")

    def match(self, img, now, rec):
        tr = self.tpl_rec or rec
        sx, sy = (now[0] / tr[0], now[1] / tr[1]) if tr else (1.0, 1.0)
        score, cx, cy, _, _ = vm.match_template(img, self.tpl, (sx, sy), scale_region(self.region, rec, now))
        return score, cx, cy, sx, sy


def build_rules(data: dict, base: Path):
    """data 是规则 JSON(rules / stop_when / idle / screen)。返回 (rules, stop, idle, rec)。"""
    rec = data.get("screen")
    raw = data.get("rules") or []
    rules = [Rule(d, base, rec, i + 1) for i, d in enumerate(raw)]
    stop = Rule(data["stop_when"], base, rec, 0, is_stop=True) if data.get("stop_when") else None
    # idle:"正常等待"时屏幕上一定有的标志。认得它就不算"不认识的画面",避免正常等待时白叫人帮忙
    idle = [Rule({"name": f"待机画面{i + 1}", **d}, base, rec, 0, is_stop=True)
            for i, d in enumerate(data.get("idle", []))]
    return rules, stop, idle, rec


def fire(rule: Rule, cx, cy, sx, sy, rec, now, ex: Executor, dry: bool, log=print) -> None:
    for a in rule.actions:
        name = a["name"]
        inp = scale_input(a.get("input", {}), rec, now)
        if a.get("at") == "match":  # 点击"匹配到的位置"而不是固定坐标
            dx, dy = a.get("offset", [0, 0])
            inp["coordinate"] = [cx + dx * sx, cy + dy * sy]
        log(f"       → {describe(name, inp)}")
        if not dry:
            ex.run(name, inp)
        time.sleep(float(a.get("after", 0.05)))
    time.sleep(rule.after if not dry else 0)


def run_rule_loop(rules, stop, idle, rec, screen: Screen, ex: Executor, *, poll: float = 0.1,
                  timeout: float = 600.0, max_actions: int = 10000, unknown_after: float | None = None,
                  on_unknown=None, dry: bool = False, log=print, should_stop=None) -> dict:
    """盯屏循环。返回 dict:status / fired / elapsed / cycles / slowest / counts。

    status:
        "stopped"        看到了 stop_when 的画面(正常完成)
        "timeout"        时间到
        "max_actions"    触发次数到上限
        "unknown_screen" 连续 unknown_after 秒既没规则命中、也认不出待机画面,而且没给 on_unknown(交还给调用者处理)
        "assist_limit"   on_unknown 返回 False(例如叫人帮忙的次数用完了)
        "cancelled"      should_stop() 返回 True
    unknown_after=None 表示不做"不认识的画面"检测。on_unknown(n) 返回 True 表示已处理、继续盯屏。
    """
    t0 = time.time()
    last_hit = t0
    fired = cycles = unknowns = 0
    slowest = 0.0
    status = "timeout"
    while True:
        now_t = time.time()
        if should_stop and should_stop():
            status = "cancelled"
            break
        if now_t - t0 > timeout:
            status = "timeout"
            break
        cycle_start = time.time()
        img = screen.grab_resized()
        now = (img.width, img.height)
        cycles += 1

        if stop:
            s, *_ = stop.match(img, now, rec)
            if s >= stop.threshold:
                log(f"\n[完成] 看到了结束画面(相似度 {s:.2f})。共触发 {fired} 次规则,用时 {now_t - t0:.1f} 秒。")
                status = "stopped"
                break

        hit = None
        for r in rules:
            if (r.max_times and r.times >= r.max_times) or now_t - r.last < r.cooldown:
                continue
            s, cx, cy, sx, sy = r.match(img, now, rec)
            if s >= r.threshold:
                hit = (r, s, cx, cy, sx, sy)
                break
        slowest = max(slowest, time.time() - cycle_start)

        if hit:
            r, s, cx, cy, sx, sy = hit
            log(f"  [{now_t - t0:6.1f}s] 命中「{r.name}」 相似度 {s:.2f} @({cx:.0f},{cy:.0f})")
            fire(r, cx, cy, sx, sy, rec, now, ex, dry, log)
            r.times += 1
            r.last = time.time()
            fired += 1
            last_hit = time.time()
            if fired >= max_actions:
                status = "max_actions"
                break
            continue

        if unknown_after is not None:
            for r in idle:  # 认得"正常等待的画面"也算画面已识别
                s, *_ = r.match(img, now, rec)
                if s >= r.threshold:
                    last_hit = time.time()
                    break
            if now_t - last_hit >= unknown_after:
                if on_unknown is None:
                    status = "unknown_screen"
                    break
                unknowns += 1
                if not on_unknown(unknowns):
                    status = "assist_limit"
                    break
                last_hit = time.time()
                continue

        time.sleep(poll)
    return {
        "status": status, "fired": fired, "elapsed": round(time.time() - t0, 2), "cycles": cycles,
        "slowest_ms": round(slowest * 1000), "unknowns": unknowns,
        "counts": {r.name: r.times for r in rules},
    }
