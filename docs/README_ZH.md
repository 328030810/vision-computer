# 纯视觉控制电脑(中文历史文档)

> **说明:** 本文是 0.1.0 之前的中文使用说明,保留作参考。新的安装方式、API
> 和平台状态以 [`../README.md`](../README.md)、[`USER_GUIDE.md`](USER_GUIDE.md)
> 和 [`API_REFERENCE.md`](API_REFERENCE.md) 为准。主要变化:`pip install
> vision-computer`、统一的 `vision-computer` 命令行、以及明确的平台验证状态。

只靠"看屏幕"操作电脑:截图 → Claude 看图决定下一步 → 模拟真实鼠标键盘 → 再截图验证,循环到任务完成。
不读网页 DOM、不读无障碍树,纯像素,所以任何软件(浏览器、微信、Office、游戏启动器……)都能操作。

## 安装

macOS / Linux 需要 Python 3.9+;**Windows 需要 Python 3.12 或更新版本**(截图组件是 Rust 编写的,按 Python 3.12+ 构建,源码在 `rust-screenshot/`)。在你自己的电脑上运行(它要控制的是你这台电脑的屏幕)。

Windows 上先构建截图组件,再一条命令同时安装两者:

```powershell
powershell -ExecutionPolicy Bypass -File build_windows.ps1
pip install vision-computer --find-links dist
```

```bash
pip install -r requirements.txt
pip install -U anthropic      # 务必是较新版本,旧版 SDK 不认新的电脑控制工具
```

设置 API Key(在 console.anthropic.com 获取):

```bash
# macOS / Linux
export ANTHROPIC_API_KEY=sk-ant-xxxx
# Windows PowerShell
$env:ANTHROPIC_API_KEY="sk-ant-xxxx"
```

## 使用

```bash
python vision_agent.py "打开计算器,算一下 123*456"
python vision_agent.py "打开记事本,输入一段自我介绍,保存到桌面,文件名叫 intro"
python vision_agent.py                      # 不带参数则运行后询问任务
```

常用选项:

| 选项 | 作用 |
| --- | --- |
| `--confirm` | 每个会改变电脑状态的动作执行前先问你(y/n/q),新手建议先开 |
| `--dry-run` | 只看不动,鼠标键盘动作只打印不执行,用来预演 |
| `--model claude-opus-5-5` | 换更强的模型(复杂任务);`claude-haiku-5-5` 更快更便宜 |
| `--max-steps 100` | 最多交互轮数,默认 50 |
| `--max-edge 1600` | 截图最长边像素,默认 1280;小字多可调大(更贵) |
| `--save-shots shots` | 把每张截图存下来,方便回看出了什么问题 |
| `--record macros/demo.json` | 把成功执行的动作录成脚本,之后可本地回放(见下一节) |

任务做完或模型有问题要问你时,会停下来等你输入;直接回车退出。

## 录制 → 本地回放(快、省钱、不联网)

让 Claude 先"摸索着做一遍"并录下来,之后每次直接由本地程序执行,**不再调用 API**,速度只受本地鼠标键盘限制。适合固定流程、要重复很多次的任务。

```bash
# 1) 让 Claude 做一遍,同时录制(第一次建议加 --confirm 盯着点)
python vision_agent.py "打开记事本,输入今日日报模板" --record macros/daily.json

# 2) 之后每次都在本地回放,不花 API 费用
python macro_runner.py macros/daily.json                    # 按录制节奏回放
python macro_runner.py macros/daily.json --fast --speed 4   # 加速:去掉移动动画,等待缩到 1/4
python macro_runner.py macros/daily.json --loop 20          # 循环 20 次
python macro_runner.py macros/daily.json --verify           # 点击前比对屏幕,不一致就停下
python macro_runner.py macros/daily.json --dry-run          # 只列步骤,不执行
```

`macro_runner.py` 常用选项:`--speed`(等待加速倍数)、`--fast`(去掉鼠标动画和打字间隔)、`--loop`/`--interval`(循环次数/间隔)、`--start-at N`(从第 N 步开始)、`--verify`(见下)、`--tolerance`(校验容差,默认 25,越大越宽松)、`--on-mismatch warn`(画面不一致只警告不停)。

**`--verify` 是干什么的**:录制时,每次点击前如果屏幕还是 Claude 刚看过的那一帧,会把点击位置周围的小图存到 `xxx_assets/` 文件夹。回放加 `--verify` 后,点之前先比对;窗口挪了位置、页面还没加载完或界面变了,就停下来,而不是盲目乱点。(同一批动作里紧跟在别的动作后面的点击,没有可靠的参照图,不会校验。)

