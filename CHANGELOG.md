# Changelog

## 2.3.0 — 2026-12-30

- 并行读取 UI 层级与前台 Activity，页面内容相同时复用解析结果。保留最近 8 帧，`ui_describe` 和 `ui_query` 可按 `snapshot_id` 查询历史页面。
- `ui_snapshot` 支持 `delta_only` 和 `sync_ms`，可等待手动操作并返回变化。基准帧过期时返回完整页面摘要。
- `act` 复用定位帧，支持 `return_controls`。默认观察窗口为 250 毫秒，传 `sync_ms=0` 可只回读一次。回读失败时请先核实操作结果，避免重复执行。
- 改进横竖屏布局、延迟滚动、焦点变化和禁用控件的识别，增加过期目标校验。工具数保持 57 个。

## 2.2.0 — 2026-12-04

面向真机高稳定性、v2 语义闭环与 Android 逆向 / LSPosed 调试的全面加固版（工具数保持 57 个，零额外上下文膨胀）。

- **Native Input 守护进程加固 (`src/native_input.py`)**：
  - 修复 `_open()` / `_call()` 在守护进程未启动或返回 EOF 时抛出未捕获 `NativeInputError` 的崩溃。
  - 修复每次重连泄漏 `adb forward tcp:* -> tcp:47810` 端口转发的问题，`close()` 与失败路径自动回收转发，新增 `stale_forwards()` / `cleanup_stale_forwards()`。
  - `start_daemon(auto_deploy=True)` 支持自动从仓库内置 `native/pfdaemon/pfdaemon.jar` 推送部署并 root 拉起，支持 `ANDROID_MCP_NATIVE_AUTOSTART=1` 开关。
  - `perform_gesture(action='path')` 优先走 `native_input.gesture()`（免 u2 也可原生执行多点路径）。
- **UIAutomator2 容错与感知加固 (`src/automation.py`, `src/advanced_controller.py`, `src/server.py`, `src/device_ops.py`)**：
  - `_click_coordinates`、`input_text_fast`、`get_device_status`、`query_system_provider`（剪贴板）、`gesture` 全部加上 u2 断连自愈（`reset_u2()` + ADB 降级），不再因 ATX/u2 崩溃导致工具直接失败。
  - 修复 `input_text_fast` 误恢复 `FastInputIME` 的问题，并在需要 Unicode 输入时跳过 15s 退避立即尝试一次重连。
  - 新增 `sanitize_ui_xml()` 清理中文应用常见的非法 XML 控制字符与孤立代理项，消除 `UI_PARSE_ERROR`；ADB `uiautomator dump` 降级新增 `--compressed + root` 二次重试，且不再因 `foreground()` 失败丢弃已抓到的 UI 树。
  - `foreground()` 增强适配 Android 12–16 (`dumpsys window displays`) 与含连字符包名；`device_control(rotation/screen_size)` 与 `<hierarchy rotation>` 变化自动同步横竖屏尺寸缓存。
- **修复 v2 旗舰工具与宏缺陷 (`src/automation.py`, `src/extended_tools.py`, `src/models.py`, `src/server.py`)**：
  - 修复 `act(action='scroll')` 无选择器时被参数校验错误拦截的 Bug，并支持按 `selector` 在指定滚动容器内滑动。
  - 修复 `act(action='set_text'/'append_text'/'clear', x=..., y=...)` 忽略坐标未先点击聚焦且 `clear` 未清空 `value` 的 Bug，新增 `press_enter` 与 `settle_ms` 参数。
  - 修复 `learn()` 调用 `choose_probe_target()` 漏传 `(package, activity, screen_size)` 导致无法跳过已学习控件的 Bug；合并完整语义字段参与安全过滤与记忆匹配，并在 `dialog_appeared` 时同样支持自动 `BACK` 恢复。
  - `swipe_screen(scroll_to_text=...)` 扩展匹配 `text`/`content-desc`/`hint`/`label`，暴露 `max_scrolls` 与 `tap_when_found` 一键滚屏找到并点击；修复 `WorkflowStep` / `batch_ui_actions` 缺失 `scroll_to_text` 字段导致校验拒绝的 Bug。
  - 重写 `server.py` 过时的 `instructions` 与工具描述，消除与 `return_ui_after=False` 默认值及 HyperOS 行为的冲突。
