Rust Windows Screenshot Engine
完整项目计划与开发任务书
版本：1.1（增加目标窗口采集要求）
开发范围：Rust 截图引擎
第一阶段平台：Windows 10/11 x64
目标：独立截图引擎 + 动作完成自动截图反馈 Agent

============================================================
一、项目定位与最终目标
============================================================

本项目使用 Rust 开发独立的 Windows 桌面截图引擎，为 Vision Computer 等自动化系统提供稳定、低延迟、可复用的屏幕图像能力。

第一阶段只开发 Windows，不同时推进 macOS、Linux、Android。架构保留未来跨平台扩展能力，但不得为了尚未启动的平台增加不必要的复杂度。

最终目标不只是截取一张图片，而是形成以下闭环：

Agent 发出动作
 -> 动作执行器完成动作
 -> 发出 ActionCompleted 事件
 -> Rust 截图引擎等待动作之后的新帧
 -> 取得最新有效截图
 -> 将截图、帧信息和动作结果返回 Agent
 -> Agent 判断结果并决定下一步
 -> 继续循环，直到任务完成或失败

重要边界：
1. 截图引擎负责截图、帧管理、同步和反馈封装。
2. 鼠标键盘动作执行器可以是独立模块，本项目第一阶段不必重新实现完整自动化执行器。
3. 动作执行器通过统一事件/API 通知截图引擎动作已完成。
4. 不把 OCR、目标识别、AI 推理、业务自动化塞进截图核心。
5. 不默认将每一帧编码成 PNG；优先提供原始像素缓冲区。
6. 不允许用旧截图冒充动作后的新截图。

============================================================
二、技术选型
============================================================

主语言：Rust
构建系统：Cargo Workspace
目标架构：Windows x64
Windows API 绑定：优先评估 windows-rs
主截图后端：Windows Graphics Capture（WGC）
备用截图后端：DXGI Desktop Duplication
兼容性回退：GDI BitBlt（仅在必要时使用）
未来 Python 集成：可评估 PyO3，但不属于第一阶段必需项
图像编码：PNG/JPEG 作为可选输出能力，不进入原始采集必经路径

技术选择原则：
- 先做最小可运行验证，再决定最终依赖。
- 第三方 crate 必须审查维护状态、许可证、Windows 版本支持和真实性能。
- 不未经验证就把项目核心绑定到某一个第三方截图库。
- 不依赖 OpenCV、CUDA 或 NVIDIA 独立显卡。
- 对 WGC、DXGI 的权限、设备丢失和桌面会话限制进行实测。

============================================================
三、总体架构
============================================================

rust-screenshot/
  Cargo.toml
  README.md
  LICENSE
  crates/
    screenshot-core/
      src/lib.rs
      src/frame.rs
      src/monitor.rs
      src/geometry.rs
      src/pixel_format.rs
      src/error.rs
      src/backend.rs
    screenshot-windows/
      src/lib.rs
      src/manager.rs
      src/wgc.rs
      src/dxgi.rs
      src/gdi.rs
      src/display.rs
      src/dpi.rs
      src/device.rs
    screenshot-feedback/
      src/lib.rs
      src/action_event.rs
      src/feedback.rs
      src/synchronizer.rs
      src/stability.rs
      src/mailbox.rs
    screenshot-cli/
      src/main.rs
    screenshot-benchmark/
      src/main.rs
  tests/
    capture_tests.rs
    monitor_tests.rs
    dpi_tests.rs
    region_tests.rs
    feedback_tests.rs
    stability_tests.rs
  docs/
    architecture.md
    api.md
    performance.md
    acceptance.md
    limitations.md

模块职责：
1. screenshot-core：定义平台无关的数据结构和接口，不直接依赖 Windows 采集实现。
2. screenshot-windows：实现 Windows 原生截图、显示器枚举、DPI、设备生命周期和后端管理。
3. screenshot-feedback：接收动作完成事件，等待新帧，关联动作 ID 与帧 ID，并返回反馈结果；不负责执行鼠标键盘动作。
4. screenshot-cli：提供本地诊断、截图和设备信息命令。
5. screenshot-benchmark：测量截图耗时、帧率、丢帧、CPU 和内存等指标。

