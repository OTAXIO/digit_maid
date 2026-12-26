# Digit Maid 中文使用手册

适用于维维美统一主题版本。角色美术沿用项目已有素材，本项目为非官方桌面伴侣。

## 环境与安装

- Python 3.9 或更高版本
- Windows 10/11、macOS 或主流 Linux 桌面环境

安装依赖：

```bash
python -m pip install -r requirements.txt
```

桌宠界面使用 PyQt6，AI 对话使用 `anthropic` SDK。项目内置了只支持映射、标量和标量列表的受限 YAML 解析器，因此不再要求安装 PyYAML，也不会执行 YAML 标签、引用或 Python 对象构造器。

## 运行

推荐从仓库根目录以模块方式启动：

```bash
python -m src
```

为兼容旧脚本和 PyInstaller，也可以运行：

```bash
python src/core/run.py
```

程序使用共享内存锁限制为单实例；如果 Digit Maid 已在运行，第二次启动会直接退出。

安装包的下载与使用说明见 [下载与安装指南](DOWNLOAD_GUIDE.md)。

## 使用说明

### 菜单与移动

- 右键桌宠打开菜单。
- 在 `TOOL -> 系统工具 -> 控制移动` 中进入键盘控制。
- `A/D` 或 `←/→` 水平移动，`W/↑/空格` 上升，`S/↓` 快速下落，`Esc` 退出控制。
- 在设置中可以修改桌宠大小、下落模式、待机模式、置顶状态和开机自启动。
- 菜单中的「关闭／退出」或系统关闭窗口会先保存正在修改的待办，再播放退出动画。退出期间停止下落、移动和提醒；动画异常时最多等待 3 秒后退出。待办草稿非法或写盘失败时会保留编辑窗口并说明原因，修正后可再次退出。

### 待办面板

- 从菜单选择“待办”。
- 待办打开时仍可拖动桌宠，松手后遵循当前下落模式；拖到左右边缘可进入侧栏隐藏，待办面板保持原位置和编辑内容。进入临期保护区时仍禁止隐藏，但允许拖动。
- 关闭待办面板之前不能再次打开菜单；右键只会提示先关闭待办，不会打断桌宠下落。若待办修改未能保存、面板未真正关闭，菜单也不会提前解锁。
- 时间默认填入当前时间；输入内容后按回车或「+」新增任务。每页四项，正文过长可悬停查看完整内容。
- 点击任务后，整个「每日任务」区域切换为编辑页。输入格式为 `HH:MM 正文`，停止输入 0.6 秒后自动保存，也可以点击「返回列表」或按 Esc 保存并返回。
- 日历支持按日查看、月份汇总以及“回到今天”。
- 进入临期保护时间后，桌宠会从侧栏回到桌面，并在截止前禁止再次贴边隐藏。保存待办或尝试隐藏时会立即重新检查保护条件，无需等待下次定时检查；完成／删除最后一个临期事项后恢复隐藏权限。
- 进入提醒时间后，每 10 分钟弹出临期待办；弹窗只提供“标记已完成”和“p 分钟后提醒”，不会自行关闭。标记完成会保留事项并写入 `completed: true`，已完成事项不再参与提醒。
- 编辑页底部显示「删除」和「已完成／未完成」。点击「已完成」会将当前修改和完成状态一起保存，随即显示反馈、切换按钮文字并锁定正文。已完成事项保留在列表底部，以银灰底色和删除线区分；点击「未完成」后可继续编辑。

时间必须在 `00:00–23:59` 之间，正文最多 500 字，不能只有空白或含控制字符。单日最多 500 项、总共最多 5000 项。保存失败会保留输入并显示错误；非法草稿不会被标记完成，切换日期或关闭时会提示先修正。完成提醒弹窗中的任务前会先保存编辑页草稿，防止刷新丢失刚输入的内容。

![待办手账](images/vivi-todo.png)

![整页编辑](images/vivi-editor.png)

![临期提醒](images/vivi-reminder.png)

待办保存在系统应用数据目录下的 `todo_items.json`。写入采用临时文件加原子替换，异常中断不会覆盖原文件；损坏或超大文件也会保留，方便手动恢复。

### 同步到 Notion（可选）

待办可以和一个 Notion 数据库双向同步。在 Notion Calendar 里添加这个数据库，就能按日期查看桌宠的待办。默认关闭，不开启时桌宠行为与原来完全相同。

