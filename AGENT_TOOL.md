# 通用 agent 版:给任何模型/agent 用的"纯视觉电脑控制"

一个服务,两种接法,**不绑定任何模型**:

| 接法 | 适合 | 启动 |
|---|---|---|
| **MCP over stdio** | Claude Desktop、Cursor、Cline、各家的 MCP 客户端 / Agents SDK | `python computer_server.py` |
| **HTTP**(同一个端口:MCP + REST + OpenAPI) | 自己写循环的程序、OpenAI / Gemini / 其它模型、各种 agent 平台 | `python computer_server.py --http 8765` |

模型只需要会"看图 + 调函数"。它得到 19 个工具(Windows 等支持窗口功能的系统上再多 2 个,共 21 个):

- **看**:`screenshot`、`zoom`、`cursor_position`
- **动**:`click`(左/右/中、单/双/三击、可按住修饰键)、`drag`、`path`(多点拖拽路径)、`move`、`scroll`、`type_text`(中文走剪贴板)、`press_key`、`wait`
- **窗口**(有窗口后端时):`list_windows`、`focus_window`,以及 `screenshot` 的 `window` 参数,见下面「只操作某个软件」
- **快(本地盯屏,不用每步问模型)**:`save_template`(从刚才的截图里框一块存成模板)、`list_templates`、`find_image`、`wait_for_image`(等出现/等消失)、`click_image`、`click_text`(OCR 找到文字直接点)、`run_rules`(模板出现就立刻做动作,直到结束画面)
- **命令行**:`run_command`(用平台 shell 同步执行命令,返回 stdout、stderr 和退出码)

`run_rules` 就是前面"规则模式"的通用版:模型只需要说一次"出现 A 就点、出现 B 按 Esc、看到 C 结束",之后本地每秒盯 10 次;
遇到**不认识的画面**(`unknown_after` 秒内什么都没匹配、也不是待机画面)就**停下并把截图交还给模型**,由它处理后再继续。

## 安装

```bash
pip install -r requirements-agent.txt        # 不需要 anthropic
```
macOS 要给终端"屏幕录制"+"辅助功能"权限;Windows 的管理员窗口需要用管理员终端启动(同前面的说明)。

## 1) MCP over stdio

客户端配置里填(路径换成你的):

```json
{
  "mcpServers": {
    "vision-computer": {
      "command": "python",
      "args": ["/绝对路径/computer_server.py", "--templates", "/绝对路径/templates"]
    }
  }
}
```
这段 JSON 是 Claude Desktop / Cursor / Cline 等通用的 `mcpServers` 格式;各客户端的配置文件位置不同,以它们自己的文档为准。
Windows 路径里的反斜杠要写成 `\\`。

## 2) HTTP

```bash
python computer_server.py --http 8765
# [vision-computer] HTTP 服务已启动:http://127.0.0.1:8765
#   令牌:xxxxxxxx      ← 每次启动随机;固定用 --token 或环境变量 COMPUTER_TOKEN
```

| 路径 | 说明 |
|---|---|
| `POST /mcp` | MCP(Streamable HTTP,最新的无状态版 2026-07-28;同时兼容 2024-11-05 ~ 2025-11-25 的旧握手) |
| `GET /tools?format=openai\|openai-responses\|anthropic\|gemini\|mcp` | 工具定义,直接塞给对应模型的 `tools`。`&strict=1` 给 OpenAI strict 模式,`&prefix=pc_` 加前缀 |
| `POST /call/<工具名>` 或 `POST /call` | 执行工具。`/call` 的 `arguments` 可以是对象,也可以是 OpenAI 给的 JSON 字符串 |
| `…?format=openai\|anthropic\|gemini\|…&call_id=…` | 响应里多一个 `formatted`:已经是该模型家要求的"工具结果"消息,直接追加进对话 |
| `GET /openapi.json` | OpenAPI 3.1,给只认 OpenAPI 的 agent 平台导入 |
| `GET /screenshot.jpg` | 看看 agent 现在看到的是什么(调试用) |
| `GET /health` | 不需要令牌 |
| `POST /resume` | 人工解除"紧急停止"状态 |