**速度的真实预期**:加上 `--fast` 后每一步大约是几十毫秒级,足够应付"固定流程"和"批量重复";但它是**按固定顺序盲放**,不会根据画面实时反应,所以做不了"看到什么就立刻点什么"的毫秒级反应类任务(游戏、抢购抢答等)。

**脚本的局限**:
- 靠坐标回放,窗口位置、界面布局、分辨率比例变了就可能点偏(分辨率比例相同时会自动按比例换算)。尽量把软件窗口放在录制时的位置。
- 录制的 `after` 默认每步等 0.5 秒;如果某步之后软件要加载很久,在那一步后面手动加 `wait` 步骤,或调大 `after`。
- 脚本里的输入文本是**明文**,别录入密码;分享脚本前先检查。

### 脚本格式(可以手写或让 Claude 帮你写)

```json
{
  "version": 1,
  "task": "打开记事本并输入问候",
  "screen": [1280, 800],
  "steps": [
    {"name": "key", "input": {"text": "super"}, "after": 1.0},
    {"name": "type", "input": {"text": "notepad"}, "after": 0.8},
    {"name": "key", "input": {"text": "Return"}, "after": 1.5},
    {"name": "type", "input": {"text": "你好,这是自动输入的"}, "after": 0.3},
    {"name": "key", "input": {"text": "ctrl+s"}, "after": 1.0}
  ]
}
```

- `name` 是动作名(`left_click`、`double_click`、`type`、`key`、`scroll`、`wait`、`left_click_drag` 等),`input` 是参数,和 Claude 的电脑控制工具一致;`after` 是该步之后等待的秒数。
- 点击坐标是"截图坐标",`screen` 是对应的截图尺寸;不写 `screen` 就按当前屏幕处理。
- **手写脚本优先用键盘动作**(快捷键、打字),它们和分辨率、窗口位置无关,最稳;鼠标点击用坐标,最容易失效。

## 进阶:按画面行动(等画面 / 规则模式 / 叫 Claude 兜底)

按坐标盲放容易点偏、也不会等待。这一节让本地程序**看着屏幕行动**:仍然不调用 API,只有你主动开启"兜底"时才会叫 Claude。

| 文件 | 作用 |
| --- | --- |
| `vision_match.py` | 本地图像匹配。命令行:`pick` 截模板图、`find` 试匹配并调阈值 |
| `macro_runner.py` | 第一步:回放脚本里新增 `wait_for` / `wait_gone` / `click_image` 三个"看画面"的步骤 |
| `rule_runner.py` | 第二步:规则模式——本地高速盯屏,看到什么做什么;可选"不认识的画面叫 Claude" |
| `demo/` | 测试用网页和示例脚本/规则(见下面"5 分钟演示") |

### 先准备"模板图"(要找的那块小图)

- 用 `--record` 录制时,点击处的小图会自动存成模板(`xxx_assets/` 文件夹)。
- 也可以手动截:`python vision_match.py pick demo/ok.png`,按提示依次把鼠标放在目标的**左上角**、**右下角**(每个角有倒计时,默认 4 秒,可用 `--wait 6` 加长)。
- `python vision_match.py find demo/ok.png --watch 10`:实时打印当前屏幕里的相似度,用来定阈值。通常 0.85~0.95,界面有渐变/动画时调低一点。
- 模板要有明显的图案、文字或边缘,**纯色块匹配不了**;太小(小于约 30×30)也容易误匹配。
- 模板里记着截图时的屏幕尺寸,同一块屏幕换分辨率会自动缩放。**换到屏幕比例不同的电脑、改了浏览器缩放或系统字体,模板就失效了,需要重新截。**

### 第一步:回放脚本里的"看画面"步骤

| 步骤 | 作用 | `input` 字段 |
| --- | --- | --- |
| `wait_for` | 等这张小图**出现**再继续 | `image`(必填,相对脚本所在目录)、`timeout`(默认 10 秒)、`threshold`(默认 0.85)、`region`(只在 `[x0,y0,x1,y1]` 找)、`on_timeout`(`stop` 默认 / `skip`) |
| `wait_gone` | 等这张小图**消失**再继续 | 同上 |
| `click_image` | 等它出现,然后**点它**(不依赖固定坐标) | 同上,另有 `action`(默认 `left_click`,可选 `double_click` 等)、`offset`(`[dx,dy]`,相对匹配中心)、`text`(修饰键,如 `"shift"`) |

