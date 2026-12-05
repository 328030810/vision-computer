# Module Dependency Graph — Vision Computer

**Audit date:** 2026-12-05
**Method:** import extraction from every Python file (`ast.Import` / `ast.ImportFrom`), then manual tracing of entry points and call sites. Deferred imports (inside functions) are marked separately.
**Baseline:** SHA-256 fingerprints in `PHASE_0_REPORT.md` §10.

---

## 1. Legend

- Solid arrow `A --> B`: top-level import at module load.
- Dotted arrow `A -.-> B`: deferred import inside a function (only loaded when that path runs).
- Double-bordered nodes: entry points that a user or client can invoke directly.
- External nodes are third-party packages or OS binaries.
- `computer_windows.py` is a **platform module** despite its name; it contains Windows, macOS, and Linux/X11 backends.

---

## 2. Mermaid graph

```mermaid
flowchart TD
    subgraph ENTRY["Entry points"]
        CS["computer_server.py<br/>MCP stdio / HTTP / CLI"]
        VA["vision_agent.py<br/>Anthropic agent CLI"]
        MR["macro_runner.py<br/>local replay CLI"]
        RR["rule_runner.py<br/>rule-mode CLI"]
        VM["vision_match.py<br/>library + pick/find CLI"]
        EX["examples/*.py<br/>4 provider examples"]
    end

    subgraph ORCH["Orchestration / tool layer"]
        CT["computer_tools.py<br/>18 tools, safety, templates,<br/>locator calls, rule bridge,<br/>provider serialization"]
        LE["local_engine.py<br/>Rule model + rule loop"]
    end

    subgraph CORE["Concrete core"]
        CC["computer_core.py<br/>Screen + Executor<br/>17 actions"]
    end

    subgraph PLATFORM["Platform / locator"]
        CW["computer_windows.py<br/>Windows / macOS / X11<br/>window backends"]
        VML["vision_match.py<br/>template matching<br/>(OpenCV / NumPy)"]
    end

    CL["computer_client.py<br/>stdlib HTTP client"]

    subgraph EXT["Third-party / system"]
        ANT["anthropic"]
        MSS["mss"]
        PAG["pyautogui"]
        PCP["pyperclip"]
        PIL["Pillow"]
        NP["numpy"]
        CV["opencv-python"]
        QT["Quartz (pyobjc)"]
        WM["wmctrl / xdotool"]
        OS["osascript"]
        MCP["mcp SDK (+ httpx2?)"]
        OAI["openai"]
        GEM["google-genai"]
    end

    CS --> CT

    CT --> CC
    CT --> CW
    CT --> LE
    CT --> VML
    CT -.-> PIL

    LE --> CC
    LE --> VML

    VA --> CC
    VA --> LE
    VA --> ANT

    MR --> CC
    MR --> LE
    MR --> VML
    MR --> VA

    RR --> LE
    RR --> VML
    RR --> VA
    RR --> ANT

    VML -.->|CLI only| CC
    VML --> PIL
    VML -.-> NP
    VML -.-> CV

    CW -.-> QT
    CW -.-> WM
    CW -.-> OS

    CC --> MSS
    CC --> PAG
    CC --> PCP
    CC --> PIL

    EX --> CL
    EX -.-> ANT
    EX -.-> OAI
    EX -.-> GEM
    EX -.-> MCP
```

### 2.1 Notes on the Mermaid graph

- `vision_match.py` is shown twice conceptually (`VML` in the platform/locator subgraph). It is the same file; the label emphasizes its two roles. Its import of `computer_core` happens only in the `pick`/`find` CLI handlers (`vision_match.py:165-166, 196`), so the library path is independent of the core.
- `examples/mcp_client.py` imports `mcp` at top level and `httpx2` lazily for HTTP mode; the other examples import their SDKs lazily in `__main__`.
- `computer_server.py` has **no edge to `anthropic`**, directly or transitively. This is verified by tracing `computer_server → computer_tools → {computer_core, computer_windows, local_engine, vision_match}`.
- `macro_runner.py → vision_agent.py` is an **unexpected edge**: it exists only to reuse `anchor_box`, and it drags in `anthropic`.
- `rule_runner.py → vision_agent.py` exists to reuse `agent_loop`, `Recorder`, `Screen`, `Executor`, `describe`, and `DEFAULT_MODEL`; some of those are re-exports from `computer_core` and `local_engine`.

---

## 3. Text adjacency list

