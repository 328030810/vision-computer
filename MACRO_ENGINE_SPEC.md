# Macro Engine Specification (Phase 4)

**Module:** `automation/macro_engine.py`
**Status:** Implemented and tested; live desktop execution NOT VERIFIED in this
host session
**Related:** `automation/actions.py`, `automation/conditions.py`,
`automation/errors.py`, `macro_runner.py`

---

## 1. Purpose

`MacroEngine` replays recorded JSON macros deterministically, without an AI
model or network call. It is the Phase 4 replacement for the direct
`Screen`/`Executor` loop that used to live inside `macro_runner.py`.

Design constraints:

* only `core/`, `interfaces/` and automation-internal modules are imported;
* all capture/input goes through `ComputerInterface`;
* all image lookup goes through `LocatorInterface`;
* no PyAutoGUI/mss/Pillow/OpenCV/AI-SDK import;
* the legacy macro JSON format remains readable;
* the `macro_runner.py` CLI remains compatible.

---

## 2. Public API

```python
from automation import MacroEngine, MacroError, MacroTimeoutError

engine = MacroEngine(
    computer,                 # ComputerInterface (required)
    locator=None,             # LocatorInterface (required for image steps/conditions)
    base_dir=None,            # base directory for relative image paths
    dry_run=False,
    default_timeout=None,     # seconds, per step
    default_retries=0,
    retry_delay=0.0,
    on_error="stop",          # stop | continue | skip
    variables=None,           # dict used by conditions/interpolation
    speed=1.0,                # divides wait durations and after delays
    sleep=time.sleep,
    logger=None,
    event_bus=None,
)
```

### 2.1 Loading

```python
steps = engine.load_macro("demo/macro_demo.json")      # path
steps = engine.load_macro(data_dict, base_dir="...")   # mapping
step  = engine.add_step({"name": "left_click", "input": {"coordinate": [10, 20]}})
```

`load_macro` accepts the legacy shape:

```json
{
  "version": 1,
  "task": "...",
  "screen": [1920, 1080],
  "steps": [ { "name": "...", "input": {...}, "after": 0.5 } ]
}
```

`screen` is the recorded screenshot size; inputs are scaled to the current
screenshot size at execution time.

### 2.2 Executing

```python
result = engine.execute(
    steps=None,                 # default: loaded steps
    loop=1,
    interval=0.0,               # seconds between loops
    speed=None,                 # override constructor speed
    start_at=1,                 # 1-based step index
    timeout=None,               # whole-run timeout (seconds)
    cancel_event=None,          # threading.Event-like
    should_stop=None,           # callable -> bool
    on_loop_start=None,         # (repeat, loops)
    on_step_start=None,         # (MacroStep)
    on_step_finish=None,        # (StepRecord)
    on_retry=None,              # (MacroStep, attempt, error)
    guard=None,                 # (MacroStep, ConditionContext) -> None
)
result = engine.run(...)        # alias of execute
engine.cancel("reason")         # thread-safe cancellation
engine.reset_cancel()
engine.capture(force=True)      # screenshot cache used by guards/conditions
```

`guard` is the hook used by `macro_runner --verify` for anchor verification; it
may raise `MacroError` to stop the step.

---

## 3. Step schema

| Field | Type | Default | Meaning |
|---|---|---|---|
| `name` | str | required | Action name (see §4) or image step |
| `input` | object | `{}` | Action arguments |
| `condition` / `if` / `when` | bool/str/object | none | Execute only when the condition matches (§5) |
| `timeout` | number | engine default (None) | Per-step wall-clock budget |
| `retries` | int | engine default (0) | Extra attempts after the first failure |
| `retry_delay` | number | engine default (0) | Seconds between attempts |
| `retry` | int or `{times, delay}` | none | Alternative retry form |
| `on_error` / `on_failure` | `stop`/`continue`/`skip` | engine default (`stop`) | Fail-fast or continue with later steps |
| `after` | number | 0.5 for actions, 0 for waits/image steps | Delay after a successful step |
| `set` | object | `{}` | Variables assigned after success |
| `anchor` | str | none | Used by the CLI `--verify` guard (not by the engine itself) |

A step with `on_error: continue` that fails is recorded as `failed`; execution
continues. The overall `MacroResult.status` becomes `failed` (honest), even
though later steps ran.

---

## 4. Action vocabulary

The engine speaks the historical 17-action names and translates them to the
seven `ComputerInterface` verbs.