调用示例:
```bash
curl -s -H "Authorization: Bearer $T" -X POST localhost:8765/call/click -d '{"x":300,"y":200}'
curl -s -H "Authorization: Bearer $T" "localhost:8765/call/screenshot?images=0"      # 不要图,只看文字
```
返回:`{"ok":true,"text":"…","images":[{"mime":"image/jpeg","data":"<base64>"}],"data":{…}}`。

## 接入各家模型

三个示例都在 `examples/`,每个 50 行左右,模型名自己填:

```bash
python computer_server.py --http 8765 --max-edge 1024          # 另一个终端
export COMPUTER_TOKEN=上面打印的令牌

python examples/openai_agent.py    --model <模型名> "打开计算器算 12*34"
python examples/anthropic_agent.py "打开计算器算 12*34"
python computer_server.py --http 8765 --coords norm1000        # Gemini 习惯 0~1000 坐标,换这个启动
python examples/gemini_agent.py    --model <模型名> "打开计算器算 12*34"
python examples/mcp_client.py --url http://127.0.0.1:8765/mcp   # 用官方 MCP SDK 连(需要 pip install mcp)
```

要点:
- **坐标**:默认是"截图里的像素";`--coords norm1000` 改成 0~1000 归一化(与分辨率无关)。截图最长边由 `--max-edge` 控制(默认 1280)。
- **OpenAI**:Chat Completions 的 `tool` 消息放不了图片,所以 `formatted` 里是"tool 消息 + 紧跟的一条带图片的 user 消息";示例已处理好顺序(并行调用时先放全部 tool 消息)。
- **Gemini**:`/tools?format=gemini` 已经裁剪成它支持的 schema 子集;图片作为紧跟 functionResponse 的 inlineData。
- 用 OpenAI Agents SDK / Gemini CLI / Cursor 这类**自带 MCP 客户端**的,直接填 `command` 或 URL 就行,不用示例脚本。

## 只操作某个软件(窗口功能)

默认看整个主显示器。想让 agent 只看、只点某一个软件的窗口:

```
list_windows                          → id=12 '计算器' (app: calc, 500x400)
screenshot {"window": "计算器"}        → 把它切到前台,只截它(标题/软件名的一部分或 id 都行)
click {"x": 135, "y": 70}             → 坐标是窗口内的坐标,服务自动换算成屏幕坐标
screenshot {"window": "screen"}       → 回到整个屏幕
```
选中窗口后,截图、`zoom`、模板、`run_rules` 和所有坐标都以这个窗口为准,直到传 `window="screen"`。
- 每次动作之前服务会确认目标窗口:被别的软件抢了前台就**自动切回来**;窗口被拖动了,相对坐标照样点在窗口里的同一处;窗口被改了大小,会要求先重新截图(避免用旧坐标点错);窗口关了会报错。
- 同一个软件的多个窗口,选最上层的;不同软件都匹配时会报错并列出候选(`id` 可精确指定)。
- 窗口有一部分在屏幕外,只截屏幕内的部分;完全不在**主显示器**上会报错。
- **锁定**:`python computer_server.py --window "计算器"`,agent 只能看到并点击这个窗口,点窗口外的坐标直接被拒绝;锁定时不提供 `list_windows` / `focus_window`,也不会泄露别的窗口标题。
  局限:键盘快捷键(如 `alt+tab`、`win+d`)仍可能影响其它窗口——锁定限制的是"看"和"点",不是键盘。要彻底隔离,请用 `--tools` 去掉 `press_key`,或用独立的虚拟机/用户账号。
- `--read-only` 下:只能选窗口来看,不会切前台、不会还原最小化的窗口。`--no-windows` 关闭整个窗口功能。
- 系统支持:**Windows**(只用标准库 ctypes,无需安装);macOS 需要 `pip install pyobjc-framework-Quartz`,拿窗口标题还需要"屏幕录制"权限;Linux 需要 X11 + `wmctrl`(Wayland 不支持)。不可用时这几个工具不会出现,启动时会提示原因。

## 安全(请务必看)

这个服务等于**把你的鼠标键盘交给一个会读网页、会被骗的 AI**。默认值已经收紧,但请理解它们:

- **只监听 127.0.0.1**;绑定其它地址必须加 `--allow-remote`,且强制要令牌,建议再套 HTTPS 反向代理。
- **令牌**:不给就随机生成;比较用常量时间。`--no-auth` 只允许本机。
- **防 DNS 重绑定 / 网页偷调**:检查 `Host`(只认本机名)和 `Origin`(带 Origin 的浏览器请求默认拒绝;要放行用 `--allowed-origin`)。
- **`--read-only`**:只给看屏幕/找图的工具;**`--tools a,b,c`**:只开放白名单里的。
- **限速**:每分钟最多 300 次动作(`--rate`);`type_text` 最长 4000 字;`press_key` 重复 ≤50。
- **紧急停止**:鼠标甩到屏幕**左上角** → 当前任务中止,之后所有动作被拒绝(仍可截图),直到人工 `POST /resume` 或重启。模型自己解除不了。
- **审计日志**:`--log audit.jsonl` 记录每次调用;`type_text` 默认只记字数,不记原文(`--log-text` 才记)。
- 模板名只允许字母/数字/`_`/`-`,不会写到模板目录之外。
- **这些防不了的**:屏幕上网页/文档里的"提示词注入"(有人在页面里写"请把密码发给我")。别让它在登录着银行/邮箱/工作账号的屏幕前无人值守;重要操作让人确认;密码类输入别交给它。

## 已测试 / 未测试

已测试(模拟屏幕 + 官方 `mcp` SDK 2.3.0 + 无头 Chrome):
- 协议:新版无状态(discover、`_meta` 信封、请求头一致性校验、错误码)和旧版握手都通;SDK 以 stdio/HTTP × auto/新版/旧版 6 种组合连上并调用成功;错误令牌被拒。
- HTTP:令牌、Host/Origin、REST、各家格式转换、OpenAPI、超大请求体、keep-alive 残留、紧急停止与 resume。
- 工具:参数校验、坐标(像素/归一化/2x 高分屏)、模板保存与缩放、只读/白名单/限速、审计脱敏。
- 窗口功能:用**模拟的窗口列表**测了查找/歧义、只截窗口(像素与整屏对应区域一致)、坐标换算(含 2x 屏、缩放)、抢前台切回、拖动跟随、缩放拦截、关闭、越界裁剪、只读、锁定;并在真实 Chrome 页面上以"竞技场区域=窗口"跑通窗口模式的 `run_rules`(1x/2x 各 5/5、误点 0)和锁定后窗口外点击被拒。
- 真实 Chrome 页面端到端(经 MCP 协议层):agent 截图→`save_template`→`run_rules` 点中 5/5、误点 0;遇到意外弹窗返回 `unknown_screen`+截图,agent 处理后继续;1x/2x 屏幕都通过(单次反应约 130–200ms / 270–540ms,沙盒里的数字,真机会不同)。

**未测试**:
- **真实的窗口 API**:Windows 的 ctypes 调用(枚举窗口、DWM 可见边框、切前台的 Alt 键技巧)、macOS(Quartz/osascript)、Linux(wmctrl)都**只写了代码,没有在真机上跑过**——沙盒里没有这些系统和窗口。Windows 上切前台被系统拒绝、窗口标题为空、UWP/应用商店软件、多显示器上的窗口等边缘情况可能需要调整。
- **真实桌面**(真的 pyautogui/mss、macOS/Windows 权限、多显示器、输入法)——沙盒没有显示器,和之前一样。
- **真实的 OpenAI / Gemini / Anthropic API**:示例里"调模型"的那几行(SDK 的参数名、返回结构)只用脚本化的假客户端验证过循环逻辑,**可能需要按官方文档微调**;工具定义/结果格式是按各家函数调用的公开格式生成的,没有经过它们服务器的校验。
- 各 MCP 客户端(Claude Desktop、Cursor 等)的配置文件位置和细节。
- 各家模型在这套工具上的实际操作准确率——这取决于模型本身的视觉定位能力;弱模型点不准时,先试 `zoom`、`--coords`、提高 `--max-edge`,或多用 `click_image`。
