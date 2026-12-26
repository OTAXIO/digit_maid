# 开发与维护指南

本文按「要改什么，就去哪里」组织。运行入口保持 `python -m src`，打包仍使用 `src/core/run.py`；本次整理不改变个人待办数据的格式与路径规则。

## 依赖方向

```text
core.application → ui.maid_window → action / dialogue / todo_panel / todo_reminder
                                 ↓
input → ui.theme                 domain.todo / domain.reminders
menu  → domain-independent       function.todo_store → core.json_store
services → 操作系统边界           config → 受限 YAML 解析
```

`domain/` 不导入 Qt，不访问文件，也不弹窗。`theme/` 不调用业务控制器。`Others/` 中的工具和文档不参与桌宠启动；`.github/workflows/` 保留在 GitHub 要求的固定位置。

## 常见修改位置

| 修改目标 | 首选文件 | 责任边界 |
| --- | --- | --- |
| 统一配色与字体 | `src/ui/theme/__init__.py` | `Palette` 使用语义颜色；不要在窗口内新增近似色 |
| 卡片、输入、按钮样式 | `src/ui/theme/styles.py` | 公共 QSS；没有任务读写逻辑 |
| 截图／数值输入窗口骨架 | `src/ui/theme/dialogs.py` | 标题、内容区、操作区、屏幕避让 |
| 角色标记、阴影 | `src/ui/theme/widgets.py` | 复用现有素材，路径由 `resource_path` 定位 |
| 对话气泡 | `src/ui/dialogue.py` | 跟随位置、长消息滚动、计时器销毁；`say()` 逐字显示角色台词 |
| 环形菜单按钮与交互 | `src/input/circular_menu.py` | 处理点击、动画和历史导航 |
| 菜单边界几何 | `src/menu/layout.py` | 无 Qt 的固定圆心扇形排版，按屏幕边界调整方向、弧度与缩放 |
| 每日任务交互 | `src/ui/todo_panel.py` | 列表／编辑切换、保存反馈和日期联动 |
| 任务卡片绘制 | `src/ui/todo_delegate.py` | 只读委托，不打开行内编辑器 |
| 日历标记 | `src/ui/todo_calendar.py` | 周末、今天、选中和有任务日期的颜色 |
| 时间／正文／排序规则 | `src/domain/todo.py` | 存储和界面共用一份规范化逻辑 |
| 临期窗口与倒计时 | `src/domain/reminders.py` | 纯计算，可独立测试 |
| 提醒窗口与计时器 | `src/ui/todo_reminder.py` | 只消费临期计算结果，不重复解析时间 |
| 待办持久化 | `src/function/todo_store.py` | 文件容量、原子写入、坏文件保留 |
| Notion 同步合并规则 | `src/domain/todo_sync.py` | 本地、远端、上次同步记录三方比较；纯计算，不访问网络或文件 |
| Notion 一轮同步与同步记录 | `src/function/notion_sync.py` | 执行远端写入、持久化 base 与待应用的本地变化 |
| Notion 接口与令牌 | `src/services/notion_client.py`、`notion_setup.py` | REST 请求与限速重试、属性转换、命令行向导 |
| 本机凭据 | `src/services/secret_store.py` | Notion 令牌和 AI 密钥统一用 DPAPI／钥匙串保存，每种凭据一个 `SecretSpec` |
| 大模型请求 | `src/services/llm_client.py` | 官方 anthropic SDK，兼容 Anthropic Messages API 的服务都可用；错误归类为中文原因 |
| AI 角色设定 | `config/agent.md` | 性格、说话方式、行为习惯，原样进入系统提示词；输出协议由代码追加 |
| AI 提示词与回复解析 | `src/domain/companion.py` | 组装提示词、情境描述、`{say, action}` 解析（say 可空）与动作白名单、对话记忆、安静时段；纯逻辑 |
| AI 调度 | `src/ui/companion.py` | 管理当前请求、对话记忆和桌宠动作，处理自主行动与开口冷却 |
| 单轮模型请求 | `src/ui/companion_request.py` | 在后台请求模型，把涉及界面的工具交给 Qt 主线程，处理取消、进度与已执行的回执 |
| AI 工具 | `src/domain/companion_tools.py`、`src/ui/companion_tools.py` | 声明模型可用参数、权限和主线程要求，运行时再次核对权限并调度对应服务 |
| 本机游戏 | `src/domain/pet_games.py`、`src/ui/chat_games.py` | 模型工具和按钮共用一个 PetGames 实例。NumberRound 只在本机判定，context() 提供公开进度 |
| 本机指令 | `src/domain/pet_commands.py`、`src/ui/chat_commands.py` | 解析一行中文指令，按权限筛选示例和常用菜单。只允许表演、游戏和计时 |
| 表演和计时 | `src/ui/pet_activities.py`、`src/ui/chat_activities.py` | 控制表演、跟随和倒计时，提供独立于模型请求的暂停与停止按钮 |
| 对话模式 | `src/ui/chat_bar.py`、`src/ui/chat_transcript.py` | 输入条、活动面板和窗口定位，记录区负责富文本转义、折行与滚动 |
| 对话配色 | `src/ui/theme/chat_theme.py` | 输入条和气泡共用的深色／浅色两套配色，选择保存在 QSettings |
| 精灵图播放 | `src/ui/sprite_player.py` | 读取精灵图清单或 GIF，按帧计时；接口与 QMovie 兼容 |
| 高清素材生成 | `Others/tools/spine_render/` | 本机渲染 Spine 骨骼并打包裁切后的精灵图，不参与运行 |
| Notion 同步调度 | `src/ui/notion_sync.py` | 定时触发后台线程；待办面板打开时不同步，结果回到 UI 线程再写本地 |
| 系统应用与截图 | `src/services/` | 配置白名单、参数数组、文件系统边界 |
| 桌宠行为 | `src/ui/maid_window.py` | 自绘精灵帧与阴影、脚底锚点、移动、缩放、边缘隐藏与桌面保护 |
| 统一退出 | `src/ui/shutdown.py` | 草稿保存、停止调度、关闭放行、动画结束与超时兜底 |
| 交互权限 | `src/ui/menu_controller.py` | 分别控制拖动、下落、待机和打开菜单，不把待办可见性当作全面锁定 |

