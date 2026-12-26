# 参与开发

## 环境

```powershell
python -m pip install -r requirements.txt
python -m pip install ruff pre-commit
pre-commit install          # 提交前自动跑 ruff 和基础检查
python -m src               # 启动桌宠
```

个人配置写在 `config/private.yaml`（已被 `.gitignore` 忽略，pre-commit 也会拦截），模板见 `config/private.example.yaml`。令牌和 API Key 只通过程序内的设置入口保存到本机，不写进任何被跟踪的文件。

## 分支

`main` 受保护，只接受 PR 合并。从最新的 `main` 开分支，按用途加前缀：

| 前缀 | 用途 | 例子 |
| --- | --- | --- |
| `feat/` | 新功能 | `feat/pet-visual-ai` |
| `fix/` | 修 bug | `fix/drag-offscreen` |
| `chore/` | 构建、CI、依赖、清理 | `chore/ruff` |
| `docs/` | 只改文档 | `docs/user-guide` |

用 worktree 并行开发时，每个分支一个目录，合并后用 `git worktree remove <路径>` 和 `git branch -d <分支>` 清理。

## 提交信息

遵循 [Conventional Commits](https://www.conventionalcommits.org/zh-hans/)：`<类型>: <一句话说明>`，类型用 `feat`、`fix`、`chore`、`docs`、`refactor`、`test`、`ci`、`build`。一个提交只做一件事，正文说明"为什么"。

## 提交 PR 前

```powershell
ruff check .
$env:QT_QPA_PLATFORM = "offscreen"; python -m unittest discover -s tests
```

CI 会在 Ubuntu 和 Windows 上跑同样的检查。涉及界面的改动请在 PR 里附截图。

## 素材

`resource/wisdel/hd/` 下的精灵图由 `Others/tools/spine_render/` 从 Spine 骨骼重新渲染生成，修改动作时改 `wisdel_build.json` 再重新渲染，不要手工编辑图片。渲染工具需要的 spine-ts 运行库只在本机下载，不提交到仓库。