============================================================
四、核心数据结构与接口
============================================================

1. Frame

至少包含：
- frame_id：单调递增的帧编号
- width、height：图像宽高
- stride：每行实际字节数
- pixel_format：像素格式
- timestamp_ns：单调时钟时间戳
- monitor_id：显示器标识
- origin_x、origin_y：该帧在虚拟桌面中的物理像素原点
- data：拥有明确生命周期的像素缓冲区

第一阶段默认像素格式：BGRA8。

必须正确处理 stride，不得假定 stride 永远等于 width * 4。
必须区分物理像素坐标和逻辑 DPI 坐标。
必须明确 FrameBuffer 所有权，避免无意的大块内存复制。

2. MonitorInfo

至少包含：
- id、name
- width、height
- origin_x、origin_y
- dpi_x、dpi_y
- is_primary

3. Rect

使用明确的坐标约定，推荐左上角为原点、右下方向为正。
必须记录坐标所属显示器或虚拟桌面空间，防止局部坐标和全局坐标混用。

4. CaptureBackend

定义统一采集接口，至少支持：
- initialize
- enumerate_monitors
- capture_screen
- capture_region
- enumerate_windows
- capture_window(window_id, options)
- capture_window_by_hwnd(hwnd, options)（可作为底层接口）
- shutdown

WGC、DXGI、GDI 的能力可能不同。接口应提供能力声明或明确错误，不得假装所有后端都支持相同功能。

7. 目标窗口采集规范（第一阶段正式功能，不是可选项）

必须区分以下三种图像：
- FullWindow：目标窗口完整外框，包含标题栏、边框等非客户区（后端支持时）。
- ClientArea：目标窗口客户区，不包含标题栏和边框。
- DesktopRegion：从桌面画面按矩形裁剪出的区域。它不是目标窗口采集，不能冒充 FullWindow 或 ClientArea。

第一阶段必须实现：
- 枚举顶层窗口，并返回 HWND、PID、标题、窗口矩形、客户区矩形、可见/最小化状态和所在显示器等信息。
- 支持按 HWND 采集目标窗口。
- 提供按 PID、标题精确/模糊匹配的辅助查找接口；匹配到多个窗口时返回候选列表，不得随意选一个。
- 支持客户区内的 Region 截图，区域坐标明确以客户区左上角为原点，并转换为正确的物理像素坐标。
- 窗口移动、缩放、最大化、DPI 变化后，更新窗口几何信息和帧元数据。
- 窗口关闭、最小化、不可采集、权限不足、受保护内容等情况返回明确状态或错误。
- 窗口尺寸变化后，确保后续帧的 width、height、stride 与真实缓冲区一致。

后端限制必须如实表达：
- WGC 作为目标窗口采集的优先验证方向，但必须通过 Phase 0/Phase 2 的真实桌面测试确认具体系统和窗口行为。
- 最小化窗口、受保护内容、特殊窗口或权限限制可能无法正常采集；不得承诺所有窗口都可截取。
- 被遮挡窗口是否仍可采集取决于具体捕获 API 和窗口类型，必须测试并记录，不能一概而论。
- 如果 WGC 窗口采集不可用，不得偷偷退化为桌面截图后裁剪；只有调用方明确允许 DesktopRegion 降级时才可执行，并且反馈中必须标注实际采集来源。
- DXGI Desktop Duplication 主要面向显示器桌面帧，不能直接宣称它具备独立窗口采集能力。

============================================================
五、动作完成自动截图反馈机制
============================================================

这是本项目的核心功能之一，必须纳入正式开发范围。

1. 工作流程

Agent 发出动作
 -> 外部动作执行器执行点击/输入/拖动/滚动
 -> 动作执行器报告动作完成或失败
 -> Screenshot Feedback 接收事件
 -> 记录动作完成时的当前最新 frame_id
 -> 等待 frame_id 大于动作基准帧的新帧
 -> 可选等待画面稳定
 -> 取最新有效帧
 -> 封装 ActionFeedback
 -> 返回给 Agent