旧的 `src.function.todo_store` 及 `src.ui.todo_reminder` 导入入口仍兼容；公共数据规则已经转到 `domain/`。`choice_dialog.load_dialog_theme` 也保留为兼容入口，新代码应从 `ui.theme` 导入。

## 个人信息与配置

- 含个人信息的设置（Notion 数据库 ID、个人路径等）只写在 `config/private.yaml`，由 `load_private_config()` 读取；文件缺失时按功能关闭处理。
- 菜单：`menu.yaml` 只放通用安装位置；个人安装路径写在 `private.yaml` 的 `menus` 段，由 `load_menu_config()` 合并（同名启动项个人路径在前，同名分类递归合并）。
- `config/private.yaml` 已加入 `.gitignore`，三个平台的打包脚本也会跳过它。**不要提交或上传这个文件**，也不要把其中内容复制进其他会提交的配置、文档或测试。
- 仓库只维护模板 `config/private.example.yaml`：只写字段、默认值和中文说明。新增个人配置项时同步更新模板。
- 令牌、API Key 等凭据不写进任何文件，由 `src/services/secret_store.py` 存入系统加密存储，也可以用环境变量提供。

## 关键状态约束

待办使用 `{ddl, text, completed}` 字典，其中 `completed` 只有布尔值 `true` 才代表完成。未完成事项按截止时间排序，完成事项排在后面。历史字符串格式在读取时规范化，JSON 外层仍是 `items_by_date`。

编辑页以「日期 + 当前排序索引」定位事项。保存内容后先重新排序，再更新索引，避免 DDL 改变后操作到另一项。完成按钮把编辑内容与状态合并为一次写入；失败时恢复内存快照，保留草稿并反馈错误。已完成任务的正文只读。

自动保存使用单次 600ms 定时器。返回列表、关闭和切换日期都会先尝试保存。提醒窗口在写完成状态之前先提交可见编辑页草稿，避免用新的磁盘状态刷新时吞掉未保存输入。由于尚未引入跨进程记录锁，不支持同时手工修改 JSON；应用自身有单实例限制。

提醒每 10 分钟触发；弹窗可一直保留。`p` 控制用户选择「稍后提醒」后的延迟。当天已超时未完成任务保留在提醒范围，历史逾期不永久锁住桌宠。桌面保护由 `MaidWindow.set_deadline_guard_active` 接收状态，UI 的展开／关闭不自行改写截止逻辑。

待办打开时允许拖动与下落，禁止打开菜单、自动散步及双击动作；自定义大小预览的锁定优先级更高。列表菜单、环形菜单和右键入口都通过 `MaidActions.can_open_menu()` 校验，拒绝菜单请求时只提示，不覆盖正在进行的物理动作。面板成功关闭后才释放状态并恢复待机计时；编辑保存失败时保持菜单锁定。桌宠贴边隐藏或唤醒不改变待办面板的可见性、位置和编辑上下文。

临期保护独立于菜单权限。`TodoReminderManager.refresh_desktop_guard()` 在待办成功写盘和每次隐藏前重新读取数据，防止定时检查间隙使用旧权限；它只更新桌宠保护，不弹提醒或抢编辑焦点。所有时间范围判断复用 `find_due_todos()`，调度停止后不再执行刷新。