```json
{ "name": "click_image", "input": { "image": "ok.png", "timeout": 10 }, "after": 0.2 }
```

超时默认**停下并报错**,不会盲目继续。

### 第二步:规则模式

规则文件(JSON):

```json
{
  "goal": "给 Claude 看的目标说明(叫它帮忙时会用到)",
  "rules": [
    { "name": "确认按钮", "image": "ok.png", "threshold": 0.9, "cooldown": 1.0, "after": 0.3,
      "actions": [ { "name": "left_click", "at": "match" } ] },
    { "name": "关闭提示", "image": "tip.png",
      "actions": [ { "name": "key", "input": { "text": "Escape" } } ] }
  ],
  "idle":      [ { "image": "waiting_marker.png", "threshold": 0.9 } ],
  "stop_when": { "image": "done.png", "threshold": 0.9 },
  "unknown_after": 10
}
```

- **rules**:画面里出现 `image` 就执行 `actions`(动作格式同脚本)。`"at": "match"` 表示点**匹配到的位置**,可加 `offset`。`cooldown` 是同一规则两次触发的最短间隔(防连点),`max_times` 限制总次数(0=不限),按列表顺序,先命中的先执行。
- **stop_when**:看到这张图就结束。
- **idle(待机画面)**:正常等待时屏幕上**一定有**的标志(比如应用的标题栏、"等待中"的图标)。认得它就不算"不认识的画面"。
- **unknown_after**:多少秒既没规则命中、也认不出任何待机画面,才算"不认识的画面"。

```bash
python rule_runner.py rules.json --dry-run            # 先预演:只打印会触发哪条规则,不真的点
python rule_runner.py rules.json                      # 开始盯屏(默认最长 600 秒,--timeout 调整)
python rule_runner.py rules.json --ask-claude         # 开启"不认识的画面叫 Claude"(有 API 费用)
```

| 选项 | 作用 |
| --- | --- |
| `--poll 0.05` | 两次检查之间的间隔(秒),默认 0.1 |
| `--timeout 300` | 最长运行秒数 |
| `--max-actions N` | 最多触发多少次规则,默认 10000 |
| `--ask-claude` | 长时间认不出画面时叫 Claude 处理,**默认关闭** |
| `--unknown-after 8` | 覆盖规则文件里的 `unknown_after` |
| `--max-assists 3` | 最多叫 Claude 几次,默认 3(费用保护) |
| `--assist-steps 8` | 每次叫 Claude 最多让它操作几轮,默认 8 |
| `--confirm` | Claude 处理意外时,每个动作执行前先问你 |

叫 Claude 时,它做的动作会录到 `规则文件名_assistN.json`,方便你查看,也可以拿来补规则。**不配 `idle` 就开 `--ask-claude` 时,正常的等待也可能被当成"不认识的画面"而白白叫 Claude**(程序启动时会提醒)。

### 5 分钟演示(用 `demo/test_page.html`)

这个网页会让橙色圆形目标随机出现在随机位置,点中 5 个后出现绿色完成标志,并统计**反应时间**。注意:截图是全屏的,**终端和浏览器要并排摆放,别互相遮住**;浏览器缩放保持 100%。

1. 浏览器打开 `demo/test_page.html?mode=pick`(截模板模式:目标、完成标志、中间的灰色准星都静止显示)。
2. 截三张模板,每条命令执行后立刻把鼠标放到对应图形的两个角:
   ```bash
   python vision_match.py pick demo/target.png --wait 6    # 橙色圆形
   python vision_match.py pick demo/done.png --wait 6      # 绿色完成标志
   python vision_match.py pick demo/idle.png --wait 6      # 中间的灰色准星
   python vision_match.py find demo/target.png --watch 5   # 相似度应在 0.9 以上
   ```
3. 取消页面上的「截模板模式」,点「开始测试」。
4. **测第一步**:`python macro_runner.py demo/macro_demo.json --fast`
   (重置后再点「开始测试」,再跑第二步)
5. **测第二步**:`python rule_runner.py demo/rules_demo.json`,看页面上的"平均反应"。
6. **测"叫 Claude 兜底"**:勾选「测试意外弹窗」→「开始测试」→
   `python rule_runner.py demo/rules_demo.json --ask-claude`。
   第 3 个目标之前会弹出本地不认识的弹窗,约 3 秒后叫 Claude 关掉它,之后本地继续完成。(会产生少量 API 费用)

### 实测情况与局限

