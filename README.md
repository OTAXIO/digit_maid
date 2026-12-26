# Digit Maid · 维维美桌面伴侣

基于 PyQt6 的跨平台桌宠，沿用明日方舟维什戴尔愚人节皮肤素材。统一的银白、炭黑与深红界面，把桌宠互动、工具操作和每日待办收在一起。

![桌宠菜单与对话预览](Others/docs/images/vivi-desktop.png)

## 开始使用

需要 Python 3.11+ 和桌面图形环境。在仓库根目录运行：

```bash
python -m pip install -r requirements.txt
python -m src
```

右键桌宠打开菜单。「对话」可以聊天或玩小游戏，APP 启动应用，TOOL 提供截图和键盘控制，「待办」管理每日计划，「设置」调整缩放、行为和 AI。程序通过共享内存锁保持单实例。

桌宠动作由 Spine 骨骼重新渲染成高清精灵图（`resource/wisdel/hd/`），在高分屏上也保持清晰，脚下带柔和阴影，换动作、缩放和转身时脚底位置不变。

## 先和维维美玩一局

右键桌宠，打开 **对话 → 小游戏**。没配 AI 密钥时会直接展开游戏。猜数字有七次机会，从 1 到 100 里找出她藏的数。点红条选数或直接输入，按 Enter 才提交。切到猜拳，点石头、布或剪刀就能出招。关掉对话再回来，进度和战绩都还在，退出桌宠后清空。

![猜数字时红条会随范围缩小，白点是待提交的猜测](Others/docs/images/vivi-games.png)

## 本机指令

在「对话」里按 **Ctrl+K** 或点「指令」，选一个示例，改好按 Enter。没配密钥也能让她表演、跟随鼠标、计时或抽签。聊天框里可以直接用 `/表演 转身 欢呼 坐下`、`/计时 5分钟 起来走走`、`/抽签 拉面，盖饭，饺子`。看到 **▶ 本机执行** 就表示这条指令由桌宠直接处理。

在 [配置模板](config/private.example.yaml) 的 `ai.shortcuts` 下写入自己的常用指令，保存到 `config/private.yaml` 并重启后，点「指令 → 常用」就能选。已有私人配置只需补上这一小段，详见[本机指令表](Others/docs/USER_GUIDE.md#本机指令和常用菜单)。

## AI 对话（可选）

在 `设置 → AI 设置 → 设置密钥` 填入 DeepSeek 的 API Key 后，点菜单里的「对话」就能和她聊天；她也会自己散步、坐下、打瞌睡，偶尔结合时间和待办说一句（开口有冷却，不会话多）。角色的言行习惯写在 `config/agent.md`，可以直接修改。通过官方 `anthropic` SDK 调用 Anthropic 兼容接口，换成其他服务商只需改 `config/private.yaml` 的 `ai.base_url` 和 `ai.model`。密钥只加密保存在本机，详见[使用手册](Others/docs/USER_GUIDE.md#ai-对话可选)。

维维美默认叫你「博士」。试试问她「刚才是谁说自己绝不会输的？」。她可以从 [PRTS 收录的维维美套组](https://prts.wiki/w/表情套组#特殊获取) 里挑一张表情，配在头顶气泡和聊天记录中。图片从本地加载，在 `config/private.yaml` 的 `ai` 下设置 `stickers: false` 可以关闭。

使用支持工具调用的模型时，点输入框上方的玩法按钮就能填入示例，改好后按 Enter 发送。试试「走到中间，转身、欢呼，再坐下」「跟着我的鼠标走 20 秒」「陪我猜拳，我出布」或「25 分钟后提醒我站起来」。点击桌宠可以随时打断表演和跟随，计时可以单独暂停、继续或取消。

也可以说「来猜数字」，在面板里猜几次，再问「我还剩几次机会？」。手动出招由本机判定，不调用模型。等回复时点输入框右侧的 **■** 可以停止本轮，保留下一句草稿。已执行的操作会保留，详情见[使用手册](Others/docs/USER_GUIDE.md#和维维美一起玩)。

- [完整中文使用手册](Others/docs/USER_GUIDE.md)：安装、操作、配置、备份与故障排查。
- [安装包下载指南](Others/docs/DOWNLOAD_GUIDE.md)：Windows、macOS 和 Linux 的安装方式。
- [开发维护指南](Others/docs/ARCHITECTURE.md)：目录职责、扩展方法、中文批注约定、测试与打包。

## 待办手账

菜单保留原始图片。任务卡片区分时间、正文与完成状态，未完成事项使用半透明红色背景和边框强调。点击后进入整页编辑，底部提供删除和完成／未完成切换；完成后保留任务并锁定正文。编辑会自动保存，失败时显示错误并保留输入。

![待办手账](Others/docs/images/vivi-todo.png)

临近 DDL 会唤回桌宠并禁止侧栏隐藏，提醒只提供「标记已完成」和「p 分钟后提醒」。阈值集中在根目录 [config/todo.yaml](config/todo.yaml)：当前仓库配置为 n=1 小时、m=0.5 小时（30 分钟）、p=10 分钟。程序对缺失或非法参数的兜底默认值分别为 2 小时、1 小时、30 分钟，并非当前生效配置；具体行为和打包后的配置位置见使用手册。

## 目录导航

```text
config/              可编辑 YAML 配置
resource/            桌宠运行时动画和图片（hd/ 为 Spine 渲染的高清精灵图）
src/
  core/              启动、路径、数值边界、JSON 原子存储
  config/            受限 YAML 解析与结构校验
  domain/            待办规范化、排序、DDL 时间窗口、同步合并与 AI 人设
  menu/              菜单模型、构建器、屏幕边界排版
  services/          应用启动、截图、Notion、大模型请求与本机凭据
  function/          待办存储、自启动、Codex 状态及兼容入口
  input/             输入对话框与菜单交互
  ui/                桌宠、对话、待办与提醒
    theme/           统一色板、QSS、窗口骨架与公共控件
Others/
  docs/              手册与界面实拍
  packaging/         Windows / macOS / Linux 打包与适配
  tools/             界面预览与 Spine 高清素材渲染工具
tests/               业务、持久化、布局与交互回归
```

## 开发验证

分支、提交规范和 pre-commit 配置见 [CONTRIBUTING.md](CONTRIBUTING.md)。

```bash
ruff check .
python -m unittest discover -s tests -v
python -m compileall -q src tests Others/tools
python Others/tools/preview_ui.py
```

预览工具只使用内存样例，不读取或修改个人待办；输出放在 `Others/docs/images/`。Linux CI 可设置 `QT_QPA_PLATFORM=offscreen`。

桌宠界面使用 PyQt6，AI 对话使用 `anthropic` SDK。YAML 使用受限解析器，外部启动项必须在菜单白名单内。待办 JSON 有容量限制，并以原子替换方式保存。更多边界说明见维护指南。

角色与游戏相关美术权益归原权利方所有。本项目及预览图为非官方二次创作，不代表官方产品。