气泡是独立顶层窗口。`closeEvent` 必须停止跟随计时器和关闭计时器，再延迟销毁；旧气泡销毁回调只清除自身引用，不能清除后来创建的新气泡。长正文显示在可滚动区域，标题和正文在进入 HTML 之前做转义。

退出是不可被其他动作覆盖的终态。`ShutdownController` 先保存待办草稿，成功后设置 `is_dying`、停止业务计时器并显式关闭提醒／待办窗口，然后播放 `die`。动作结束判定必须优先处理退出，不能让下落、菜单、键盘控制等状态抢先返回；退出期间 `play_action` 拒绝其他动作。缺失／损坏动画直接退出，帧数未知或播放卡住时由 3 秒看门狗结束等待。重复请求可以跳过剩余动画，收尾只执行一次。

不要用 `QApplication.closingDown()` 代替「已批准退出」标志：它表示应用对象正在析构，在 `quit()` 向窗口发送关闭事件时通常仍为假，防误关闭窗口可能据此否决整个退出请求。待办由 `prepare_for_shutdown()` 保存草稿并放行关闭；提醒由 `stop()` 关闭，且拒绝已经排队的首次检查再次弹窗。保存失败不得设置退出状态，避免既丢草稿又无法重试。

## 中文批注约定

- 模块开头用一句话写清职责与不负责的工作。
- 对保存回滚、排序后定位、窗口销毁、坐标转换等不直观的原因写中文注释。
- 不逐行翻译赋值语句；命名、单一职责与短函数优先于大量说明。
- 兼容入口注明保留原因，新增代码引用新的公共入口。
- 修改业务边界时，同时更新对应手册与回归测试。

## 新增一个工具

1. 系统能力放到 `src/services/`，参数校验与进程启动不要写在按钮回调里。
2. 在菜单动作映射中增加清楚的入口；仅启动外部程序时可直接编辑 `config/menu.yaml`。
3. 需要输入时复用 `ThemedDialog`，把内容控件加到 `content_layout`，通过 `add_action` 和 `finish_layout` 组装操作区。
4. 普通反馈交给 `DialogueSystem.show_message`；不要另建永久计时器。
5. 对写盘、外部启动和非法参数添加有意义的回归；样式尺寸用预览工具验证。

## 检查与界面实拍

从仓库根目录运行：

```bash
python -m unittest discover -s tests -v
python -m compileall -q src tests Others/tools
python Others/tools/preview_ui.py
python Others/tools/preview_ui.py --games-only --output build/ui-preview
python Others/tools/preview_ui.py --commands-only --output build/ui-preview
git diff --check
```

预览使用真实 Qt 控件与内存样例。小游戏截图从菜单入口打开对话，使用固定题目、临时设置和空密钥。可用 `--output build/ui-preview` 输出到不提交的临时位置。Windows offscreen 不自动发现系统字体，所以脚本显式注册微软雅黑。Linux 可安装 Noto Sans CJK。

修改游戏时，先用 `tests/test_pet_games.py` 核对规则，再用 `tests/test_chat_games.py` 检查按钮和键盘输入。`tests/test_companion_request.py` 覆盖停止与迟到回复，`tests/test_companion_tools.py` 包含本地 HTTP 服务与 SDK 的往返测试。取消请求不能撤销已完成的操作。新增会打开确认框的工具，应在确认返回后、实际写入前再次检查该轮是否已经取消。

关键回归包括：非法 YAML/JSON、数值溢出、启动白名单、完成状态回滚、修改并完成的原子性、日期切换草稿保护、气泡生命周期、长消息滚动、菜单在四个角落与极端缩放下的间距。退出回归还会启动独立的离屏 Qt 进程，验证待办／提醒窗口防误关闭、下落、嵌套菜单、系统关闭及动画卡住时事件循环确实结束，而非只检查 `quit()` 被调用。

## 打包与路径

```text
Others/packaging/windows/build_exe.bat
Others/packaging/macos/build_dmg.sh
Others/packaging/linux/build_linux_packages.sh
```

打包脚本定位仓库根目录再执行；spec 中的 `REPO_ROOT`、资源复制目标和程序入口必须一起维护。`theme/` 与 `domain/` 是普通 Python 模块，会由 PyInstaller 静态收集；QSS 保存在 Python 源码内，不增加运行时相对文件依赖。

`Others/docs/images/` 是文档实拍，`Others/tools/` 是预览生成器，都不应打进桌宠资源目录。`resource/` 仍只供角色动画与运行时图标使用。`config/` 始终位于资源根目录下，不能随文档整理挪进 `Others/`。

本地验证不能代替 macOS/Linux 的真实桌面验收；这些平台的打包结果仍需相应 runner 和桌面环境确认。Windows 的单文件 EXE 内嵌配置修改后需重新构建，用户待办 JSON 不应随发布包覆盖。
