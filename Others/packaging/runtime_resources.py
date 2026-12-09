"""三个平台的 PyInstaller spec 共用的打包清单：只收运行时需要的资源和配置。"""

from pathlib import Path

# Spine 骨骼源文件只供 Others/tools/spine_render 重新渲染，运行时用不到。
SPINE_SOURCES = {"基建", "正面"}


def runtime_datas(repo_root):
    repo_root = Path(repo_root)
    resource_root = repo_root / "resource"
    animation_config = (repo_root / "config" / "maid_animations.yaml").read_text(encoding="utf-8")
    datas = []
    for path in sorted(resource_root.rglob("*")):
        relative = path.relative_to(resource_root)
        if not path.is_file() or SPINE_SOURCES & set(relative.parts):
            continue
        # 动作已改用 resource/wisdel/hd 的精灵图；GIF 只打包动作配置里仍引用的文件。
        if path.suffix.lower() == ".gif" and path.name not in animation_config:
            continue
        datas.append((str(path), str(Path("resource") / relative.parent)))
    datas += [(str(path), "config") for path in sorted((repo_root / "config").iterdir()) if is_shippable_config(path)]
    return datas


def is_shippable_config(path):
    """只打包 .yaml 配置和 AI 角色设定 agent.md。个人配置及其各种变体（大小写、.yml、备份）一律排除，只放行模板。"""
    name = path.name.lower()
    if not path.is_file():
        return False
    if name == "agent.md":
        return True
    if not name.endswith(".yaml"):
        return False
    return not name.startswith("private") or name == "private.example.yaml"


# 运行时不需要、但会被环境里的可选依赖顺带拉进来的大包（例如 pygments → PIL → numpy/MKL，
# 在 conda 环境里能让安装包膨胀 100 MB 以上）。
RUNTIME_EXCLUDES = ["numpy", "PIL", "matplotlib", "scipy", "pandas", "tkinter"]