```
computer_core.py
    external: mss, pyautogui, pyperclip, PIL; ctypes (Windows only)
    local: (none)

computer_windows.py
    external: ctypes/wintypes (Windows, deferred), Quartz (macOS, deferred),
              wmctrl/xdotool (Linux, subprocess), osascript (macOS, subprocess)
    local: (none)

vision_match.py
    external: PIL.Image; numpy (optional), cv2 (optional)
    local: computer_core.Screen (deferred, CLI only)

local_engine.py
    external: (none directly)
    local: vision_match, computer_core (Executor, Screen)

computer_tools.py
    external: PIL (deferred); pyautogui via computer_core
    local: vision_match, computer_core, computer_windows, local_engine

vision_agent.py
    external: anthropic
    local: computer_core, local_engine

macro_runner.py
    external: pyautogui, PIL
    local: vision_match, computer_core, local_engine, vision_agent

rule_runner.py
    external: anthropic, pyautogui
    local: vision_match, local_engine, vision_agent

computer_server.py
    external: (stdlib only)
    local: computer_tools

computer_client.py
    external: (stdlib only)
    local: (none)

examples/openai_agent.py
    external: openai (deferred in __main__)
    local: computer_client

examples/anthropic_agent.py
    external: anthropic (deferred in __main__)
    local: computer_client

examples/gemini_agent.py
    external: google-genai (deferred in __main__)
    local: computer_client

examples/mcp_client.py
    external: mcp (top level), httpx2 (deferred, HTTP mode)
    local: (none; launches computer_server.py by path)
```

---

## 4. Layer analysis: intended vs actual

### 4.1 Intended layering (from the target architecture)

```
┌─────────────────────────────────────────────────────────┐
│ Entry points: MCP / HTTP / CLI / agent CLIs / examples  │
├─────────────────────────────────────────────────────────┤
│ Application: tool service, rule engine, agent loop      │
├─────────────────────────────────────────────────────────┤
│ Domain: Computer port, Locator port, actions, results   │
├─────────────────────────────────────────────────────────┤
│ Adapters: PyAutoGUI desktop, Windows/macOS/X11 windows, │
│           template matcher, Anthropic/OpenAI/Gemini,    │
│           MCP transport                                 │
└─────────────────────────────────────────────────────────┘
```

### 4.2 Actual layering (observed)

```
computer_server ──► computer_tools ──┬──► computer_core ──► mss/pyautogui/pyperclip/PIL
                                     ├──► computer_windows ──► ctypes/Quartz/wmctrl
                                     ├──► local_engine ──► vision_match, computer_core
                                     └──► vision_match ──► PIL/numpy/cv2

vision_agent ──► anthropic, computer_core, local_engine
macro_runner ──► vision_agent, computer_core, local_engine, vision_match
rule_runner  ──► anthropic, vision_agent, local_engine, vision_match
```

### 4.3 Layering violations

| # | Violation | Evidence | Target fix |
|---|---|---|---|
| L-1 | Tool layer depends on platform layer | `computer_tools.py:29,164-168,254-309` | Inject a `WindowService` port |
| L-2 | Tool layer depends on the locator implementation | `computer_tools.py:27,601-649` | Inject a `Locator` port |
| L-3 | Tool layer depends on the rule engine | `computer_tools.py:30,671-707` | Inject a `RuleService` port or move `run_rules` to an application service |
| L-4 | "Core" depends on desktop libraries | `computer_core.py:22-39,133-137,258-391` | Move to `adapters/desktop/pyautogui.py`; core owns only types/geometry |
| L-5 | Rule engine depends on a concrete action set | `local_engine.py:80,102-113` | Inject an `ActionRegistry`/`Computer` port |
| L-6 | Local CLI depends on the AI agent module | `macro_runner.py:28`; `rule_runner.py:32` | Move `anchor_box`/`Recorder` to neutral modules; lazy-load agent adapter |
| L-7 | Server depends on the concrete tool façade | `computer_server.py:41,108-138` | Define a `ToolService` protocol; inject it into `McpCore` |
| L-8 | Provider formats in the tool layer | `computer_tools.py:714-836` | Move to `adapters/providers/*` |

### 4.4 Import cycles

**None detected.** The local-module adjacency graph is acyclic.

The closest case is `vision_match ↔ computer_core`: `vision_match` imports `computer_core.Screen` inside its CLI functions, while `computer_core` does not import `vision_match`. Because the import is deferred, no cycle exists even at runtime.

`computer_tools` sits at the top of the local dependency DAG and is the only module that imports all four of `computer_core`, `computer_windows`, `local_engine`, and `vision_match`.

---

## 5. Entry-point call graphs

### 5.1 `computer_server.py`

```
main (592)
├── build_tools (575)
│   └── ComputerTools.__init__ (computer_tools.py:140)
│       ├── Screen (computer_core.py:90)
│       ├── Executor ×2 (computer_core.py:222)
│       ├── get_backend → WindowManager (computer_windows.py:235,251)
│       └── _build_specs (computer_tools.py:374)
├── --list-tools → to_provider_tools (computer_tools.py:770)
├── --call → ComputerTools.call (computer_tools.py:200)
│   └── t_<tool> → Executor.run / vision_match / run_rule_loop
├── --http → make_http_server (531)
│   └── ThreadingHTTPServer → App.check_request → McpCore.handle / do_GET / do_POST
└── default → serve_stdio (234) → McpCore.handle
```

### 5.2 `vision_agent.py`