1. **准备数据库**：在 Notion 新建一个数据库，至少包含三个属性：「名称」（标题）、「日期」（日期，可以包含时间）、「完成」（勾选框）。属性名可以在配置里改。
2. **创建令牌**：打开 notion.so/developers/tokens 新建个人访问令牌，它按你本人的权限访问内容。也可以创建内部集成，再在数据库右上角「连接」中把数据库分享给它。
3. **保存令牌**：在仓库根目录运行 `python -m src.services.notion_setup`，粘贴令牌（输入不会显示）。令牌只保存在本机：Windows 用当前用户的 DPAPI 加密后存在应用数据目录；其他平台需要先 `pip install keyring`。也可以改用环境变量 `DIGITMAID_NOTION_TOKEN`。令牌不会写进配置文件或仓库。
4. **填写个人配置**：把 `config/private.example.yaml` 复制为 `config/private.yaml`，在 `notion_sync` 中填入 `database_id`（数据库网址里 `?v=` 之前的 32 位 ID），把 `enabled` 改为 `true`，然后重启桌宠。运行 `python -m src.services.notion_setup --check` 可以检查连接和字段。

> **个人信息只放在 `config/private.yaml`。** 这个文件已写入 `.gitignore`，不会提交到 GitHub，打包时也会被排除；仓库里只有不含个人信息的模板 `config/private.example.yaml`。以后新增的个人设置（数据库 ID、个人路径等）同样写在 `private.yaml`，令牌则只存本机加密存储。

同步规则：

- 默认每 5 分钟同步一次（`interval_minutes`），关闭待办面板后也会立即同步一次。待办面板打开期间不会同步，避免覆盖正在编辑的内容。
- 桌宠里的新增、完成、删除会同步到 Notion，删除的页面进入 Notion 回收站。Notion 里新增带日期的页面、改日期或勾选完成，也会同步回桌宠。
- 桌宠用「日期 + 时间 + 正文」识别一条待办。在桌宠里修改正文、时间或日期后，Notion 中会删除旧页面、新建一个页面。
- 两边同时改了同一条时，以最后修改的一方为准。
- Notion 中没有日期的页面不参与同步；把已同步页面的日期清空，相当于在桌宠里删除这条待办。
- 网络失败只提示一次，之后会自动重试，不影响本地使用。同步记录保存在 `notion_sync_state.json`（与 `todo_items.json` 在同一目录），删除它后会按内容重新关联，不会产生重复事项。

### AI 对话（可选）

桌宠可以接入大模型聊天和自主行动，默认使用 DeepSeek。

1. **准备密钥**：在 DeepSeek 开放平台创建 API Key。
2. **保存密钥**：右键桌宠，`设置 → AI 设置 → 设置密钥`，粘贴后点「保存」。密钥只保存在本机（Windows 用 DPAPI 加密，其他平台用系统钥匙串，需要 `pip install keyring`），也可以用环境变量 `DIGITMAID_LLM_API_KEY` 提供；同一个窗口里的「删除已保存」可以清除。
3. **对话模式**：点菜单最前面的「对话」，屏幕中央会出现长条输入框。Enter 发送、Shift+Enter 换行、Esc 或 × 退出；桌宠先托腮思考，再在头顶气泡里逐字说出回复并做动作，输入框上方保留最近几轮记录。按住卡片空白处可以拖动，位置会记住，双击空白处回到屏幕中央；右上角的太阳／月亮按钮一键切换深色和浅色，头顶气泡同步换色。点击气泡可以立即显示全文，再点一次关闭。对话模式打开期间她不会自己行动。你让她「去左边」「去旁边」「过来」「回中间」时，她会真的走到那个位置再停下。
4. **自主行动**：平均每 12 分钟（有随机浮动）由模型结合时间、待办和你多久没理她，决定散步、坐下、打瞌睡或做个表情，大多数时候不说话；自主开口至少间隔 45 分钟，回答你的话不受限制。23:30–08:00 安静时段、桌宠被拖动或菜单、待办面板打开时不行动。`设置 → AI 设置` 里可以随时关闭或重新开启，也能查看连接状态。
5. **角色设定**：性格、说话方式和行为习惯写在 `config/agent.md`，可以直接修改；打包版在 exe 旁边放一份 `agent.md` 即可覆盖内置设定。输出格式和动作清单由程序追加，改设定不会影响解析。

#### 和维维美一起玩

维维美沿用愚人节「绝对主角」的形象，默认称呼你「博士」。想换称呼可以在 `ai.persona` 里写「叫我队长」。试着说「给我发个炸毛的表情」或者「我赢了三把，你还敢来吗？」。