- 我用真实的 Chrome 渲染演示页做过端到端测试:截图取自浏览器画面、点击回送到网页,结果 5/5 命中、0 误点,单次反应约 90~190 毫秒(屏幕分辨率翻倍时约 190~450 毫秒)。**没有在真实桌面上测过系统级的截屏和点击**,你的实际速度取决于电脑的截屏和匹配耗时:`--poll` 调小、给规则加 `region` 缩小搜索范围会更快;装了 OpenCV 比纯 numpy 兜底快得多。
- 它仍然是"模板匹配":只认**长得一样**的画面,对没见过的画面没有判断力;按钮换了颜色/文字/大小、浏览器缩放变了,都可能匹配不上。
- 游戏等有反作弊的场景不建议使用,可能导致封号。

## 通用 agent 版(MCP / HTTP,任意模型)

想让 OpenAI、Gemini 或任何会调用函数的 agent 来用?不用 Claude 也行:`python computer_server.py`(MCP)或 `python computer_server.py --http 8765`(MCP + REST)。
16 个与模型无关的工具(截图、点击、输入、找图、本地盯屏 `run_rules` 等);Windows 上还能列出窗口、只截/只操作某个软件的窗口(`--window` 可锁定)。详见 **AGENT_TOOL.md**。

## 安全(请务必看)

- **紧急停止**:把鼠标猛地甩到屏幕**左上角**,程序立刻中止。也可以在终端按 Ctrl+C。
- 它操作的是你的**真实电脑**。第一次建议用 `--confirm`,或在虚拟机/测试账号里试。
- 已让模型在发消息、付款、删除文件、输入密码、同意条款等操作前停下来问你,但这不是 100% 保险。
- 屏幕上的网页、邮件、文档里可能藏着"诱导指令"(提示词注入)。别让它在登录了敏感账号的页面上乱逛。
- 每张截图都会发给 Anthropic 的 API,别让敏感内容出现在屏幕上。

## 各系统注意事项

- **macOS**:到 系统设置 → 隐私与安全性,给你运行它的终端(Terminal / iTerm / VS Code)开启「屏幕录制」和「辅助功能」,否则截图是黑的、鼠标不动。Retina 屏的 2 倍缩放已自动处理。
- **Windows**:已处理系统缩放(DPI)。若要操作"以管理员运行"的程序,本程序也要以管理员运行。
- **Linux**:只支持 X11,不支持 Wayland(登录时选 "Xorg" 会话)。需要 `sudo apt install python3-tk python3-dev xclip`。
- 目前只控制**主显示器**。

## 输入中文

键盘模拟打不出中文,所以遇到非 ASCII 文本会自动走"剪贴板粘贴"(用完会恢复你原来的剪贴板内容)。

## 网络受限怎么办

SDK 支持标准环境变量:`ANTHROPIC_BASE_URL`(自建中转/网关地址)、`HTTPS_PROXY`(代理)。

## 工作原理

1. 向 API 声明 `computer_toolset_20260801`(17 个动作:截图、放大看、点击/双击/三击/右键、拖拽、滚动、打字、按键、等待等)。
2. 模型返回一批动作,程序按顺序在真实屏幕上执行;任一动作失败则停止该批并把错误告诉模型。
3. 截图会缩放到 `--max-edge` 以内,模型给出的坐标再按比例映射回真实屏幕。
4. 每批动作后自动补一张最新截图,模型据此判断是否成功、下一步做什么。

## 费用与限制

- 每张截图约 1000~1800 输入 token,长任务会累积;已启用提示缓存降低成本。
- 单次请求里图片数量有上限,`--max-steps` 默认 50 是为了避开它;更长的任务请拆成多个小任务。
- 看不见鼠标指针(系统截图不含指针),这是正常的。

## 常见问题

- **点击总是偏一点**:把 `--max-edge` 调到 1568 再试;确认没有多显示器、没有用远程桌面缩放。
- **提示工具类型不支持 / 400 错误**:`pip install -U anthropic`,并确认用的是 5.5 及以上的模型。
- **按键不起作用**:有的软件会屏蔽模拟按键(游戏、部分安全软件),这种情况只能手动操作。
- **模板匹配相似度很低 / 找不到图**:用 `python vision_match.py find 模板.png --watch 10` 看实时相似度;确认终端没挡住目标、浏览器缩放没变、屏幕比例没换;必要时重新 `pick` 一张。
- **没装上 OpenCV**:`pip install opencv-python` 失败也能用,程序会自动退回纯 numpy 匹配(慢一些,全屏约几十到几百毫秒);缩小 `region` 可以提速。
