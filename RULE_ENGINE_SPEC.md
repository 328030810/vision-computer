# Rule Engine Specification (Phase 4)

**Module:** `automation/rule_engine.py`
**Status:** Implemented and tested; live desktop execution NOT VERIFIED in this
host session
**Related:** `automation/conditions.py`, `automation/actions.py`,
`automation/errors.py`, `rule_runner.py`

---

## 1. Purpose

`RuleEngine` is a reactive, model-free loop: it captures the screen, evaluates
rules, and executes the first matching rule's actions. It replaces the direct
matcher/executor loop in `local_engine.py`/`rule_runner.py` with a port-based
engine.

Design constraints:

* only `core/`, `interfaces/` and automation-internal modules are imported;
* screen access through `ComputerInterface`, matching through
  `LocatorInterface`;
* no backend/locator implementation or AI SDK import;
* legacy rules JSON (`rules`, `stop_when`, `idle`, `screen`,
  `unknown_after`) remains readable;
* new: declarative conditions and pause/resume on captcha/verification.

---

## 2. Public API

```python
from automation import RuleEngine, RuleEngineError, Rule, build_rules

engine = RuleEngine(
    computer,                  # ComputerInterface (required)
    locator=None,              # LocatorInterface (required for image rules)
    base_dir=None,             # base for relative image paths
    poll=0.1,                  # seconds between cycles
    timeout=600.0,             # run duration limit
    max_actions=10000,         # maximum fired rules
    unknown_after=None,        # seconds before "unknown screen" handling
    on_unknown=None,           # callable(count) -> bool
    dry_run=False,             # evaluate but do not inject input
    pause_timeout=None,        # default pause timeout (None = wait forever)
    pause_detector=None,       # callable(PauseContext) -> truthy/str
    on_pause=None,             # callable(PauseEvent)
    on_pause_timeout="stop",   # stop | continue
    on_error="stop",           # action failure policy: stop | continue
    variables=None,
    sleep=time.sleep,
    clock=time.monotonic,
    logger=None,
    event_bus=None,
)
```

### 2.1 Loading rules

```python
ruleset = engine.load_rules("rules.json")                 # path
ruleset = engine.load_rules(data, base_dir="rules/dir")   # mapping
rule    = engine.add_rule({"name": "...", "image": "...", "actions": [...]})
```

`RuleSet` fields: `rules`, `stop`, `idle`, `recorded_size`, `goal`,
`unknown_after`, `base_dir`.

### 2.2 Running

```python
result = engine.run(
    rules=None,                 # RuleSet or list[Rule]; default: loaded set
    poll=None,
    timeout=None,
    max_actions=None,
    unknown_after=...,          # _UNSET sentinel = use engine/default
    on_unknown=...,             # _UNSET sentinel
    dry_run=None,
    cancel_event=None,          # Event/token
    should_stop=None,
    on_fire=None,               # callable(RuleExecution)
    log=None,                   # callable(str)
)
```

### 2.3 Single-rule helpers

```python
evaluation = engine.evaluate(rule, screenshot=None)
execution  = engine.fire(rule, evaluation=None, screenshot=None, dry_run=None)
```

### 2.4 Pause / resume

```python
engine.pause(reason="manual", timeout=30)   # non-blocking request
engine.is_paused                            # bool
engine.state                                # idle | running | paused | stopped
engine.pause_reason
engine.resume()                             # idempotent
```

`pause()` is intended for another thread (UI button, HTTP endpoint). The run
loop notices it at the next cycle and blocks until `resume()` or `timeout`.
Rule-triggered pauses block inside the current cycle.

---

## 3. Rule schema

Legacy image rule:

```json
{
  "name": "orange target",
  "image": "target.png",
  "threshold": 0.9,
  "region": [0, 0, 1920, 1080],
  "cooldown": 0.3,
  "max_times": 0,
  "after": 0.05,
  "actions": [{"name": "left_click", "at": "match"}]
}
```

Phase 4 condition rule:

```json
{
  "name": "submit button",
  "condition": {"type": "image", "image": "submit.png", "threshold": 0.85},
  "cooldown": 1.0,
  "max_times": 3,
  "after": 0.2,
  "pause_on": "captcha",
  "pause_timeout": 120,
  "on_pause_timeout": "stop",
  "actions": [
    {"name": "left_click", "at": "match"},
    {"name": "wait", "input": {"duration": 0.5}, "after": 0}
  ]
}
```

| Field | Default | Meaning |
|---|---|---|
| `name` | required (auto for stop/idle) | Rule label |
| `image` / `template` | — | Legacy image condition (presence) |
| `condition` / `when` | — | Declarative condition (alternative to `image`) |
| `threshold` | 0.85 | Image threshold (legacy form) |
| `region` | none | Recorded-space search region |
| `scale` | none | Explicit template scale |
| `actions` | required for normal rules | List of actions (`wait`/`screenshot`/`zoom`/`cursor_position` rejected) |
| `cooldown` | 1.0 | Minimum seconds between fires of this rule |
| `max_times` | 0 (unlimited) | Maximum fires; `once: true` = 1 |
| `after` | 0.3 | Delay after firing actions |
| `pause_on` | none | `"captcha"`, `"verification"`, or a custom label |
| `pause_for_verification` | false | Shorthand for `pause_on: "verification"` |
| `pause_timeout` | engine default | Max seconds to wait for resume |
| `on_pause_timeout` | `stop` | `stop` the run or `continue` without firing |
| `once` | false | One-shot rule |