- **Android 逆向 / LSPosed / 数据工具增强 (`src/advanced_controller.py`, `src/data_ops.py`, `src/device_ops.py`)**：
  - `inspect_lsposed` 新增只读解析 `/data/adb/lspd/config/modules_config.db`（WAL 安全拷贝），直接返回所有 Xposed 模块启用状态与作用域，并支持回退读取 `log.old/`。
  - `read_logcat_smart` 修复 `-t` 与 `-T` 参数互斥冲突，并支持匹配主进程与 `:remote`/`:webview` 等多进程 PID，非 root 失败自动切 root 重试。
  - `inspect_app_data(mode='read_prefs')` 修复 `target_file=""` 时未真正读取全部 XML 的 Bug，自动枚举读取 CE + DE 双存储并支持 DE 降级。
  - `app_action(action='info')` 新增结构化 `summary`（版本号、UID、运行 PID、APK 路径、SDK、debuggable、组件列表）并限制原始输出长度防止撑爆上下文。
  - `device_doctor` 新增 `start_native_input` 与 `cleanup_forwards` 选项，并探测 LSPosed / KernelSU / Frida / Native Input 状态。

## 2.1.0 — 2026-11-05

工具总数 53 → 57。本版把「操作手机」从截图猜位置改成读系统数据加动手学习。

- 新增 `src/ui_semantics.py`：一次层级 dump 解析成有类型的控件——`role`、带来源标注的 `label`（text/desc/hint/resource_name）、`actions`、不含坐标的稳定身份 `semantic_key`、`region`，以及区分「系统说的」与「推断的」的 `interactive_source`。2000 节点 51.1 ms。没有名字的控件 `label` 为空，不编造。
- 新增 `src/probe_engine.py` 与 `src/control_memory.py`：对系统不肯命名的控件逐个试探，拒绝删除/支付/退出登录/卸载/密码类目标并记录拒绝原因，比对前后界面，按（包名, Activity, 控件身份）落盘，之后由 `ui_describe` 以 `learned_effect` 带出。2000×2000 节点比对 9.45 ms。
- 新增 `src/native_input.py` 与 `native/pfdaemon`：常驻 root 守护进程向 `/dev/input/event7` 写打包的 `input_event`，绕开每次都要起 JVM 的 `input` 二进制。实测点击 95–114 ms → 40.8 ms，300 ms 滑动 664 ms → 310.9 ms，按键 → 16.5–41 ms，五步工作流 663 ms → 215.9 ms。
- 新增四个工具：`ui_describe`（按系统语义读屏）、`ui_query`（按语义查找控件）、`act`（一次往返返回动作与结果，实测 231 ms）、`learn`（试探并记住无名控件的实际作用）。
- 选择器新增 `role` / `label_contains` / `semantic_key` 三个语义条件，回放不再依赖坐标。
- 动作类工具不再默认在每次操作后重抓整棵 UI 树（`return_ui` 默认 false），并新增 `ui_snapshot(since_snapshot_id=…)` 差异观察。
- 截图与控件树改为并发抓取；UI 快照缓存显示尺寸，滑动手势不再每次查询窗口大小。
- 修正 `element_action` 等工具在长列表中每次重抓全树造成的上下文与耗时浪费。
- 已知限制：中文输入不走原生 daemon（HyperOS 拒绝按键注入），仍用 uiautomator2 `set_text`；无 `semantic_key` 的控件身份依赖位置；非 0 旋转未验证；LSPosed 深读模块仅设计未实现。

## 2.0.0 — 2026-11-02

- 工具从实际 19 个扩展为 53 个（v2.0.0 时；v2.1.0 起为 57 个）；新增 capability 资源和开发任务提示模板。
- 新增原生精确选择器通道、AND 条件、歧义检查、快照编号/差异、旧编号失效检查。
- 去掉 UI 快照中昂贵的 `u2.app_current()` / `dumpsys activity top` 前台探测。
- 增加条件等待、多字段表单、预验证工作流、断言、分支、有限循环、后置条件、取消、持久化宏。
- 新增单次 ADB/Root Shell 批量执行；保存逐条退出码，修复忽略错误和未知动作仍报成功的问题。
- 二进制传输使用 exec-out 与独立退出状态帧，修复 OEM Shell 插入 CR 导致的文件损坏。
- 增加原子文件写入、权限保留、备份/哈希检查、目录推拉、类型化 Preferences、SQLite WAL 与受控写回、应用数据归档。
- 增加应用/权限/split APK、类型化 Intent、ContentProvider CRUD、设备设置/属性/控制、可恢复调优配置。
- 增加后台任务与日志增量、PID 身份检查、录屏、诊断报告、端口转发、WebView DOM/CDP、视觉差异比较。
- 重写安装器，使用项目内 venv 和生成配置；客户端 JSON 合并需要显式参数并先备份。
- 新增离线回归、实际 stdio MCP 协议测试、隔离真机检查与中文文档。
- 设备操作在线程执行，保持 MCP 事件循环可响应运行中状态/取消；原生选择器遗漏其他窗口时回退完整 XML。

## 1.0.0

输入压缩包中的版本，包含 19 个 MCP 工具。原 README 中“16 个工具”的标题与实际数量不一致。