| Macro action | ComputerInterface call | Notes |
|---|---|---|
| `left_click` | `click(x, y, button="left", count=1, hold_keys=...)` | `text` is the modifier combo |
| `right_click` | `click(..., button="right")` | |
| `middle_click` | `click(..., button="middle")` | |
| `double_click` | `double_click(x, y)` | |
| `triple_click` | `click(..., count=3)` | |
| `left_click_drag` | `drag(start, end)` | `start_coordinate`, `coordinate` |
| `mouse_move` | `move(x, y)` | |
| `scroll` | `scroll(direction, amount, x=None, y=None, hold_keys=...)` | `scroll_direction`, `scroll_amount` |
| `type` | `type_text(text)` | Unicode handled by the backend |
| `key` | `press_key(keys, repeat)` | `text`, `repeat` |
| `wait` | engine sleeps | `duration` (divided by `speed`) |
| `screenshot` | `get_screenshot()` | dry-run: not called |
| `zoom` | `get_screenshot(region=...)` | dry-run: not called |
| `hold_key` | optional backend `hold_key(text, duration)` | raises `UnsupportedActionError` if absent |
| `left_mouse_down` | optional backend `mouse_down()` | same |
| `left_mouse_up` | optional backend `mouse_up()` | same |
| `cursor_position` | optional backend `cursor_position()` | same |
| `wait_for` / `wait_gone` | Locator `wait_until(...)` | image steps |
| `click_image` | Locator wait + click at match | image steps |

Coordinates are **screenshot pixels** of the most recent `Screenshot` returned
by the Computer. Recorded coordinates are scaled by
`current_size / recorded_size` before execution.

Image steps (`wait_for`, `wait_gone`, `click_image`) accept:

| Field | Default | Meaning |
|---|---|---|
| `image` | required | Template path relative to the macro/base directory |
| `timeout` | 10 | Seconds to wait |
| `threshold` | 0.85 | Match threshold |
| `region` | none | Search region `[x0,y0,x1,y1]` (recorded coordinates) |
| `on_timeout` | `stop` | `stop` raises; `skip` records a skip and continues |
| `action` | `left_click` | `click_image` only |
| `offset` | `[0,0]` | `click_image` offset from the match centre |
| `text` | none | `click_image` modifier combo |

---

## 5. Conditions

Conditions are evaluated **once per step before execution**. If false, the step
is recorded as `skipped` and no input is produced. A skipped condition in
dry-run is treated as neutral/true so a dry-run can list all steps.

Accepted forms:

```json
{"type": "image", "image": "ok.png", "present": true, "threshold": 0.85,
 "region": [0,0,640,480], "scale": [1.0,1.0]}

{"type": "variable", "name": "count", "op": ">=", "value": 3}

{"type": "all", "conditions": [ ... ]}
{"type": "any", "conditions": [ ... ]}
{"type": "not", "condition": { ... }}

true
false
"variable_name"            // truthiness shorthand
```

Variable operators: `exists`, `not_exists`, `truthy`, `falsy`, `==`, `!=`,
`>`, `>=`, `<`, `<=`, `contains`, `not_contains`, `in`, `not_in`, `matches`
(regex). Comparisons use numbers when both values look numeric, otherwise
strings. Dotted variable names (`match.x`) are supported.

Image conditions load templates through the Locator port
(`locator.load_template`) and call `locator.locate(...)`. When template or
recorded sizes are known, an explicit scale is passed (legacy single-scale
behaviour); otherwise the locator may use multi-scale search.

Variable interpolation in `input` values: a string exactly equal to
`"${name}"` keeps the variable's native type; embedded `${name}` placeholders
are rendered as text. Unknown placeholders are left untouched.

---

## 6. Execution flow

```
validate steps / capture once (unless dry-run)
for each loop repetition:
    for each selected step:
        1. cancellation/timeout check
        2. evaluate condition (if any); false -> record "skipped"
        3. call guard (e.g. anchor verification)
        4. attempts = 0
           loop:
             attempts += 1
             prepare input: interpolate + scale + speed-adjust wait
             execute:
               - wait: interruptible sleep
               - image step: Locator wait/locate (+ click for click_image)
               - action: ActionDispatcher -> ComputerInterface
               - if timeout: run in a daemon worker
             on success: apply `set`, record "ok"
             on failure: record error; if attempts remain -> retry
                         else apply on_error
        5. after-delay (0.5 default, speed-adjusted, skipped in dry-run)
    interval between loops
finalize status: completed | failed | timeout | cancelled
```

---

## 7. Timeout semantics

* `step.timeout` is wall-clock seconds for one attempt.
* The action runs in a daemon `threading.Thread`.
* On expiry the engine:
  * marks the record `timed_out=True`,
  * calls `computer.cancel_active_action(reason)` when available,
  * raises `MacroTimeoutError`,
  * optionally retries (`retries` still applies),
  * stops the run with `MacroResult.status="timeout"` when the failure policy is
    `stop`.
* A blocked OS call cannot be force-killed; the worker may finish later. The
  engine does not wait for it longer than the timeout.
* `execute(timeout=...)` is an optional whole-run budget.

---

## 8. Cancellation

Three mechanisms are checked between steps, while waiting, and while a step
runs under a timeout:

1. `engine.cancel(reason)` (internal event);
2. `cancel_event` passed to `execute` — `threading.Event`, a token with
   `is_set()`/`is_cancelled()`, or an object with a boolean `cancelled`;
3. `should_stop()` predicate.

Cancellation records the current step as `cancelled`, sets
`MacroResult.status="cancelled"`, and asks the Computer to cancel its in-flight
action. It does not inject further input.

---

## 9. Retry and failure handling

* `retries: 3` means up to **4 attempts** (initial + 3 retries).
* Retry waits `retry_delay` between attempts, interruptibly.
* Retries apply to failed action results, exceptions and step timeouts.
* `on_error: stop` (default) aborts the macro; `continue`/`skip` moves to the
  next step.
* Failed image-step `on_timeout: skip` is recorded as `skipped` (not failed).
* The overall status prioritizes `cancelled` > `timeout` > `failed` >
  `completed`.

---

## 10. Execution recording

Every attempt is summarized in a `StepRecord`:

```json
{
  "index": 1,
  "name": "left_click",
  "input": {"coordinate": [100, 200]},
  "status": "ok",                  // ok | skipped | failed | timed_out | cancelled
  "attempts": 1,
  "duration_ms": 12.4,
  "output": "left_click x1 at (100,200) done.",
  "condition": {"matched": true, "condition": "image", "details": {...}},
  "timed_out": false,
  "screenshot_version": 4
}
```

`MacroResult`:

```json
{
  "status": "completed",           // completed | failed | timeout | cancelled
  "ok": true,
  "elapsed": 1.23,
  "loop": 1,
  "total_steps": 3,
  "counts": {"ok": 3, "skipped": 0, "failed": 0, "timed_out": 0, "cancelled": 0},
  "error": null,
  "variables": {"...": "..."},
  "steps": [ ... ]
}
```

`to_dict()` is JSON-serializable. `engine.last_result` keeps the most recent
result.

---

## 11. Dry-run

`dry_run=True`:

* performs **no** screen capture and **no** input;
* records action steps as `ok` with `output="dry run: <name>"`;
* records image steps as `skipped` (reason `dry-run image step`);
* image conditions are `skipped` and treated as neutral;
* does not sleep `after` delays.

This is what `macro_runner.py --dry-run` uses to list a macro safely.

---

## 12. Error classes

| Error | Base | Meaning |
|---|---|---|
| `AutomationError` | `core.errors.VisionComputerError` | base automation error |
| `MacroError` | `AutomationError` | malformed/unsupported macro |
| `MacroTimeoutError` | `MacroError` | step exceeded its timeout |
| `ActionExecutionError` | `AutomationError` | action returned a failed result |
| `UnsupportedActionError` | `AutomationError` | action not expressible through the port |
| `ConditionError` | `AutomationError` | condition build/evaluation failure |

---

## 13. Example

```json
{
  "version": 1,
  "task": "Open the form, fill it and submit",
  "screen": [1920, 1080],
  "steps": [
    {
      "name": "wait_for",
      "input": {"image": "login_button.png", "timeout": 10, "threshold": 0.85}
    },
    {
      "name": "click_image",
      "input": {"image": "login_button.png", "action": "left_click"},
      "retries": 2,
      "retry_delay": 0.5,
      "timeout": 5
    },
    {
      "name": "type",
      "input": {"text": "${username}"},
      "if": {"type": "variable", "name": "username", "op": "exists"}
    },
    {
      "name": "key",
      "input": {"text": "enter"},
      "after": 0.2,
      "on_error": "continue"
    }
  ]
}
```

Python:

```python
from automation import MacroEngine

engine = MacroEngine(computer, locator, variables={"username": "alice"})
engine.load_macro("form.json")
result = engine.execute()
if not result.ok:
    print(result.status, result.error)
```

---

## 14. CLI compatibility (`macro_runner.py`)

The CLI still supports:

```
python macro_runner.py MACRO.json [--speed F] [--fast] [--loop N] [--interval F]
    [--start-at N] [--verify] [--tolerance F] [--verify-timeout F]
    [--on-mismatch stop|warn] [--countdown N] [--dry-run]
```

`run_image_step(...)` and `anchor_diff(...)` remain available with their
original signatures. `run_image_step` now delegates to `MacroEngine` through a
small legacy adapter; `anchor_diff` is a pure image-difference helper.

---

## 15. Limitations

* A timed-out backend call may outlive the run.
* Coordinates assume the latest screenshot's coordinate space; the backend
  handles DPI/model scaling.
* Optional legacy actions (`hold_key`, mouse down/up, cursor position) need
  backend extensions; they are not part of `ComputerInterface`.
* Conditions are evaluated once per step, not continuously.
* Live desktop execution is NOT VERIFIED in this host session (capture is
  rejected); engine behaviour is verified with real port adapters and fixture
  images.