2. 事件结构建议

ActionCompleted 至少包含：
- action_id
- action_type
- completed_at_ns
- 可选目标区域
- 可选目标窗口标识（window_id；必要时包含本次解析出的 HWND）
- 可选动作执行结果摘要

ActionFailed 至少包含：
- action_id
- action_type
- error_code
- error_message
- failed_at_ns

3. 反馈结构建议

ActionFeedback 至少包含：
- action_id
- success
- frame_id
- frame_timestamp_ns
- frame（可选原始图像数据或帧引用）
- capture_latency_ms
- wait_duration_ms
- feedback_mode
- target_window_id（窗口反馈时填写）
- capture_source（例如 WGC_Window、WGC_Monitor、DXGI_Desktop、GDI；如发生降级必须如实标注）
- error

4. 同步规则

- 动作完成事件必须关联唯一 action_id。
- 动作完成后记录基准 frame_id。
- 返回帧必须晚于该基准帧，不能返回动作前的缓存帧。
- 使用单调时钟，不使用系统墙上时间计算延迟。
- 等待新帧必须有超时。
- 超时后明确返回错误或超时状态，不得伪造成功。
- 连续动作必须支持各自独立关联 action_id 和反馈帧。
- 并发动作必须定义顺序、隔离和关联规则。
- 如果动作执行器未提供可靠完成事件，只能标记为“请求后采集”，不能声称严格动作完成同步。

5. 画面稳定检测

提供可选的稳定等待能力：
- 连续比较若干帧的变化程度。
- 可限定检测区域。
- 设置稳定阈值和稳定持续时间。
- 设置最大等待时间。
- 动画、视频、光标闪烁等场景可能永远无法稳定，必须允许关闭稳定检测或采用最大等待策略。

稳定检测属于反馈策略，不得阻塞底层采集回调线程。

6. 三种反馈模式

Full：返回完整截图。
Region：返回指定区域截图，坐标必须明确属于物理像素坐标空间。
Smart：后续扩展，根据动作目标区域、变化区域和策略选择完整或局部图像。第一阶段不要求实现复杂 AI 判断。

7. 帧缓存策略

- 使用 Latest Frame Mailbox 或等价机制。
- 新帧到达时更新最新帧引用。
- 不允许无界积压帧队列。
- 采集线程不得被 Agent 网络传输或图像编码阻塞。
- 明确帧引用生命周期和并发安全。
- 需要时通过有界队列传递帧引用或拥有所有权的缓冲区。

============================================================
六、开发阶段与验收要求
============================================================

Phase 0：环境与技术验证

任务：
- 检查 Windows 版本、Rust 工具链、Cargo、MSVC 和 Windows SDK。
- 建立最小 WGC 截图验证程序。
- 建立最小 DXGI 截图验证程序。
- 建立最小 GDI 回退验证程序。
- 在真实登录桌面会话截图。
- 验证输出尺寸、stride、像素格式和像素数据。
- 记录采集延迟、CPU、内存和连续运行情况。
- 检查依赖许可证和维护状态。

验收：
- 至少一个后端在真实桌面会话成功采集。
- 保存真实截图样本和测试记录。
- 不允许仅用 Mock、合成图片或 Session 0 结果代替真实桌面验证。
- 输出技术选型报告，再决定主后端。

Phase 1：核心架构

任务：
- 建立 Cargo Workspace。
- 实现 screenshot-core。
- 定义 Frame、FrameBuffer、MonitorInfo、Rect、PixelFormat。
- 定义 CaptureBackend。
- 定义统一错误类型和后端能力声明。
- 为核心数据结构编写单元测试。

验收：
- 核心模块不依赖 Windows 采集实现。
- 数据结构和坐标约定有文档。
- 测试通过。

Phase 2：Windows 截图后端