Top-level fields:

| Field | Meaning |
|---|---|
| `rules` | list of rules (evaluated in order) |
| `stop_when` | stop condition (image/condition), no actions |
| `idle` | list of "normal waiting" conditions (suppresses unknown-screen alerts) |
| `screen` | recorded screenshot size `[w, h]` |
| `unknown_after` | seconds without a hit/idle before unknown handling |
| `goal` / `task` | description used by the CLI/assist prompt |

---

## 4. Conditions

The same condition system as the Macro Engine (`automation/conditions.py`):

```json
{"type": "image", "image": "ok.png", "present": true, "threshold": 0.85}
{"type": "variable", "name": "retries", "op": "<", "value": 3}
{"type": "all", "conditions": [...]}
{"type": "any", "conditions": [...]}
{"type": "not", "condition": {...}}
```

Image conditions resolve templates through the Locator port and return bbox,
centre, confidence, method, scale and screenshot version. When recorded/template
sizes are known, an explicit scale is passed (legacy single-scale behaviour).

Variable operators and interpolation rules are documented in
`MACRO_ENGINE_SPEC.md` §5.

---

## 5. Actions

Rule actions use the same historical names as macros:

* clicks (`left_click`, `right_click`, `middle_click`, `double_click`,
  `triple_click`), `left_click_drag`, `mouse_move`, `scroll`, `type`, `key`,
  `hold_key` (optional backend extension), `left_mouse_down/up` (optional),
  `left_mouse_up` (optional), `wait`.
* `screenshot`, `zoom`, `cursor_position` are rejected at load time (legacy
  rule-engine behaviour).

Each action may contain:

| Field | Meaning |
|---|---|
| `name` | action name |
| `input` | action arguments (scaled to current screenshot size) |
| `at` | `"match"` → override `coordinate` with the match centre |
| `offset` | `[dx, dy]` added to the match centre (scaled by the match scale) |
| `after` | seconds after this action (default 0.05) |

Coordinates are screenshot pixels. `scale_input` converts recorded coordinates
to the current screenshot size before `at: "match"` overrides the coordinate.

---

## 6. Loop flow

```
state = running
last_hit = now
while True:
    if cancelled -> cancelled
    if now - started > timeout -> timeout
    honour an external pause() request (block until resume/timeout)
    screenshot = computer.get_screenshot()
    cycles += 1

    if stop rule matches -> stopped

    for each rule (cooldown/max_times respected):
        condition = rule.evaluate(screenshot)
        if condition matches -> hit; break

    if hit:
        optional pause on captcha/verification (block until resume/timeout)
        execute actions (dry-run records but does not inject)
        rule.times += 1; fired += 1
        if fired >= max_actions -> max_actions
        continue

    if unknown_after enabled:
        if any idle rule matches -> last_hit = now
        elif now - last_hit >= unknown_after:
            if on_unknown is None -> unknown_screen
            else call on_unknown(n); False -> assist_limit
    sleep(poll)
```

`status` values: `stopped`, `timeout`, `max_actions`, `unknown_screen`,
`assist_limit`, `pause_timeout`, `cancelled`, `error`.

---

## 7. Pause on captcha / verification

### 7.1 Triggers

A pause happens when **either**:

1. the matched rule has `pause_on` set (`"captcha"`, `"verification"`, ...);
2. `pause_detector(PauseContext)` returns a truthy value (string → reason).

`PauseContext` contains `engine`, `rule`, `screenshot`, `match` (the condition
result) and `variables`. The detector is the intended integration point for a
custom captcha classifier; tests mock only this callable.

### 7.2 Behaviour

```
state = paused
emit automation.rule.paused
on_pause(PauseEvent)          # may call event.resume() or resume later
block until:
    engine.resume()/event.resume() -> state running, proceed to actions
    pause_timeout expires          -> PauseRecord.timed_out
    cancellation                   -> PauseRecord.cancelled
```

* `PauseEvent` exposes `engine`, `reason`, `rule`, `screenshot`, `match`,
  `timeout`, `requested_at`, `resume()` and `to_dict()`.
* `pause_timeout` comes from the rule, else the engine. `None` means wait
  indefinitely (manual intervention).
* On timeout, `on_pause_timeout` decides:
  * `stop` (default): run ends with `status="pause_timeout"`;
  * `continue`: the rule's actions are skipped, its cooldown is reset, and the
    loop continues.
* On cancellation during a pause, the run ends `cancelled` without actions.
* Every pause is recorded in `RuleEngineResult.pauses` and attached to the
  `RuleExecution` (`execution.pause`).