```
main (247)
├── Screen, Executor (computer_core)
├── Recorder (optional)
├── anthropic.Anthropic
└── agent_loop (216)
    ├── client.messages.create
    ├── run_calls (163)
    │   ├── Executor.run (computer_core)
    │   └── Recorder.add
    └── mark_cache / add_user_text
```

### 5.3 `macro_runner.py`

```
main (97)
├── Screen, Executor (computer_core)
├── run_image_step (46)
│   ├── vision_match.load_template / wait_for_image
│   └── Executor.run
├── anchor_diff (85)
│   └── vision_agent.anchor_box  ← imports anthropic
└── scale_input / describe (local_engine)
```

### 5.4 `rule_runner.py`

```
main (63)
├── Screen, Executor (via vision_agent re-export)
├── build_rules / run_rule_loop (local_engine)
│   ├── Rule.match → vision_match.match_template
│   └── fire → Executor.run
└── on_unknown → assist (41)
    ├── anthropic.Anthropic
    └── vision_agent.agent_loop
```

### 5.5 `vision_match.py` CLI

```
main (224)
├── pick → Screen (computer_core, deferred), pyautogui
└── find → Screen (computer_core, deferred), match_template
```

---

## 6. Import-time side effects (dependency-relevant)

| Module | Side effect | Lines |
|---|---|---|
| `computer_core.py` | Sets Windows DPI awareness via `ctypes.windll` | 22-31 |
| `computer_core.py` | `sys.exit` if `mss`/`pyautogui`/`pyperclip`/PIL missing | 33-39 |
| `computer_tools.py` | Sets `pyautogui.FAILSAFE = True`, `pyautogui.PAUSE = 0.0` in constructor | 173-174 |
| `vision_agent.py` | `sys.exit` if `anthropic` missing | 37-40 |
| `vision_agent.py` | Re-exports core names, hiding the real dependency | 43-46 |
| `rule_runner.py` | `sys.exit` if `anthropic` or `pyautogui` missing | 34-38 |
| `macro_runner.py` | `sys.exit` if `pyautogui`/PIL missing | 30-34 |
| `computer_windows.py` | Backend import (`ctypes`/`Quartz`) deferred to constructor; failures caught by `get_backend` | 55-56, 167, 235-244 |
| `vision_match.py` | NumPy/OpenCV optional; Pillow required | 24-33 |
| `examples/mcp_client.py` | `mcp` imported at module load; no guard | 18-19 |

**Implication for tests and new platforms:** importing `computer_core` requires a desktop-capable environment and four third-party packages. A domain core intended for Android/Wayland cannot share that module as-is.

---

## 7. Graph metrics

| Metric | Value |
|---|---:|
| Local modules (production) | 10 |
| Local edges (top-level) | 17 |
| Local edges (deferred) | 1 (`vision_match → computer_core`; two CLI call sites) |
| Modules with no local imports | 3 (`computer_core`, `computer_windows`, `computer_client`) |
| Modules imported by ≥3 local modules | `computer_core` (5: tools, engine, agent, macro, match-CLI deferred), `vision_match` (4: tools, engine, macro, rule), `local_engine` (4: tools, agent, macro, rule) |
| Maximum local dependency depth | 4 (`computer_server → computer_tools → local_engine → vision_match → PIL`) |
| Import cycles | 0 |
| Platform modules imported by non-entry layer | 1 (`computer_windows` by `computer_tools`) |

---

## 8. Target graph after migration (proposal)

This is the graph the migration plan aims for; it is **not** the current state.

```mermaid
flowchart TD
    subgraph ENTRY["Entry / transports"]
        CS["server: MCP / HTTP / CLI"]
        AG["agent CLIs"]
        LOCAL["macro / rule CLIs"]
    end
    subgraph APP["Application services"]
        TS["ToolService"]
        RE["RuleEngine"]
        REC["Recorder / anchors"]
    end
    subgraph DOMAIN["Domain (stdlib only)"]
        CP["Computer port"]
        LP["Locator port"]
        TP["ToolSpec / ToolResult / Action types"]
        GE["geometry / coordinate mapping"]
    end
    subgraph ADAPTERS["Adapters"]
        DESK["PyAutoGUI desktop<br/>Windows / macOS / X11"]
        WIN["Window backends"]
        TPL["TemplateLocator<br/>OpenCV / NumPy"]
        ANTH["Anthropic agent adapter"]
        OAI["OpenAI adapter"]
        GEM["Gemini adapter"]
        MCPT["MCP transport adapter"]
    end
    CS --> TS
    AG --> ANTH
    LOCAL --> RE
    TS --> CP
    TS --> LP
    RE --> CP
    RE --> LP
    DESK -.implements.-> CP
    WIN -.implements.-> CP
    TPL -.implements.-> LP
    ANTH --> TS
    OAI --> TS
    GEM --> TS
    MCPT --> TS
```

**Rule:** arrows point inward to the domain. No domain module imports an adapter, an AI SDK, or an MCP SDK.