任务：
- 实现 WGC 全屏/显示器采集。
- 实现顶层窗口枚举，返回 HWND、PID、标题、窗口矩形、客户区矩形和窗口状态。
- 实现按 HWND 的目标窗口采集，优先验证 WGC。
- 明确支持 FullWindow 与 ClientArea 两种采集范围；若后端无法支持其中一种，返回明确能力状态。
- 实现按 PID、标题查找窗口的辅助接口，并处理多匹配结果。
- 实现相对目标窗口客户区的区域截图。
- 实现区域采集。
- 实现 DXGI 备用后端。
- 评估 GDI 回退的必要性。
- 实现设备初始化、销毁和错误恢复。
- 处理分辨率或窗口尺寸变化。
- 处理窗口移动、缩放、最大化、最小化、关闭和 HWND 失效。
- 验证窗口遮挡、后台窗口、受保护内容及权限限制下的实际行为。
- 验证窗口客户区坐标到物理像素坐标的转换。

验收：
- 返回真实原始像素。
- 不强制 PNG 编码。
- 失败返回明确错误。
- 不返回过期帧冒充最新帧。
- 能枚举并准确识别测试窗口的 HWND、PID、标题和矩形。
- 能按 HWND 获取目标窗口新帧，并正确区分 FullWindow 与 ClientArea。
- 能对 ClientArea 内指定区域截图，坐标和尺寸经过实测验证。
- 窗口移动、缩放和 DPI 变化后，返回的帧尺寸与几何元数据正确更新。
- 最小化、关闭、失效句柄、权限不足等场景有明确结果。
- 遮挡和后台采集行为有测试记录；不支持的场景不得伪造成功。
- 不允许把桌面裁剪图标记成目标窗口独立采集结果。

Phase 3：显示器、DPI 和坐标

任务：
- 枚举所有显示器。
- 获取主屏和副屏信息。
- 获取物理分辨率、DPI 和虚拟桌面原点。
- 验证 100%、125%、150%、200%、250% 缩放。
- 验证副屏在主屏左侧、右侧、上方和下方。
- 验证不同分辨率组合。
- 验证区域截图坐标。

验收：
- 图像像素尺寸与元数据一致。
- 物理坐标和逻辑坐标不混淆。
- 多屏幕区域截图位置正确。

Phase 4：常驻采集、帧缓存与性能

任务：
- 实现常驻采集会话。
- 实现帧编号和单调时钟时间戳。
- 实现 Latest Frame Mailbox。
- 实现帧缓冲区复用。
- 实现采集和消费线程隔离。
- 实现有界内存策略。
- 记录帧率、丢帧和采集延迟。
- 评估 Dirty Region 能力并记录后端差异。

验收：
- 连续运行 30 分钟无崩溃。
- 内存无持续异常增长。
- 不因消费端变慢导致无界积压。
- 有可复现的性能报告。

Phase 5：ActionFeedback 动作完成自动截图

任务：
- 定义 ActionCompleted 和 ActionFailed。
- 定义 ActionFeedback。
- 实现 action_id 关联。
- 动作完成时记录基准 frame_id。
- 等待动作之后的新帧。
- 支持超时和取消。
- 支持 Full 和 Region 模式。
- 实现可选画面稳定检测。
- 支持连续动作反馈。
- 定义并发动作规则。
- 确保采集线程不等待 Agent 网络响应。
- 为外部动作执行器提供 Rust API 或本地 IPC 接入方式。

验收：
- 点击后返回动作之后的新帧。
- 输入后返回动作之后的新帧。
- 拖动后返回动作之后的新帧。
- 滚动后返回动作之后的新帧。
- 旧帧测试必须失败，不能被误判为成功。
- 超时和动作失败必须明确反馈。
- 每个反馈能追溯 action_id、frame_id 和时间戳。

Phase 6：CLI、诊断、测试与发布

CLI 命令建议：
- screenshot-cli info
- screenshot-cli monitors
- screenshot-cli capture --monitor primary
- screenshot-cli capture --region 0,0,800,600
- screenshot-cli capture --output test.png
- screenshot-cli benchmark --duration 30

任务：
- 完成单元测试和真实桌面集成测试。
- 完成多显示器和 DPI 测试。
- 完成连续运行和异常恢复测试。
- 完成 ActionFeedback 闭环测试。
- 输出性能报告。
- 输出依赖许可证清单。
- 编译 Windows x64 Release。
- 编写安装、运行和故障排查文档。