对话气泡和聊天记录会显示同一张贴纸。6 张静态图片来自 [PRTS「表情套组」中的维维美](https://prts.wiki/w/表情套组#特殊获取)，对应「维维美的照片集」，顺序保存在 `resource/wisdel/stickers/vivi-1.png` 到 `vivi-6.png`。游戏美术归原权利方所有。大笑、得意、炸毛、震惊、轻哼、冒汗是本项目给模型使用的选图提示。模型只需给出表情代号，桌宠只读取本地套组。自动搭话和系统提醒不附图。

选择支持工具调用的模型和接口。点输入框上方的玩法按钮会填入示例，你可以改好再发送。执行后看对话记录里的 ✓ 或 × 就能知道工具是否成功。若只有口头回复，请检查工具权限和接口是否支持工具调用。

| 可以这样说 | 实际效果 | `ai.tools` 开关 |
| --- | --- | --- |
| 走到中间，转身、欢呼，再坐下 | 按顺序做 1～8 个动作，走到位再继续，演完回到待机 | `performance` |
| 跟着我的鼠标跑 30 秒 | 在当前屏幕横向跟随 1～120 秒，默认 20 秒。鼠标位置仅用于本机移动 | `performance` |
| 陪我猜拳，我出布 | 本机随机出拳，记录本次启动以来的胜负和平局 | `games` |
| 掷两枚二十面骰子 / 抛个硬币 / 从拉面、盖饭、饺子中抽一个 | 本机随机抽取。支持 1～10 枚 2～100 面骰子，抽签可给 2～20 个选项 | `games` |
| 专注 25 分钟，到点提醒我起来走走 | 同时保留一个 1 秒到 3 小时的倒计时。计时中暂停 AI 自主搭话，到点显示提醒气泡 | `focus_timer` |

点击桌宠或对话框里的停止按钮可立即停止表演或跟随。对话框显示进度，也能直接暂停、继续或取消计时。这些按钮在本机生效。关闭对话框后计时继续，退出桌宠则清空计时和战绩。长期提醒请用待办。

#### 配置

在 `config/private.yaml` 的 `ai` 段调整行为，参考 `config/private.example.yaml`。把不需要的开关改为 `false` 并重启桌宠，对应工具和玩法入口会一起关闭。

| 字段 | 作用 | 默认 |
| --- | --- | --- |
| `enabled` | 写 `false` 彻底关闭，不发任何请求 | `true`（保存密钥后生效） |
| `base_url` / `model` | 接口地址与模型名，换服务商只改这两项；远程地址必须是 https | DeepSeek、`deepseek-v4-flash` |
| `proactive_minutes` | 自主行动的平均间隔，`0` 表示关闭自主行动 | 12 |
| `speak_cooldown_minutes` | 自主开口的最短间隔，期间只做动作；`0` 表示不限制 | 45 |
| `quiet_hours` | 不自主行动的时段，可跨零点，留空表示不限制 | `23:30-08:00` |
| `share_todos` | 是否把待办标题发给模型 | `true` |
| `persona` | 追加在 `agent.md` 之后的个人设定，例如称呼、口癖 | 空 |
| `stickers` | 允许对话回复附带维维美表情。设为 `false` 不影响桌宠动作 | `true` |
| `tools.*` | `web_search`、`todo_read`、`todo_write`、`todo_delete`、`confirm_todo_delete`、`open_app`、`screenshot`、`performance`、`games`、`focus_timer` | 均为 `true` |
| `web_search.*` | 免 Key 搜索配置：`provider`（`auto` 优先 Bing 回退 DuckDuckGo）、`max_results`、`timeout_seconds` | `auto` / 5 / 12 |

每次请求会把当前时间、今天未完成和已过期的待办标题、最近几轮对话和工具回执发给所配置的模型服务。`share_todos: false` 会关闭待办标题共享和所有待办工具。**仅在主人主动对话时**开放已启用的工具，包括上述玩法、联网搜索、读网页、日程增删改查、启动菜单里已配置的应用和截屏。删除日程前默认弹窗确认，后台自主行动不会调用任何工具。

### Codex 状态桥接

默认状态文件为系统应用数据目录下的 `codex_status.json`。也可在启动 Digit Maid 前设置：

Codex 状态气泡会显示约 8 秒，普通操作提示仍保持约 2 秒，便于阅读较长的任务状态。

```bash
# PowerShell
$env:DIGITMAID_CODEX_STATUS_PATH = "D:\path\to\codex_status.json"

# bash/zsh
export DIGITMAID_CODEX_STATUS_PATH="/path/to/codex_status.json"
```

状态文件示例：

```json
{
  "task": "更新桌宠",
  "status": "运行中",
  "step": "执行测试",
  "detail": "安全检查已完成",
  "updated_at": "2026-08-31 12:00:00"
}
```

## 配置

所有可编辑配置集中在 `config/`：

- `menu.yaml`：定义 APP/TOOL 分类、内置工具动作和跨平台启动路径。
- `private.yaml`：**个人配置，只在本机，不上传 GitHub、不打包**。放自己电脑上的软件安装路径（`menus` 段，启动时并入 `menu.yaml`，同名启动项优先尝试这里的路径）和 Notion 同步设置。首次使用时把模板 `private.example.yaml` 复制为 `private.yaml` 再修改。打包后的 exe 不含这个文件，需要把 `private.yaml` 放在 exe 所在的文件夹。
- `maid_animations.yaml`：动作素材、循环方式、下落和待机默认值。
- `dialog_style.yaml`：菜单模式与可选原始按钮贴图。统一配色在 `src/ui/theme/` 中维护。
- `todo.yaml`：DDL 桌面保护时间 `n`、弹窗提醒时间 `m` 和稍后提醒分钟数 `p`。

`config/todo.yaml` 位于仓库根目录的配置文件夹，并会随发布包一起打包。当前仓库中的配置为：提前 1 小时禁止贴边隐藏（`n`）、提前 0.5 小时即 30 分钟开始弹窗（`m`）、点击稍后提醒后等待 10 分钟（`p`）。运行时以读取到的有效 YAML 配置为准，修改后重启 Digit Maid 生效；当天已经超时但尚未完成的事项仍会提醒，到午夜自动退出临期范围。

程序还保留了独立的兜底默认值：`n=2 小时`、`m=1 小时`、`p=30 分钟`，用于相应参数缺失或数值非法时回退，并不代表当前仓库配置。单个参数回退不会覆盖其他有效参数；YAML 结构或语法错误会单独报错。

### 管理 APP 与 TOOL

编辑 `config/menu.yaml`：

```yaml
menus:
  APP:
    开发:
      我的编辑器:
        launch:
          - 'C:\Program Files\Editor\editor.exe'
          - /Applications/Editor.app
          - editor
    GAME:
      Steam:
        launch:
          - 'C:\Program Files (x86)\Steam\steam.exe'
          - /Applications/Steam.app
          - steam

  TOOL:
    系统工具:
      截图:
        action: screenshot
      控制移动:
        action: keyboard_control
    网络:
      VPN:
        launch:
          - 'D:\Tools\VPN\vpn.exe'
```

`APP` 和 `TOOL` 是完全独立的菜单树，普通映射表示分类，最多嵌套 4 层：

- `launch` 表示外部启动项，既可用于 APP，也可用于 VPN 等 TOOL；其中的路径会进入统一安全白名单。
- `action` 表示内置工具，目前支持 `screenshot`、`keyboard_control` 和 `codex_status`，只能放在 TOOL。
- 所有 `launch` 项的名称必须全局唯一，避免不同分类指向不明确的启动目标。
- YAML 列表的短横线后必须保留一个空格，例如 `- D:\Tools\app.exe`；格式错误会在桌宠对话中显示具体原因。

上例分别生成 `APP -> 开发 -> 我的编辑器`、`APP -> GAME -> Steam`、`TOOL -> 系统工具` 和 `TOOL -> 网络 -> VPN`。

程序不会把未配置的文本当作命令执行，候选路径也不会通过 shell 解释。列表菜单和圆形菜单都在每次打开时重新读取配置，修改后无需改代码或重启程序。

### 修改动画

动作优先使用 `sprite_dir` 下 Spine 渲染的高清精灵图（写动作名，不带扩展名），也可以写 `base_dir` 里的 `.gif` 文件名作为补充。两类素材都必须位于仓库的 `resource/` 目录内；逗号分隔多个素材时每次随机选一个：

```yaml
sprite_dir: resource/wisdel/hd
base_dir: resource/wisdel/皮肤素材/可用素材
fall_mode: smooth
idle_mode: default

actions:
  idle: idle, idle, smile
  special: special, cheer, angry, shout
  hide: hide.gif

loops:
  idle: true
  special: false
```

用户在界面中修改的下落、待机和缩放设置会通过 `QSettings` 保存，并优先于配置文件默认值。

新增或修改高清动作：编辑 `Others/tools/spine_render/wisdel_build.json`（选择 Spine 动画、表情、帧率和缩放），再运行 `Others/tools/spine_render/render_spine.py render` 重新生成 `resource/wisdel/hd/`。渲染需要本机浏览器和 spine-ts 3.8 运行库（只在本机下载，不提交到仓库），以及 `pip install pillow`。

## 界面风格与自定义

菜单保留项目原来的图片和文字描边。待办使用银白背景，未完成事项以半透明红色背景与边框强调，完成事项保留灰色底和删除线。窗口标题区使用项目自带的角色图，正文保持常规字重；周末维持深红色，选中日期使用白字。月份下拉菜单和年份输入框均使用白底深色文字。

日历选择器预览：[月份下拉](images/vivi-calendar-months.png)、[年份输入](images/vivi-calendar-year.png)。

`config/dialog_style.yaml` 的常用配置：

| 字段 | 默认值 | 作用 |
| --- | --- | --- |
| `menu_style` | `circular` | `circular` 为环形菜单，`list` 为列表菜单 |
| `circular_button_mode` | `image` | 默认使用原始图片；`default` 可选矢量按钮 |
| `circular_btn_select/quit/off` | 原资源路径 | 图片模式所用素材 |
| `outline_button_text` | `true` | 保留图片菜单原有的文字描边 |
| `outline_dialog_bubble` | `false` | 对话卡片的加深边框 |

截图和数值输入窗口使用统一卡片，不再从旧背景图片拉伸生成窗口。历史配置中的 `background`、`btn_*_normal/hover/pressed` 和 `outline_dialog_text` 不再参与工具窗口排版。

![桌宠菜单与对话](images/vivi-desktop.png)

普通操作消息约显示 2 秒，Codex 状态约显示 8 秒。长消息限制卡片高度并提供滚动；气泡会跟随桌宠所在屏幕，关闭后释放跟随计时器。环形菜单始终以桌宠为圆心：靠边时朝屏幕内部展开，靠角落时收拢扇形并增加按钮间距所需的半径，空间不足时再适当缩小按钮，不再整体平移菜单。

## 数据备份与常见问题

- **数据在哪里？** 以 Qt 的 `QStandardPaths.AppDataLocation` 为准，源码启动与打包程序可能因应用名不同而使用不同目录。不要直接删除 AppData。可在仓库根目录运行以下只读命令定位：

  ```bash
  python -c "from src.function.todo_store import get_todo_data_path; print(get_todo_data_path())"
  ```

- **迁移待办**：先退出桌宠，备份原目录中的 `todo_items.json`，再复制到目标运行方式对应的数据目录。不要在程序运行时手工覆盖。
- **保存失败**：检查数据目录权限和磁盘空间。不要删掉原 JSON 重试；损坏、超大文件会原样保留，方便恢复。
- **贴边隐藏突然不可用**：检查是否有临期待办进入 n 小时保护区；完成事项或截止日跨过午夜后会退出保护。
- **配置改了没生效**：菜单每次打开重新加载；提醒阈值和动画配置修改后重启。打包程序配置位置见下文。
- **日历里的颜色和圆点**：深红是周末日期，深红圆角底白字是当前选中日期，浅琥珀底是今天；日期下方的红点表示当天还有未完成待办，灰点表示当天事项已全部完成。
- **Linux 中文缺字**：安装系统中文字体，例如 Noto Sans CJK；其他平台使用微软雅黑或苹方。
- **第二次启动直接退出**：单实例锁检测到已有桌宠，请先退出旧进程。
- **提醒无法关闭**：这是待办设计，只能完成或稍后提醒；程序整体退出不受影响。

## 打包配置的位置

所有源代码配置都在仓库根目录 `config/`，开发时不依赖当前工作目录。三个 spec 将 `config/` 与 `resource/` 一同打包。

Windows 当前使用 PyInstaller 单文件 EXE：运行时配置会解压到临时资源目录，因此修改源码配置后需重新打包；不要把临时解压目录当成持久设置目录。macOS/Linux 包的配置随 bundle 一同发布。待办 JSON 与这些只读资源分开保存。

构建入口与平台说明见 [下载指南](DOWNLOAD_GUIDE.md)；代码维护、验证命令及目录责任见 [维护指南](ARCHITECTURE.md)。
