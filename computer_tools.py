#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
computer_tools.py —— 给任意 agent / 任意模型用的"纯视觉电脑控制"工具集

只做一件事:把"看屏幕 + 点/打/滚/拖"和"本地快速盯屏"做成一组**与模型无关**的工具:
    - 每个工具都有名字、说明、JSON Schema 参数(平铺、简单,弱一点的模型也不容易填错)
    - 结果统一成 ToolResult(文字 + 图片),可转成 MCP / OpenAI / Gemini / Anthropic 的格式
    - 内置安全阀:只读模式、工具白名单、限速、输入长度上限、紧急停止(鼠标甩到左上角)、审计日志

本文件不联网、不依赖任何模型 SDK。MCP / HTTP 服务在 computer_server.py 里。

坐标:默认是"最近一张截图里的像素坐标"(原点在左上角)。coord_mode="norm1000" 时改用 0~1000 的归一化坐标
(Gemini 等模型习惯这种),与屏幕分辨率、截图缩放都无关。
"""
from __future__ import annotations

import atexit
import copy
import importlib
import json
import locale
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from vision_computer.computer.window import WindowError, WindowManager, get_backend
from vision_computer.core.errors import LocatorError, ToolError
from vision_computer.core.models import Screenshot, ToolResult, ToolSpec
from local_engine import RuleError, Rule, run_rule_loop
from vision_computer.runtime import register_builtin_adapters
from vision_computer.runtime.computer_registry import computer_registry
from vision_computer.runtime.locator_registry import locator_registry

# Phase 1 composition: register the built-in Computer/Locator backends lazily.
# The tool layer then selects them through the registries instead of importing
# computer_core/vision_match/computer_windows directly.
register_builtin_adapters()
_FAILSAFE_EXCEPTION = computer_registry.failsafe_exception()


def __getattr__(name):
    """Lazy compatibility aliases for names that used to be module imports.

    Internal code uses the registries; these aliases exist only so external
    scripts that did ``computer_tools.Screen`` / ``computer_tools.vm`` keep
    working without re-introducing eager direct imports.
    """
    if name in ("Screen", "Executor"):
        return getattr(importlib.import_module("computer_core"), name)
    if name == "pyautogui":
        return importlib.import_module("vision_computer.computer.desktop").pyautogui
    if name == "vm":
        return importlib.import_module("vision_match")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
# 窗口跟踪:这些工具不需要先确认目标窗口 / 这些工具用的是上一张截图里的坐标,窗口若被改了大小必须重新截图
NO_TRACK = {"list_windows", "focus_window", "screenshot", "wait", "list_templates", "cursor_position", "run_command"}
STRICT_COORD = {"click", "drag", "move", "path", "scroll", "zoom", "save_template"}
CLICK_NAMES = {"click": "left_click", "double_click": "double_click", "triple_click": "triple_click",
               "right_click": "right_click", "middle_click": "middle_click"}
# Tools that change screen state: after they succeed, VC asks the Rust engine
# for a NEW frame captured after the action and attaches it to the existing
# tool result (same tool names/schemas - the Agent interface is unchanged).
POST_ACTION_TOOLS = frozenset({
    "click", "drag", "scroll", "type_text", "press_key",
    "click_image", "click_text", "focus_window", "run_rules", "run_command",
})

# run_command: per-stream character cap so one command cannot flood the model context.
RUN_COMMAND_OUTPUT_LIMIT = 8000

# PowerShell writes its own output with [Console]::OutputEncoding when stdout is
# redirected; without this the default OEM code page turns non-ASCII into "?".
PS_UTF8_PRELUDE = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "


def _shell_argv(command: str, platform_name: str | None = None) -> list[str]:
    """Build the platform shell command line used by ``run_command``.

    Windows prefers PowerShell 7 (``pwsh``) and falls back to Windows
    PowerShell 5.1 (``powershell``); macOS/Linux use ``/bin/bash -lc``;
    Android uses ``sh -c``.  stdin is closed by the caller, so every shell runs
    non-interactively.
    """
    plat = (platform_name or sys.platform).lower()
    if plat.startswith("win"):
        exe = shutil.which("pwsh") or shutil.which("powershell")
        if exe is None:
            raise ToolError("No PowerShell shell found (pwsh or powershell).")
        return [exe, "-NoProfile", "-NonInteractive", "-Command", PS_UTF8_PRELUDE + command]
    if plat.startswith("android"):
        return ["sh", "-c", command]
    return ["/bin/bash", "-lc", command]


def _decode_output(data: bytes) -> str:
    """Decode captured output as UTF-8, falling back to the host ANSI code page."""
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), errors="replace")


# ----------------------------------------------------------------------------
# 结果模型已迁移到 core.models / core.errors。
# ToolResult / ToolSpec / ToolError 在原位置重新导出,旧导入路径保持不变。
# ----------------------------------------------------------------------------


# ----------------------------------------------------------------------------
# 参数校验(够用的 JSON Schema 子集:type / enum / minimum / maximum / items / required / default)
# ----------------------------------------------------------------------------

def _type_ok(v, t: str) -> bool:
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "integer":
        return (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v.is_integer())
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "array":
        return isinstance(v, list)
    if t == "object":
        return isinstance(v, dict)
    return True


def validate(schema: dict, value, path: str = "arguments"):
    """校验并补默认值,返回规整后的值;不合格抛 ToolError(信息写给模型看,让它能改)。"""
    t = schema.get("type")
    if t and not _type_ok(value, t):
        raise ToolError(f"{path} 应该是 {t},收到 {type(value).__name__}: {json.dumps(value, ensure_ascii=False)[:60]}")
    if t == "integer":
        value = int(value)
    if "enum" in schema and value not in schema["enum"]:
        raise ToolError(f"{path} 只能是 {schema['enum']} 之一,收到 {value!r}")
    if t in ("number", "integer"):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolError(f"{path} 不能小于 {schema['minimum']}(收到 {value})")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolError(f"{path} 不能大于 {schema['maximum']}(收到 {value})")
    if t == "string" and "maxLength" in schema and len(value) > schema["maxLength"]:
        raise ToolError(f"{path} 太长(最多 {schema['maxLength']} 个字符,收到 {len(value)})")
    if t == "array":
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ToolError(f"{path} 至少要有 {schema['minItems']} 项")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ToolError(f"{path} 最多 {schema['maxItems']} 项")
        if "items" in schema:
            value = [validate(schema["items"], v, f"{path}[{i}]") for i, v in enumerate(value)]
    if t == "object":
        props = schema.get("properties")
        if props is not None:
            extra = [k for k in value if k not in props]
            if extra and schema.get("additionalProperties", True) is False:
                raise ToolError(f"{path} 里有不认识的字段 {extra};可用字段: {list(props)}")
            out = dict(value)
            for k in schema.get("required", []):
                if k not in value or value[k] is None:
                    raise ToolError(f"{path} 缺少必填字段 {k!r}")
            for k, sub in props.items():
                if k in value and value[k] is not None:
                    out[k] = validate(sub, value[k], f"{path}.{k}" if path != "arguments" else k)
                elif "default" in sub:
                    out[k] = sub["default"]
                else:
                    out.pop(k, None)
            value = out
    return value


# ----------------------------------------------------------------------------
# 模板 = 本次运行的临时数据
# ----------------------------------------------------------------------------

def _new_session_template_dir() -> Path:
    """Create the directory that holds templates saved during this VC run."""
    return Path(tempfile.mkdtemp(prefix="vc_templates_"))


def _discard_session_template_dir(path: Path) -> None:
    """Best-effort removal of a session directory. Never raises."""
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:  # noqa: BLE001 - interpreter teardown is best effort
        pass


# ----------------------------------------------------------------------------
# 工具集
# ----------------------------------------------------------------------------

class ComputerTools:
    def __init__(self, screen=None, *, coord_mode: str = "pixel", template_dir: str | Path | None = None,
                 max_edge: int = 1280, read_only: bool = False, allowed: set[str] | None = None,
                 delay: float = 0.4, dry_run: bool = False, max_actions_per_min: int = 300,
                 audit=None, log_text: bool = False, window_manager="auto", lock_window: str | None = None,
                 locator=None):
        if coord_mode not in ("pixel", "norm1000"):
            raise ValueError("coord_mode 只能是 pixel 或 norm1000")
        self.coord_mode = coord_mode
        # Default backends come from the registries; a caller-supplied screen
        # (used by tests/embedding) still gets the legacy executor semantics.
        self._computer = None
        if screen is None:
            self._computer = computer_registry.create("auto", max_edge=max_edge, delay=delay, dry_run=dry_run)
            self.screen = self._computer.screen
            self.ex = self._computer.executor
            self.ex_fast = self._computer.create_executor(delay=0.0, dry_run=dry_run)  # 规则引擎用:动作要快
        else:
            self.screen = screen
            self.ex = computer_registry.create_executor(self.screen, delay=delay, dry_run=dry_run)
            self.ex_fast = computer_registry.create_executor(self.screen, delay=0.0, dry_run=dry_run)
        self.ex_fast.move_duration, self.ex_fast.drag_duration, self.ex_fast.type_interval = 0.05, 0.15, 0.0
        # Templates are session-only.  Without an explicit directory each
        # instance gets a fresh temp dir owned by this object; close() (also
        # registered with atexit) deletes it when VC exits.  An explicitly
        # supplied template_dir is never deleted by us.
        self._lock = threading.RLock()
        self._closed = False
        self._session_template_dir = _new_session_template_dir() if template_dir is None else None
        self.template_dir = self._session_template_dir or Path(template_dir)
        if self._session_template_dir is not None:
            atexit.register(self.close)
        # Locators are independent from Computers: template matching is just the
        # default registered implementation.
        self.locator = locator if locator is not None else locator_registry.create(
            "auto", template_dir=self.template_dir)
        # OCR is an independent locator backend; click_text uses it directly so
        # the recognition result never has to travel back to the agent.
        self.ocr_locator = locator_registry.create("ocr")
        self.read_only = read_only
        self.allowed = set(allowed) if allowed else None
        self.max_actions_per_min = max_actions_per_min
        self.audit = audit
        self.log_text = log_text
        self.halted = False  # 触发过紧急停止(鼠标在左上角)后,拒绝一切动作,直到 resume()
        self._cancel = threading.Event()
        self._recent: deque = deque()
        self._seen = None  # 最近一次 screenshot 工具给模型看的那一帧(save_template 从这里裁)
        # ---- 窗口功能(只看/只操作某个软件的窗口)----
        self.window_unavailable_reason: str | None = None
        if window_manager == "auto":
            backend, why = get_backend()
            window_manager = WindowManager(backend) if backend else None
            self.window_unavailable_reason = why
        self.wm: WindowManager | None = window_manager
        self.lock_window = lock_window
        if lock_window and self.wm is None:
            raise ValueError(f"--window 需要窗口功能,但当前系统不可用: {self.window_unavailable_reason or '已禁用'}")
        self._target: dict | None = None  # 当前被选中的窗口 {"id","title"}。选中后,截图/坐标都以这个窗口为准
        computer_registry.configure_input(failsafe=True, pause=0.0)
        self._specs = self._build_specs()
        unknown = (self.allowed or set()) - {s.name for s in self._specs}
        if unknown:
            raise ValueError(f"--tools 里有不存在的工具: {sorted(unknown)}")

    # ---- 对外 ----
    def close(self) -> None:
        """Delete this run's template directory. Idempotent and never raises.

        Only a directory created by this instance (the default session dir)
        is removed; an explicitly supplied ``template_dir`` is left alone.
        Also called from ``atexit`` so a normal process exit cleans up.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            session_dir, self._session_template_dir = self._session_template_dir, None
            if session_dir is not None:
                try:
                    atexit.unregister(self.close)
                except Exception:  # noqa: BLE001 - teardown is best effort
                    pass
        if session_dir is not None:
            _discard_session_template_dir(session_dir)

    def specs(self) -> list[ToolSpec]:
        """当前可用的工具(受只读模式/白名单限制),顺序固定。"""
        out = []
        for s in self._specs:
            if self.allowed is not None and s.name not in self.allowed:
                continue
            if self.read_only and not s.read_only:
                continue
            out.append(s)
        return out

    def resume(self) -> None:
        """清除紧急停止状态。只给人用(命令行/HTTP 管理接口),不作为工具暴露给模型。"""
        self.halted = False

    def cancel(self) -> None:
        """打断正在跑的长任务(run_rules / wait_for_image)。"""
        self._cancel.set()

    def call(self, name: str, arguments: dict | None = None) -> ToolResult:
        """执行一个工具。永远不抛异常:出错时返回 is_error=True 的 ToolResult。调用是串行的。"""
        spec = next((s for s in self.specs() if s.name == name), None)
        if spec is None:
            return ToolResult(f"未知工具或当前被禁用: {name!r}。可用工具: {[s.name for s in self.specs()]}", is_error=True)
        t0 = time.time()
        with self._lock:
            self._cancel.clear()
            try:
                args = validate(spec.parameters, {} if arguments is None else arguments)
                if not spec.read_only:
                    self._guard()
                if name not in NO_TRACK:
                    self._track(strict=name in STRICT_COORD)
                res = getattr(self, f"t_{name}")(**args)
                if (name in POST_ACTION_TOOLS and not res.is_error
                        and not getattr(self.ex, "dry_run", False)):
                    self._attach_post_action_frame(name, res)
            except WindowError as e:
                res = ToolResult(f"窗口错误: {e}", is_error=True)
            except ToolError as e:
                res = ToolResult(str(e), is_error=True)
            except _FAILSAFE_EXCEPTION:
                self.halted = True
                res = ToolResult("紧急停止:鼠标在屏幕左上角(用户触发)。所有动作已中止;请告诉用户,等用户确认后再继续。", is_error=True)
            except (LocatorError, ValueError, KeyError, RuleError, OSError) as e:
                res = ToolResult(f"{type(e).__name__}: {e}", is_error=True)
            except Exception as e:  # noqa: BLE001  不让一个异常带崩整个服务
                res = ToolResult(f"内部错误 {type(e).__name__}: {e}", is_error=True)
        if self.audit:
            shown = dict(arguments or {})
            if not self.log_text and "text" in shown:
                shown["text"] = f"<{len(str(shown['text']))} chars>"
            try:
                self.audit({"ts": round(t0, 3), "tool": name, "args": shown, "ok": not res.is_error,
                            "ms": round((time.time() - t0) * 1000), "result": res.text[:200]})
            except Exception:  # noqa: BLE001
                pass
        return res

    # ---- 安全阀 ----
    def _guard(self) -> None:
        if self.halted:
            raise ToolError("已处于紧急停止状态(用户把鼠标甩到过屏幕左上角)。不要继续操作,请先告诉用户并等待确认。")
        now = time.time()
        while self._recent and now - self._recent[0] > 60:
            self._recent.popleft()
        if len(self._recent) >= self.max_actions_per_min:
            raise ToolError(f"操作太频繁(每分钟最多 {self.max_actions_per_min} 次动作),请放慢,或用 run_rules 让本地程序处理重复动作。")
        self._recent.append(now)

    # ---- 窗口 ----
    def _need_wm(self) -> WindowManager:
        if self.wm is None:
            raise ToolError(f"这台机器上窗口功能不可用: {self.window_unavailable_reason or '已禁用'}")
        return self.wm

    def _select_window(self, query: str, focus: bool = True) -> dict:
        """选中一个窗口:(可选)切到前台,把截图范围收缩到它。"""
        wm = self._need_wm()
        w = wm.find(query)
        if focus and not self.read_only:
            w = wm.bring_to_front(w)
        elif w.minimized:
            raise ToolError(f"窗口 {w.title!r} 已最小化;只读模式下不能把它还原。")
        try:
            self.screen.set_region(w.rect())
        except ValueError as e:
            raise ToolError(f"窗口 {w.title!r}: {e}") from None
        self._target = {"id": w.id, "title": w.title}
        self._seen = None  # 旧截图的坐标系作废
        return self._target

    def _clear_window(self) -> None:
        self.screen.clear_region()
        self._target = None
        self._seen = None

    def _track(self, strict: bool) -> None:
        """动作之前确认目标窗口:还在、在前台(否则切回去)、位置若变了就跟着变;大小变了要求重新截图。"""
        if self.lock_window and self._target is None:
            self._select_window(self.lock_window, focus=True)
            return
        if self._target is None:
            return
        wm = self._need_wm()
        title = self._target["title"]
        w = wm.b.get(self._target["id"])
        if w is None:
            if self.lock_window:
                self._target = None
            else:
                self._clear_window()
            raise ToolError(f"之前选中的窗口 {title!r} 已经关闭或不存在。"
                            + ("请重新 screenshot。" if self.lock_window else
                               "请重新 list_windows,再用 screenshot 选窗口,或用 screenshot(window='screen') 回到整个屏幕。"))
        if (w.minimized or not w.foreground) and not self.read_only:
            w = wm.bring_to_front(w)
        old = self.screen.region
        try:
            new = self.screen.clip(w.rect())
        except ValueError as e:
            raise ToolError(f"窗口 {w.title!r}: {e}") from None
        if old is None or new == old:
            return
        same_size = (new[2] - new[0], new[3] - new[1]) == (old[2] - old[0], old[3] - old[1])
        try:
            self.screen.set_region(new)  # 位置变了:跟着走(窗口内的相对坐标仍然有效)
        except ValueError as e:
            raise ToolError(f"窗口 {w.title!r}: {e}") from None
        if not same_size and strict:
            self._seen = None
            raise ToolError(f"窗口 {w.title!r} 的大小在你上次截图之后变了。请先重新 screenshot,再用新截图里的坐标。")

    # ---- 坐标 ----
    def _frame_size(self) -> tuple[int, int]:
        if self.screen.geo is None:
            self.screen.grab_resized()
        return self.screen.geo[4], self.screen.geo[5]

    def _px(self, x: float, y: float) -> list[float]:
        """模型给的坐标 → 截图像素坐标。"""
        if self.coord_mode == "norm1000":
            if not (0 <= x <= 1000 and 0 <= y <= 1000):
                raise ToolError(f"坐标 ({x:g}, {y:g}) 超出 0~1000 范围")
            w, h = self._frame_size()
            return [x * w / 1000.0, y * h / 1000.0]
        return [float(x), float(y)]

    def _out(self, x: float, y: float) -> list[float]:
        """截图像素坐标 → 模型用的坐标(用于返回)。"""
        if self.coord_mode == "norm1000":
            w, h = self._frame_size()
            return [round(x * 1000.0 / w, 1), round(y * 1000.0 / h, 1)]
        return [round(x), round(y)]

    def _region_px(self, a: dict, keys=("x0", "y0", "x1", "y1")):
        if not all(k in a and a[k] is not None for k in keys):
            return None
        p0 = self._px(a[keys[0]], a[keys[1]])
        p1 = self._px(a[keys[2]], a[keys[3]])
        return [min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])]

    # ---- 模板 ----
    def _tpath(self, name: str) -> Path:
        if not NAME_RE.match(name or ""):
            raise ToolError("模板名只能用字母、数字、下划线和短横线(最长 64 个字符)")
        return self.template_dir / f"{name}.png"

    def _load_tpl(self, name: str):
        p = self._tpath(name)
        if not p.exists():
            have = sorted(f.stem for f in self.template_dir.glob("*.png")) if self.template_dir.exists() else []
            raise ToolError(f"没有叫 {name!r} 的模板。现有模板: {have or '(无)'}。先用 screenshot 看屏幕,再 save_template 截一个。")
        return self.locator.load_template(p)

    def _scale_for(self, tpl_rec):
        w, h = self._frame_size()
        return (w / tpl_rec[0], h / tpl_rec[1]) if tpl_rec else (1.0, 1.0)

    def _capture_frame(self) -> Screenshot:
        """Capture a frame through the legacy Screen and wrap it with a version."""
        img = self.screen.grab_resized()
        return Screenshot(image=img, width=img.width, height=img.height,
                          version=getattr(self.screen, "version", 0),
                          coordinate_space="screenshot_pixel", device_id=None)

    # ---- 动作辅助 ----
    def _act(self, name: str, inp: dict, ex=None):
        (ex or self.ex).run(name, inp)

    def _shot_result(self, text: str, img=None) -> ToolResult:
        img = img if img is not None else self.screen.capture_image()
        b64, mime = self.screen.encode_b64(img)
        return ToolResult(text, [(b64, mime)])

    def _attach_post_action_frame(self, name: str, res: ToolResult) -> None:
        """Attach the Rust post-action frame to an action tool result.

        VC executes the action first (unchanged PyAutoGUI executor), then asks
        the Rust screenshot component for a frame captured *after* the action
        completion barrier (``notify_action_completed`` -> ``wait_action_frame``
        with a unique ``action_id``).  The verified frame is adopted as the new
        coordinate basis and returned in the same ``ToolResult`` format the
        Agent already receives - no new tool, no new protocol.

        A screenshot failure never turns a successful action into a fake
        success: the result keeps the action outcome and gains an explicit
        ``Post-action screenshot unavailable: ...`` note.
        """
        if not sys.platform.startswith("win"):
            return
        if getattr(self, "_computer", None) is None:
            return  # a caller-supplied screen is not backed by the Rust engine
        screen = getattr(self, "screen", None)
        adopt = getattr(screen, "adopt_captured_image", None)
        if adopt is None:
            return
        if name == "run_rules" and res.images:
            return  # run_rules already returned the screen it stopped on

        try:
            from vision_computer.computer.vc_screenshot_capture import get_backend

            result = get_backend().capture_after_action()
        except Exception as exc:  # noqa: BLE001 - reported, never fabricated
            note = (
                f"\nPost-action screenshot unavailable: {type(exc).__name__}: {exc}. "
                "The action itself completed; take a fresh screenshot before "
                "relying on the screen.")
            res.text = (res.text + note) if res.text else note.lstrip("\n")
            data = res.data if isinstance(res.data, dict) else {}
            data["screenshot_error"] = f"{type(exc).__name__}: {exc}"
            res.data = data
            return

        try:
            img = adopt(result.image)
            b64, mime = screen.encode_b64(img)
        except Exception as exc:  # noqa: BLE001 - decoding/encoding is local
            note = (
                f"\nPost-action screenshot could not be decoded: "
                f"{type(exc).__name__}: {exc}. The action itself completed.")
            res.text = (res.text + note) if res.text else note.lstrip("\n")
            data = res.data if isinstance(res.data, dict) else {}
            data["screenshot_error"] = f"{type(exc).__name__}: {exc}"
            res.data = data
            return

        res.images.append((b64, mime))
        self._seen = img  # save_template may refer to this post-action image
        info = result.correlation()
        info["tool"] = name  # the VC/Agent action this frame follows
        info["size"] = [int(img.width), int(img.height)]
        info["screenshot_version"] = int(getattr(screen, "version", 0))
        res.text = ((res.text + "\n") if res.text else "") + (
            f"Post-action screenshot attached ({img.width}x{img.height}px, "
            f"action_id={result.action_id}, frame_id={result.frame_id}, "
            "captured after the action). Use its coordinates for the next action.")
        data = res.data if isinstance(res.data, dict) else {}
        data["screenshot"] = info
        res.data = data

    # ------------------------------------------------------------------------
    # 工具定义
    # ------------------------------------------------------------------------
    def _coord_desc(self) -> str:
        if self.coord_mode == "norm1000":
            return "Coordinates are normalized to 0-1000 on both axes (x: left to right, y: top to bottom), relative to the latest screenshot."
        return "Coordinates are pixels in the most recent screenshot (origin top-left, x to the right, y down)."

    def _build_specs(self) -> list[ToolSpec]:
        cd = self._coord_desc()
        hi = 1000 if self.coord_mode == "norm1000" else None

        def num(desc, **kw):
            d = {"type": "number", "description": desc, "minimum": 0}
            if hi:
                d["maximum"] = hi
            d.update(kw)
            return d

        X, Y = "Horizontal position.", "Vertical position."
        hold = {"type": "string", "description": "Optional modifier key(s) to hold during the action, e.g. 'shift' or 'ctrl+shift'."}
        S = lambda name, desc, props=None, req=None, ro=False: ToolSpec(  # noqa: E731
            name, desc, {"type": "object", "properties": props or {}, "required": req or [], "additionalProperties": False}, ro)
        tmpl = {"type": "string", "description": "Template name (letters, digits, _ and - only), created earlier with save_template."}
        thr = {"type": "number", "description": "Match similarity threshold between 0 and 1. Higher = stricter.", "minimum": 0.3, "maximum": 1, "default": 0.85}
        win_specs: list[ToolSpec] = []
        if self.wm is not None and not self.lock_window:
            win_specs = [
                S("list_windows", "List the open application windows (title, app, size, which one is active). Use it to find the title to pass to screenshot(window=...) or focus_window.", ro=True),
                S("focus_window", "Bring a window to the front and give it keyboard focus, without changing what screenshots show. If you previously selected a window with "
                  "screenshot(window=...), later actions bring that window back to the front automatically.",
                  {"window": {"type": "string", "description": "Title (or part of it), app name or id of the window."}}, ["window"]),
            ]
        shot_props, shot_extra = {}, " Captures the whole primary display."
        if self.wm is not None and not self.lock_window:
            shot_props = {"window": {"type": "string", "description": (
                "Optional. Title (or part of it), app name or id of a window to capture instead of the whole screen. The window is brought to the "
                "front and only it is captured; from then on, all coordinates, zoom and templates are relative to that window until you pass "
                "window='screen' to go back to the full screen. Omit to keep the current view.")}}
            shot_extra = " By default captures the whole primary display; pass 'window' to capture a single application window."
        elif self.lock_window:
            shot_extra = " This server is locked to one application window: you only see and can click inside that window."
        reg = {"x0": num("Optional search region: left edge."), "y0": num("Optional search region: top edge."),
               "x1": num("Optional search region: right edge."), "y1": num("Optional search region: bottom edge.")}
        return [
            S("screenshot", "Take a screenshot and return it as an image. Always do this first, and again after "
              "actions whose effect you need to verify. " + cd + shot_extra, shot_props, ro=True),
            S("zoom", "Return an enlarged view of a rectangular area of the screen to read small text or details. " + cd,
              {"x0": num("Left edge."), "y0": num("Top edge."), "x1": num("Right edge."), "y1": num("Bottom edge.")},
              ["x0", "y0", "x1", "y1"], ro=True),
            S("click", "Move the mouse to a point and click. " + cd,
              {"x": num(X), "y": num(Y),
               "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left", "description": "Mouse button."},
               "count": {"type": "integer", "enum": [1, 2, 3], "default": 1, "description": "1 = single click, 2 = double click, 3 = triple click (select a line)."},
               "hold_keys": hold}, ["x", "y"]),
            S("drag", "Press the left mouse button at the start point, drag to the end point and release. " + cd,
              {"x1": num("Start x."), "y1": num("Start y."), "x2": num("End x."), "y2": num("End y."), "hold_keys": hold},
              ["x1", "y1", "x2", "y2"]),
            S("path", "Press the left mouse button at the first point, move through every point in order with even "
              "timing, and release at the last point. Use it to draw shapes or drag along a multi-point path. " + cd,
              {"points": {"type": "array", "minItems": 2, "maxItems": 1000, "description": "Points to visit, in order.",
                          "items": {"type": "object", "additionalProperties": False, "required": ["x", "y"],
                                    "properties": {"x": num(X), "y": num(Y)}}},
               "duration_ms": {"type": "integer", "minimum": 0, "maximum": 60000,
                               "description": "Total duration in milliseconds, spread evenly over the segments. Default: 100 ms per segment."}},
              ["points"]),
            S("move", "Move the mouse pointer to a point without clicking (e.g. to trigger a hover tooltip). " + cd,
              {"x": num(X), "y": num(Y)}, ["x", "y"]),
            S("scroll", "Scroll the mouse wheel, optionally at a given point. " + cd,
              {"direction": {"type": "string", "enum": ["up", "down", "left", "right"], "description": "Scroll direction."},
               "amount": {"type": "integer", "minimum": 1, "maximum": 50, "default": 3, "description": "Wheel clicks."},
               "x": num("Optional: x to scroll at."), "y": num("Optional: y to scroll at.")}, ["direction"]),
            S("type_text", "Type text at the current keyboard focus (click the input field first). Non-ASCII text such as Chinese is pasted via the clipboard.",
              {"text": {"type": "string", "maxLength": 4000, "description": "The text to type."}}, ["text"]),
            S("press_key", "Press a key or key combination, e.g. 'enter', 'esc', 'tab', 'ctrl+c', 'alt+tab', 'cmd+space', 'ctrl+shift+t'.",
              {"keys": {"type": "string", "maxLength": 60, "description": "Key or combination joined with '+'."},
               "repeat": {"type": "integer", "minimum": 1, "maximum": 50, "default": 1, "description": "How many times to press."}}, ["keys"]),
            S("wait", "Wait for a number of seconds (e.g. for a page or app to load), then you should take a screenshot.",
              {"seconds": {"type": "number", "minimum": 0, "maximum": 60, "default": 1, "description": "Seconds to wait."}}, ro=True),
            S("cursor_position", "Return the current mouse pointer position. " + cd, ro=True),
            S("save_template", "Save a small rectangular area of the LAST screenshot you took as a named template image (a button, icon or label), "
              "so that find_image / click_image / wait_for_image / run_rules can find it again locally and fast. Pick an area with distinctive shapes or text, not a flat colour. " + cd,
              {"name": {"type": "string", "description": "Template name: letters, digits, _ and - only."},
               "x0": num("Left edge."), "y0": num("Top edge."), "x1": num("Right edge."), "y1": num("Bottom edge."),
               "overwrite": {"type": "boolean", "default": False, "description": "Replace an existing template of the same name."}},
              ["name", "x0", "y0", "x1", "y1"], ro=True),
            S("list_templates", "List the saved template names.", ro=True),
            S("find_image", "Look for a saved template on the screen right now (local, no waiting). Returns whether it was found, the match score and its centre point. " + cd,
              {"template": tmpl, "threshold": thr, **reg}, ["template"], ro=True),
            S("wait_for_image", "Wait until a saved template appears on (or, with gone=true, disappears from) the screen. Polls locally about 10 times a second, so it is much faster than repeated screenshots. " + cd,
              {"template": tmpl, "timeout": {"type": "number", "minimum": 0.1, "maximum": 120, "default": 10, "description": "Max seconds to wait."},
               "gone": {"type": "boolean", "default": False, "description": "Wait for it to disappear instead."}, "threshold": thr, **reg},
              ["template"], ro=True),
            S("click_image", "Wait for a saved template to appear, then click on it. Does not depend on fixed coordinates, so it survives layout changes.",
              {"template": tmpl, "timeout": {"type": "number", "minimum": 0.1, "maximum": 120, "default": 10, "description": "Max seconds to wait for it."},
               "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
               "count": {"type": "integer", "enum": [1, 2, 3], "default": 1},
               "offset_x": {"type": "number", "default": 0, "description": "Click this many template-pixels right of the template centre."},
               "offset_y": {"type": "number", "default": 0, "description": "Click this many template-pixels below the template centre."},
               "threshold": thr, **reg}, ["template"]),
            S("click_text", "Find text on screen with OCR and click it in one call, so the OCR result never has to round-trip "
              "through the agent. Give the button/label text (e.g. 'Sign in'); it is recognized on a fresh screenshot and the "
              "best match is clicked. If the text is not found or scores below the threshold, nothing is clicked and the call "
              "fails. Returns the matched text, bbox and confidence plus the post-action screenshot. " + cd,
              {"text": {"type": "string", "maxLength": 300, "description": "The button/label text to find on screen."},
               "region": {"type": "array", "minItems": 4, "maxItems": 4,
                          "description": "Optional search region [x0, y0, x1, y1]: OCR only looks inside it. "
                                         "The match and click still use full-screenshot coordinates.",
                          "items": num("Region edge.")},
               "threshold": thr}, ["text"]),
            S("run_rules",
              "Hand a repetitive or fast reactive job to the local machine: it watches the screen about 10 times a second and, whenever a saved "
              "template appears, runs that rule's action immediately, with no model round trip. Returns when the 'stop_when' template appears, when the "
              "timeout is reached, or (if unknown_after is set) when the screen has matched nothing known for that long -- then you get a screenshot "
              "and decide what to do (e.g. close an unexpected popup) before calling run_rules again. "
              "Rule example: {\"template\":\"ok_button\",\"then\":\"click\"}. 'then' is one of click, double_click, right_click, middle_click (clicks the "
              "match), 'key:<keys>' (e.g. 'key:esc') or 'type:<text>', or a list of these.",
              {"rules": {"type": "array", "minItems": 1, "maxItems": 20, "description": "Rules, checked in order.", "items": {
                  "type": "object", "additionalProperties": False, "required": ["template", "then"],
                  "properties": {
                      "name": {"type": "string", "description": "Optional label."},
                      "template": tmpl, "threshold": thr,
                      "then": {"description": "Action string or list of action strings (see tool description).", "anyOf": [
                          {"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                      "offset_x": {"type": "number", "default": 0}, "offset_y": {"type": "number", "default": 0},
                      "cooldown": {"type": "number", "minimum": 0, "default": 1.0, "description": "Min seconds between two firings of this rule."},
                      "max_times": {"type": "integer", "minimum": 0, "default": 0, "description": "Max firings; 0 = unlimited."}}}},
               "stop_when": {"type": "object", "additionalProperties": False, "required": ["template"], "description": "Finish when this template is seen.",
                             "properties": {"template": tmpl, "threshold": thr}},
               "idle": {"type": "array", "maxItems": 10, "description": "Templates that are always on screen during normal waiting. Seeing one means 'nothing unexpected'.",
                        "items": {"type": "object", "additionalProperties": False, "required": ["template"],
                                  "properties": {"template": tmpl, "threshold": thr}}},
               "timeout": {"type": "number", "minimum": 1, "maximum": 600, "default": 60, "description": "Max seconds to run."},
               "unknown_after": {"type": "number", "minimum": 1, "maximum": 600,
                                 "description": "Optional. Return with status 'unknown_screen' if no rule/idle template matched for this many seconds."}},
              ["rules"]),
            S("run_command",
              "Run a shell command synchronously through the platform's own shell (PowerShell 7 or Windows PowerShell 5.1 on Windows, "
              "bash -lc on macOS/Linux, sh on Android) and return stdout, stderr and the exit code. stdin is closed, so commands must not "
              "ask for input. Prefer this for CLI-first work (querying the system, running scripts, opening applications); after a command "
              "that changes the screen you get a fresh post-action screenshot. Each stream is truncated to 8000 characters.",
              {"command": {"type": "string", "description": "Command line to run in the platform shell."},
               "timeout_ms": {"type": "integer", "minimum": 1, "maximum": 600000, "default": 30000,
                              "description": "Kill the command and return timed_out=true after this many milliseconds."},
               "cwd": {"type": "string", "description": "Working directory to run in. Defaults to the VC process working directory."}},
              ["command"]),
        ] + win_specs

    # ------------------------------------------------------------------------
    # 工具实现(方法名 t_<tool>,参数名 = schema 字段名)
    # ------------------------------------------------------------------------
    def t_screenshot(self, window=None):
        if self.lock_window:
            self._select_window(self.lock_window, focus=True)  # 锁定模式:每次重新找一遍(窗口可能被重开),并确保它在前台
        elif window is not None:
            if window.strip().lower() in ("screen", "full", "fullscreen", "full_screen"):
                self._clear_window()
            else:
                self._select_window(window, focus=True)
        elif self._target is not None:
            self._track(strict=False)  # 沿用当前窗口:位置/大小变了就刷新
        img = self.screen.capture_image()
        self._seen = img
        cx, cy = self.screen.cursor_in_shot_space()
        mode = "0-1000 normalized" if self.coord_mode == "norm1000" else "pixels"
        px = self._out(cx, cy)
        what = (f"Window {self._target['title']!r}, " if self._target else "Full screen, ")
        inside = 0 <= cx <= img.width and 0 <= cy <= img.height
        ptr = f"Mouse pointer at {px[0]:g},{px[1]:g}." if inside else "Mouse pointer is outside this view."
        return self._shot_result(
            f"{what}screenshot {img.width}x{img.height}px. Coordinates for later actions: {mode}. {ptr}", img)

    def t_list_windows(self):
        wins = self._need_wm().listing()
        lines = [f"id={w.id}{' [active]' if w.foreground else ''}{' [minimized]' if w.minimized else ''} {w.title!r} (app: {w.app or '?'}, {w.w}x{w.h})"
                 for w in wins]
        return ToolResult("\n".join(lines) if lines else "(no windows found)", data={"windows": [w.to_dict() for w in wins]})

    def t_focus_window(self, window):
        wm = self._need_wm()
        w = wm.bring_to_front(wm.find(window))
        return ToolResult(f"Window {w.title!r} is now in front and focused.", data=w.to_dict())

    def t_zoom(self, x0, y0, x1, y1):
        a, b = self._px(x0, y0), self._px(x1, y1)
        img = self.screen.zoom_image([a[0], a[1], b[0], b[1]])
        return self._shot_result(f"Zoomed view of region ({x0:g},{y0:g})-({x1:g},{y1:g}). Do not use coordinates from this image; use the full screenshot.", img)

    def t_click(self, x, y, button="left", count=1, hold_keys=""):
        name = {("left", 1): "left_click", ("left", 2): "double_click", ("left", 3): "triple_click",
                ("right", 1): "right_click", ("middle", 1): "middle_click"}.get((button, count))
        if name is None:
            raise ToolError("right/middle 按钮只支持 count=1")
        inp = {"coordinate": self._px(x, y)}
        if hold_keys:
            inp["text"] = hold_keys
        self._act(name, inp)
        return ToolResult(f"{name} at ({x:g},{y:g}) done. Take a screenshot to see the result.")

    def t_drag(self, x1, y1, x2, y2, hold_keys=""):
        inp = {"start_coordinate": self._px(x1, y1), "coordinate": self._px(x2, y2)}
        if hold_keys:
            inp["text"] = hold_keys
        self._act("left_click_drag", inp)
        return ToolResult(f"dragged ({x1:g},{y1:g}) -> ({x2:g},{y2:g}). Take a screenshot to see the result.")

    def t_path(self, points, duration_ms=None):
        pts = [self._px(p["x"], p["y"]) for p in points]
        inp = {"points": pts}
        if duration_ms is not None:
            inp["duration_ms"] = duration_ms
        self._act("path", inp)
        total = duration_ms if duration_ms is not None else 100 * (len(pts) - 1)
        return ToolResult(f"path drawn through {len(pts)} points over {total}ms. Take a screenshot to see the result.")

    def t_move(self, x, y):
        self._act("mouse_move", {"coordinate": self._px(x, y)})
        return ToolResult(f"mouse moved to ({x:g},{y:g}).")

    def t_scroll(self, direction, amount=3, x=None, y=None):
        inp = {"scroll_direction": direction, "scroll_amount": amount}
        if x is not None and y is not None:
            inp["coordinate"] = self._px(x, y)
        self._act("scroll", inp)
        return ToolResult(f"scrolled {direction} {amount}. Take a screenshot to see the result.")

    def t_type_text(self, text):
        self._act("type", {"text": text})
        return ToolResult(f"typed {len(text)} characters.")

    def t_press_key(self, keys, repeat=1):
        self._act("key", {"text": keys, "repeat": repeat})
        return ToolResult(f"pressed {keys}" + (f" x{repeat}" if repeat > 1 else "") + ".")

    def t_wait(self, seconds=1):
        deadline = time.time() + seconds
        while time.time() < deadline and not self._cancel.is_set():
            time.sleep(min(0.1, max(0.0, deadline - time.time())))
        return ToolResult(f"waited {seconds:g}s.")

    def t_cursor_position(self):
        x, y = self.screen.cursor_in_shot_space()
        p = self._out(x, y)
        return ToolResult(f"x={p[0]:g}, y={p[1]:g}", data={"x": p[0], "y": p[1]})

    def t_save_template(self, name, x0, y0, x1, y1, overwrite=False):
        if self._seen is None:
            raise ToolError("先调用 screenshot 看一眼屏幕,再从那张截图里框模板。")
        path = self._tpath(name)
        if path.exists() and not overwrite:
            raise ToolError(f"模板 {name!r} 已存在;换个名字,或加 overwrite=true。")
        a, b = self._px(x0, y0), self._px(x1, y1)
        img = self._seen
        box = (max(0, round(min(a[0], b[0]))), max(0, round(min(a[1], b[1]))),
               min(img.width, round(max(a[0], b[0]))), min(img.height, round(max(a[1], b[1]))))
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            raise ToolError("模板区域太小(至少 8x8 像素)。")
        crop = img.crop(box)
        from PIL import ImageStat
        if ImageStat.Stat(crop.convert("L")).stddev[0] < 2.0:
            raise ToolError("这块区域几乎是纯色,没法用来匹配。请选有明显图案/文字/边缘的区域。")
        from PIL.PngImagePlugin import PngInfo
        info = PngInfo()
        info.add_text("screen", f"{img.width}x{img.height}")  # 记下截图尺寸,分辨率变了也能缩放模板
        self.template_dir.mkdir(parents=True, exist_ok=True)
        crop.save(path, pnginfo=info)
        return ToolResult(f"saved template {name!r} ({crop.width}x{crop.height}px).", data={"name": name, "width": crop.width, "height": crop.height})

    def t_list_templates(self):
        names = sorted(f.stem for f in self.template_dir.glob("*.png")) if self.template_dir.exists() else []
        return ToolResult(json.dumps(names, ensure_ascii=False), data={"templates": names})

    def _match_now(self, template, threshold, a):
        tpl, rec = self._load_tpl(template)
        frame = self._capture_frame()
        result = self.locator.locate(frame, tpl, threshold=threshold, scale=self._scale_for(rec),
                                     region=self._region_px(a),
                                     screenshot_version=frame.version)
        cx, cy = result.center
        return result.confidence, cx, cy

    def t_find_image(self, template, threshold=0.85, **region):
        score, cx, cy = self._match_now(template, threshold, region)
        found = score >= threshold
        p = self._out(cx, cy)
        data = {"found": found, "score": round(score, 3), "x": p[0] if found else None, "y": p[1] if found else None}
        txt = f"found {template!r} at ({p[0]:g},{p[1]:g}) score {score:.2f}" if found else f"{template!r} not found (best score {score:.2f}, threshold {threshold})"
        return ToolResult(txt, data=data)

    def _wait_img(self, template, timeout, threshold, present, region):
        tpl, rec = self._load_tpl(template)
        scale = self._scale_for(rec)
        reg = self._region_px(region)
        waited = self.locator.wait_until(self._capture_frame, tpl, timeout=timeout, threshold=threshold,
                                         region=reg, scale=scale, present=present, poll=0.1,
                                         should_stop=self._cancel.is_set)
        cx, cy = waited.result.center
        return waited.matched, waited.result.confidence, cx, cy, scale

    def t_wait_for_image(self, template, timeout=10, gone=False, threshold=0.85, **region):
        ok, score, cx, cy, _ = self._wait_img(template, timeout, threshold, not gone, region)
        p = self._out(cx, cy)
        what = "disappeared" if gone else "appeared"
        if ok:
            return ToolResult(f"{template!r} {what} (score {score:.2f})" + ("" if gone else f" at ({p[0]:g},{p[1]:g})"),
                              data={"ok": True, "score": round(score, 3), "x": None if gone else p[0], "y": None if gone else p[1]})
        return ToolResult(f"{template!r} did NOT {what.replace('disappeared', 'disappear').replace('appeared', 'appear')} within {timeout:g}s (last score {score:.2f}, threshold {threshold}). Take a screenshot to see what is on screen.",
                          data={"ok": False, "score": round(score, 3)})

    def t_click_image(self, template, timeout=10, button="left", count=1, offset_x=0, offset_y=0, threshold=0.85, **region):
        ok, score, cx, cy, (sx, sy) = self._wait_img(template, timeout, threshold, True, region)
        if not ok:
            raise ToolError(f"{template!r} did NOT appear within {timeout:g}s (last score {score:.2f}, threshold {threshold}); nothing was clicked. Take a screenshot to see what is on screen.")
        name = {("left", 1): "left_click", ("left", 2): "double_click", ("left", 3): "triple_click",
                ("right", 1): "right_click", ("middle", 1): "middle_click"}.get((button, count))
        if name is None:
            raise ToolError("right/middle 按钮只支持 count=1")
        self._act(name, {"coordinate": [cx + offset_x * sx, cy + offset_y * sy]})
        p = self._out(cx, cy)
        return ToolResult(f"clicked {template!r} at ({p[0]:g},{p[1]:g}) score {score:.2f}.", data={"score": round(score, 3), "x": p[0], "y": p[1]})

    def t_click_text(self, text, region=None, threshold=0.85):
        # The region arrives in the same coordinate system as every other tool;
        # the OCR locator wants absolute screenshot pixels, so convert first.
        reg = None
        if region is not None:
            a, b = self._px(region[0], region[1]), self._px(region[2], region[3])
            reg = {"x0": a[0], "y0": a[1], "x1": b[0], "y1": b[1], "relative": False}
        frame = self._capture_frame()
        result = self.ocr_locator.locate(frame, text, threshold=threshold, region=reg)
        if not result.found:
            raise ToolError(
                f"OCR could not click {text!r}: {result.error or 'text was not found'}; "
                "nothing was clicked. Take a screenshot to see what is on screen, or pass "
                "a region around the text and/or lower the threshold.")
        matched = str(result.details.get("matched_text") or text)
        cx, cy = result.center
        self._act("left_click", {"coordinate": [cx, cy]})
        p = self._out(cx, cy)
        bbox = [round(v, 2) for v in result.bbox.as_xyxy()]
        return ToolResult(
            f"clicked text {matched!r} at ({p[0]:g},{p[1]:g}), confidence "
            f"{result.confidence:.2f}, bbox {bbox}.",
            data={"text": matched, "bbox": bbox,
                  "confidence": round(float(result.confidence), 3),
                  "x": p[0], "y": p[1]})

    # ---- run_rules ----
    @staticmethod
    def _compile_then(then, offset) -> list[dict]:
        items = [then] if isinstance(then, str) else list(then)
        if not items:
            raise ToolError("then 不能为空")
        acts = []
        for it in items:
            if not isinstance(it, str):
                raise ToolError(f"then 里每一项都要是字符串,收到 {it!r}")
            if it in CLICK_NAMES:
                acts.append({"name": CLICK_NAMES[it], "at": "match", "offset": offset})
            elif it.startswith("key:") and it[4:].strip():
                acts.append({"name": "key", "input": {"text": it[4:].strip()}})
            elif it.startswith("type:") and it[5:]:
                acts.append({"name": "type", "input": {"text": it[5:]}})
            else:
                raise ToolError(f"不认识的 then 动作 {it!r}。可用: {sorted(CLICK_NAMES)}、'key:<keys>'、'type:<text>'")
        return acts

    def t_run_rules(self, rules, stop_when=None, idle=None, timeout=60, unknown_after=None):
        rl, stop, idl = [], None, []
        for i, r in enumerate(rules):
            self._tpath(r["template"])
            d = {"name": r.get("name") or f"{r['template']}", "image": f"{r['template']}.png",
                 "threshold": r.get("threshold", 0.85), "cooldown": r.get("cooldown", 1.0), "max_times": r.get("max_times", 0),
                 "after": 0.05,
                 "actions": self._compile_then(r["then"], [r.get("offset_x", 0), r.get("offset_y", 0)])}
            rl.append(Rule(d, self.template_dir, None, i + 1))
        if stop_when:
            self._tpath(stop_when["template"])
            stop = Rule({"image": f"{stop_when['template']}.png", "threshold": stop_when.get("threshold", 0.85)},
                        self.template_dir, None, 0, is_stop=True)
        for i, r in enumerate(idle or []):
            self._tpath(r["template"])
            idl.append(Rule({"name": f"idle:{r['template']}", "image": f"{r['template']}.png", "threshold": r.get("threshold", 0.85)},
                            self.template_dir, None, 0, is_stop=True))
        lines: list[str] = []
        res = run_rule_loop(rl, stop, idl, None, self.screen, self.ex_fast, poll=0.1, timeout=timeout, max_actions=2000,
                            unknown_after=unknown_after, on_unknown=None, dry=self.ex_fast.dry_run,
                            log=lambda s: lines.append(s.strip()), should_stop=self._cancel.is_set)
        st = res["status"]
        summary = {"status": st, "rules_fired": res["fired"], "seconds": res["elapsed"], "counts": res["counts"]}
        hint = {"stopped": "stop_when template was seen: done.",
                "timeout": "Timed out before stop_when appeared." if stop else "Ran for the full timeout.",
                "max_actions": "Hit the 2000-action safety limit.",
                "unknown_screen": f"Nothing known matched for {unknown_after or 0:g}s. Look at the screenshot, handle what is on screen (e.g. a popup), then call run_rules again if needed.",
                "cancelled": "Cancelled."}[st]
        text = f"run_rules finished: status={st}. {hint} Rules fired {res['fired']} times in {res['elapsed']}s. Per rule: {json.dumps(res['counts'], ensure_ascii=False)}"
        if st == "unknown_screen" or st == "timeout":
            out = self._shot_result(text)
            self._seen = self.screen.last_img
        else:
            out = ToolResult(text)
        out.data = summary
        out.is_error = False
        return out

    # ---- run_command ----
    def t_run_command(self, command, timeout_ms=30000, cwd=None):
        workdir = os.path.abspath(os.path.expanduser(cwd)) if cwd else os.getcwd()
        if not os.path.isdir(workdir):
            raise ToolError(f"Working directory does not exist or is not a directory: {workdir!r}")
        argv = _shell_argv(command)
        creationflags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                         if sys.platform.startswith("win") else 0)
        try:
            proc = subprocess.Popen(argv, cwd=workdir, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    creationflags=creationflags)
        except OSError as exc:
            raise ToolError(f"Could not start shell {argv[0]!r}: {exc}") from None
        timed_out = False
        try:
            out_b, err_b = proc.communicate(timeout=timeout_ms / 1000.0)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            out_b, err_b = proc.communicate()  # keep whatever was written before the kill
        stdout, stderr = _decode_output(out_b), _decode_output(err_b)
        out_total, err_total = len(stdout), len(stderr)
        stdout, stderr = stdout[:RUN_COMMAND_OUTPUT_LIMIT], stderr[:RUN_COMMAND_OUTPUT_LIMIT]
        head = (f"Command timed out after {timeout_ms} ms and was killed." if timed_out
                else "Command finished.")
        lines = [f"{head} exit_code={proc.returncode}, timed_out={str(timed_out).lower()}."]
        for label, text, total in (("stdout", stdout, out_total), ("stderr", stderr, err_total)):
            if not text:
                lines.append(f"{label}: (empty)")
                continue
            lines.append(f"{label}:\n{text}")
            if total > RUN_COMMAND_OUTPUT_LIMIT:
                lines.append(f"[{label} truncated: showing first {RUN_COMMAND_OUTPUT_LIMIT} "
                             f"of {total} characters]")
        data = {"stdout": stdout, "stderr": stderr, "exit_code": proc.returncode,
                "timed_out": timed_out,
                "stdout_truncated": out_total > RUN_COMMAND_OUTPUT_LIMIT,
                "stderr_truncated": err_total > RUN_COMMAND_OUTPUT_LIMIT}
        return ToolResult("\n".join(lines), data=data)


# ----------------------------------------------------------------------------
# 工具定义 → 各家函数调用格式
# ----------------------------------------------------------------------------

GEMINI_KEYS = {"type", "description", "enum", "properties", "required", "items", "minimum", "maximum", "nullable", "format", "minItems", "maxItems"}


def _gemini_schema(s):
    """Gemini 只支持 JSON Schema 的一个子集:去掉 additionalProperties/default/maxLength 等,anyOf 退化成第一个分支的 string/array 说明。"""
    if isinstance(s, list):
        return [_gemini_schema(x) for x in s]
    if not isinstance(s, dict):
        return s
    s = dict(s)
    if "anyOf" in s:
        # then: string | array<string> —— Gemini 不支持 anyOf 的话就当 array<string>,并在描述里说明
        desc = s.get("description", "")
        s = {"type": "array", "items": {"type": "string"}, "description": desc + " (always pass a list of strings)"}
    out = {}
    for k, v in s.items():
        if k not in GEMINI_KEYS:
            continue
        if k == "properties":
            out[k] = {pk: _gemini_schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _gemini_schema(v)
        else:
            out[k] = v
    return out


def _strict_schema(s):
    """OpenAI strict 模式:所有字段必填、additionalProperties=false,可选字段用 null 联合表示;去掉 default/min/max 等未必支持的关键字。"""
    if isinstance(s, dict):
        if "anyOf" in s:
            return {"anyOf": [_strict_schema(x) for x in s["anyOf"]], **({"description": s["description"]} if "description" in s else {})}
        t = s.get("type")
        out = {k: v for k, v in s.items() if k in ("type", "description", "enum", "items")}
        if t == "object":
            props = s.get("properties", {})
            req = set(s.get("required", []))
            out["properties"] = {}
            for k, v in props.items():
                sub = _strict_schema(v)
                if k not in req:
                    if "type" in sub and isinstance(sub["type"], str):
                        sub["type"] = [sub["type"], "null"]
                    elif "anyOf" in sub:
                        sub["anyOf"] = sub["anyOf"] + [{"type": "null"}]
                    if "enum" in sub:
                        sub["enum"] = sub["enum"] + [None]
                out["properties"][k] = sub
            out["required"] = list(props)
            out["additionalProperties"] = False
        elif t == "array" and "items" in s:
            out["items"] = _strict_schema(s["items"])
        return out
    return s


def to_provider_tools(specs: list[ToolSpec], fmt: str, *, strict: bool = False, prefix: str = "") -> list | dict:
    """fmt: mcp | openai | openai-responses | anthropic | gemini"""
    out = []
    for s in specs:
        name = prefix + s.name
        params = copy.deepcopy(s.parameters)
        if fmt == "mcp":
            out.append({"name": name, "description": s.description, "inputSchema": params,
                        "annotations": {"readOnlyHint": s.read_only, "destructiveHint": False, "openWorldHint": False}})
        elif fmt == "openai":
            fn = {"name": name, "description": s.description, "parameters": _strict_schema(params) if strict else params}
            if strict:
                fn["strict"] = True
            out.append({"type": "function", "function": fn})
        elif fmt == "openai-responses":
            d = {"type": "function", "name": name, "description": s.description, "parameters": _strict_schema(params) if strict else params}
            d["strict"] = bool(strict)
            out.append(d)
        elif fmt == "anthropic":
            out.append({"name": name, "description": s.description, "input_schema": params})
        elif fmt == "gemini":
            out.append({"name": name, "description": s.description, "parameters": _gemini_schema(params)})
        else:
            raise ValueError(f"未知格式 {fmt!r};可选 mcp / openai / openai-responses / anthropic / gemini")
    return {"function_declarations": out} if fmt == "gemini" else out  # Gemini: tools=[{"function_declarations":[...]}]


def result_to_mcp(res: ToolResult) -> dict:
    content = [{"type": "text", "text": res.text}] + [{"type": "image", "data": b, "mimeType": m} for b, m in res.images]
    out = {"content": content, "isError": bool(res.is_error)}
    if res.data is not None:
        out["structuredContent"] = res.data
    return out


def result_to_anthropic(res: ToolResult, tool_use_id: str) -> dict:
    content = [{"type": "text", "text": res.text}] + [
        {"type": "image", "source": {"type": "base64", "media_type": m, "data": b}} for b, m in res.images]
    d = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if res.is_error:
        d["is_error"] = True
    return d


def result_to_openai_messages(res: ToolResult, tool_call_id: str) -> list[dict]:
    """Chat Completions:tool 消息只能放文字,图片放在紧跟着的一条 user 消息里。"""
    msgs = [{"role": "tool", "tool_call_id": tool_call_id, "content": ("ERROR: " if res.is_error else "") + res.text}]
    if res.images:
        msgs.append({"role": "user", "content": [{"type": "text", "text": "(screen image from the previous tool call)"}] + [
            {"type": "image_url", "image_url": {"url": f"data:{m};base64,{b}"}} for b, m in res.images]})
    return msgs


def result_to_openai_responses_items(res: ToolResult, call_id: str) -> list[dict]:
    """Responses API:function_call_output 放文字;图片作为后续 user 消息里的 input_image。"""
    items = [{"type": "function_call_output", "call_id": call_id, "output": ("ERROR: " if res.is_error else "") + res.text}]
    if res.images:
        items.append({"role": "user", "content": [{"type": "input_text", "text": "(screen image from the previous tool call)"}] + [
            {"type": "input_image", "image_url": f"data:{m};base64,{b}"} for b, m in res.images]})
    return items


def result_to_gemini_parts(res: ToolResult, name: str) -> list[dict]:
    """Gemini(REST 风格 camelCase):functionResponse + 图片 inlineData。"""
    parts = [{"functionResponse": {"name": name, "response": {"result": res.text, "isError": bool(res.is_error)}}}]
    parts += [{"inlineData": {"mimeType": m, "data": b}} for b, m in res.images]
    return parts