验收：
- 发布包可在目标 Windows 环境运行。
- 文档中的命令实际执行成功。
- 所有未验证项目明确标记 NOT VERIFIED。

============================================================
七、性能测试规范
============================================================

必须分别测量：
1. 帧到达等待时间。
2. 从动作完成到新帧可用的总延迟。
3. 图像缓冲区复制时间。
4. 区域裁剪时间。
5. PNG/JPEG 编码时间（仅作为独立可选测量）。
6. CPU 占用。
7. 内存占用。
8. 连续采集帧率。
9. 丢帧率。
10. Agent 反馈封装和传输耗时。

所有结果记录：
- Windows 版本
- CPU 型号
- GPU/集显型号
- 屏幕分辨率
- DPI 缩放
- 显示器数量
- 后端名称
- 测试持续时间
- 样本数量
- 平均值、中位数、P95、P99
- 错误和丢帧数量

不允许在没有测试数据的情况下宣称 1ms、毫秒级或固定 FPS。

============================================================
八、与 Agent 的集成边界
============================================================

本项目第一阶段不实现完整 Agent，也不实现完整鼠标键盘控制器。

需要提供清晰接入协议：
- 动作执行器提交 ActionCompleted / ActionFailed。
- 截图引擎返回 ActionFeedback。
- 图像可以通过进程内 Frame 引用或本地 IPC 传递。
- 如果使用 HTTP，必须考虑图像传输开销。
- 对外反馈必须包含 action_id、frame_id、timestamp 和状态。
- 支持 Full、Region、Window 三种模式。
- 增加 Window 模式：指定 target_window_id，动作完成后返回该窗口的新帧。
- Region 模式支持明确指定坐标空间：虚拟桌面、显示器或目标窗口 ClientArea。
- Smart 模式暂列后续计划。

文档必须给出完整示例：
Agent 点击 -> 执行器报告完成 -> 截图引擎获取新帧 -> 返回反馈 -> Agent 判断下一步。

============================================================
九、开发纪律
============================================================

- 开始前检查环境和已有文件。
- 不擅自修改 Vision Computer 原项目。
- 不提前开发 macOS、Linux、Android。
- 不增加 OCR、AI 识别等无关功能。
- 不使用 Mock 冒充真实桌面测试。
- 不允许空函数、假实现和吞错。
- 不允许旧帧冒充新帧。
- 不允许无界缓存。
- 不允许未经测量宣称性能。
- 每阶段先汇报，再进入下一阶段。
- 所有未完成和未验证事项明确标注。
- 保留完整构建命令、测试命令和测试输出。

============================================================
十、交付物
============================================================

最终必须交付：
1. 完整 Rust 源码。
2. Cargo Workspace。
3. Windows x64 Release 构建产物。
4. CLI 工具。
5. 单元测试和集成测试。
6. 真实桌面截图样本。
7. 性能基准报告。
8. 多显示器和 DPI 验证报告。
9. 目标窗口枚举、采集范围、窗口生命周期及遮挡行为验证报告。
10. ActionFeedback 闭环验证报告（包含目标窗口反馈）。
11. 依赖与许可证清单。
12. 安装和使用说明。
13. 已实现、未实现、未验证事项清单。

============================================================
十一、Claude Code 第一条启动指令
============================================================

现在只执行 Phase 0，不要直接开发完整项目。

第一步：检查当前 Windows 环境、Rust 工具链、Cargo、MSVC 和 Windows SDK。

第二步：分别验证 WGC、DXGI、GDI 的最小真实截图能力。

第三步：在真实登录桌面会话中获取截图，验证像素数据、尺寸、stride、格式和耗时。

第四步：记录 CPU、内存、连续采集和错误恢复情况。

第五步：检查候选依赖的维护状态和许可证。

最后提交 Phase 0 报告，并给出 Phase 1 的具体实现建议。

只有 Phase 0 验收后，才进入 Phase 1。