### 7.3 External pause

`engine.pause(...)` from another thread sets the paused state and stores the
request; the loop blocks at the next cycle. This is useful for a UI "pause"
button or an HTTP endpoint. `resume()` is idempotent.

---

## 8. Execution recording

`RuleExecution`:

```json
{
  "rule": "submit button",
  "index": 1,
  "status": "ok",                 // ok | failed | skipped | pause_timeout | cancelled | error
  "matched": true,
  "confidence": 0.997,
  "bbox": {"x": 420, "y": 300, "width": 100, "height": 55},
  "actions": [
    {"name": "left_click", "input": {"coordinate": [470, 327.5]},
     "ok": true, "output": "...", "error": null, "duration_ms": 12.1}
  ],
  "pause": {"reason": "captcha", "resumed": true, "timed_out": false,
            "duration_ms": 4210.2},
  "duration_ms": 4240.5,
  "dry_run": false
}
```

`RuleEngineResult`:

```json
{
  "status": "max_actions",
  "ok": true,
  "fired": 1,
  "elapsed": 1.2,
  "cycles": 3,
  "slowest_ms": 310,
  "unknowns": 0,
  "counts": {"submit button": 1},
  "errors": 0,
  "executions": [ ... ],
  "pauses": [ ... ]
}
```

`to_dict()` is JSON-serializable. `result["fired"]` / `result.get(...)` also
work for legacy-style callers.

---

## 9. Dry-run

`dry_run=True` still captures and evaluates conditions (so the CLI can print
which rules would fire), but:

* actions are recorded with `dry_run: true` and not dispatched;
* `fired` and per-rule counts still increase;
* no input is injected.

---

## 10. Unknown-screen handling

When `unknown_after` is set:

* any matching idle rule refreshes the last-hit time;
* after `unknown_after` seconds without a rule/idle hit:
  * no `on_unknown` → `status="unknown_screen"` (hand control back to caller);
  * `on_unknown(n)` returns `True` → continue (the callback handled it);
  * returns `False` → `status="assist_limit"`.

This preserves the legacy `rule_runner --ask-claude` flow and the
`computer_tools` `run_rules` handoff behaviour.

---

## 11. Error handling

| Error | Meaning |
|---|---|
| `RuleEngineError` (subclass of `core.errors.RuleError`) | invalid rules/engine state |
| `ConditionError` | condition build/evaluation failure |
| `ActionExecutionError` | action dispatch failure |
| `UnsupportedActionError` | action not expressible through the port |

* A condition evaluation error is recorded as an `error` execution and the loop
  continues (incrementing `errors`).
* An action failure stops the rule; `engine.on_error` decides whether the run
  stops (`error`) or continues.
* `on_unknown` exceptions end the run with `error`.

---

## 12. Example

```python
from automation import RuleEngine
from locator.image_locator import ImageLocator

engine = RuleEngine(
    computer,
    ImageLocator("templates"),
    base_dir="rules",
    poll=0.05,
    timeout=300,
    max_actions=100,
    unknown_after=10,
    on_unknown=lambda n: n <= 3,
    pause_detector=lambda ctx: "captcha" if looks_like_captcha(ctx.screenshot) else None,
    on_pause=lambda event: notifier.show("Captcha detected", event),
    pause_timeout=120,
)
engine.load_rules("rules.json")
result = engine.run(log=print)
print(result.status, result.fired, result.counts)
```

```json
{
  "goal": "accept the queue",
  "rules": [
    {
      "name": "accept",
      "image": "accept.png",
      "threshold": 0.9,
      "cooldown": 0.5,
      "actions": [{"name": "left_click", "at": "match"}]
    }
  ],
  "idle": [{"image": "loading.png", "threshold": 0.9}],
  "stop_when": {"image": "done.png", "threshold": 0.9},
  "unknown_after": 10
}
```

---

## 13. CLI compatibility (`rule_runner.py`)

The CLI still supports:

```
python rule_runner.py RULES.json [--poll F] [--timeout F] [--max-actions N]
    [--countdown N] [--dry-run] [--ask-claude] [--unknown-after F]
    [--max-assists N] [--assist-steps N] [--model M] [--confirm]
```

Behavioural change (intentional): the Anthropic SDK is imported lazily inside
`assist()`; local rule mode no longer requires `anthropic`. `--ask-claude`
still requires an API key and uses the legacy agent loop for the assist path.

Live CLI execution on this host stops at screen capture (BitBlt/ImageGrab are
rejected), which is the same Phase 2 environment limitation; it is reported as
NOT VERIFIED, not as a test failure.

---

## 14. Limitations

* Single-pointer semantics: one rule fires per cycle; there is no parallel
  action execution.
* The condition is evaluated on one screenshot; the action uses that
  screenshot's coordinate space (a backend may capture again internally).
* A pause with no timeout and no resume blocks forever by design.
* Captcha detection quality is the detector's responsibility; the engine only
  provides reliable pause/resume mechanics.
* Live desktop and real captcha flows are NOT VERIFIED in this environment.
