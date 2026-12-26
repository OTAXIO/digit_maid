"""Safe YAML loading plus schema validation for user-editable configuration."""

from __future__ import annotations

from copy import deepcopy
import math
import sys
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from src.config.base import clean_scalar, load_yaml_mapping, read_bundled_text
from src.core.paths import config_path, resource_path, runtime_root
from src.domain.companion_tools import DEFAULT_TOOL_PERMISSIONS


ALLOWED_FALL_MODES = {"smooth", "direct", "none"}
ALLOWED_IDLE_MODES = {"default", "sport", "lazy"}

DEFAULT_ANIMATION_CONFIG = {
    # sprite_dir：Spine 渲染出的高清精灵图（animations.json）；base_dir：GIF 素材目录。
    "sprite_dir": "resource/wisdel/hd",
    "base_dir": "resource/wisdel/皮肤素材/可用素材",
    "fall_mode": "smooth",
    "idle_mode": "default",
    "smooth_fall": True,
    "actions": {},
    "loops": {},
    "animations": {},
}

DEFAULT_TODO_REMINDER_CONFIG = {
    "desktop_guard_hours": 2.0,
    "popup_reminder_hours": 1.0,
    "snooze_minutes": 30,
}


def _safe_animation_base_dir(raw_value: Any, key: str = "base_dir") -> str:
    value = clean_scalar(raw_value) or DEFAULT_ANIMATION_CONFIG[key]
    relative = Path(value.replace("\\", "/"))
    if relative.is_absolute():
        return DEFAULT_ANIMATION_CONFIG[key]

    resolved = runtime_root().joinpath(relative).resolve()
    resource_root = resource_path().resolve()
    try:
        resolved.relative_to(resource_root)
    except ValueError:
        return DEFAULT_ANIMATION_CONFIG[key]
    return relative.as_posix()


def _clean_animation_files(raw_value: Any) -> Optional[str]:
    value = clean_scalar(raw_value, max_chars=1024)
    if value is None:
        return None

    valid_names = []
    for candidate in value.split(","):
        name = candidate.strip()
        path = Path(name)
        if not name or "/" in name or "\\" in name or path.name != name:
            continue
        # 带 .gif 后缀的取 GIF 目录里的文件；不带后缀的是精灵图清单里的动作名。
        if path.suffix and path.suffix.casefold() != ".gif":
            continue
        valid_names.append(name)
    return ", ".join(valid_names) if valid_names else None


def load_animation_config(path: Optional[Path] = None) -> dict[str, Any]:
    source = path or config_path("maid_animations.yaml")
    payload = load_yaml_mapping(Path(source))
    config = deepcopy(DEFAULT_ANIMATION_CONFIG)
    config["base_dir"] = _safe_animation_base_dir(payload.get("base_dir"))
    config["sprite_dir"] = _safe_animation_base_dir(payload.get("sprite_dir"), "sprite_dir")

    fall_mode = str(payload.get("fall_mode", "")).strip().casefold()
    if fall_mode in ALLOWED_FALL_MODES:
        config["fall_mode"] = fall_mode

    idle_mode = str(payload.get("idle_mode", "")).strip().casefold()
    if idle_mode in ALLOWED_IDLE_MODES:
        config["idle_mode"] = idle_mode

    smooth_fall = payload.get("smooth_fall")
    if isinstance(smooth_fall, bool):
        config["smooth_fall"] = smooth_fall

    raw_actions = payload.get("actions", {})
    if isinstance(raw_actions, dict):
        for raw_name, raw_files in raw_actions.items():
            name = clean_scalar(raw_name, max_chars=64)
            files = _clean_animation_files(raw_files)
            if name is not None and files is not None:
                config["actions"][name] = files

    raw_loops = payload.get("loops", {})
    if isinstance(raw_loops, dict):
        for raw_name, raw_loop in raw_loops.items():
            name = clean_scalar(raw_name, max_chars=64)
            if name is not None and isinstance(raw_loop, bool):
                config["loops"][name] = raw_loop

    raw_animations = payload.get("animations", {})
    if isinstance(raw_animations, dict):
        for raw_name, raw_animation in raw_animations.items():
            name = clean_scalar(raw_name, max_chars=64)
            if name is None or not isinstance(raw_animation, dict):
                continue
            files = _clean_animation_files(raw_animation.get("file"))
            loop = raw_animation.get("loop")
            if files is not None:
                config["animations"][name] = {
                    "file": files,
                    "loop": loop if isinstance(loop, bool) else True,
                }
    return config


def load_dialog_theme(path: Optional[Path] = None) -> dict[str, str]:
    source = path or config_path("dialog_style.yaml")
    payload = load_yaml_mapping(Path(source))
    theme: dict[str, str] = {}
    for raw_key, raw_value in payload.items():
        key = clean_scalar(raw_key, max_chars=64)
        if key is None or isinstance(raw_value, (dict, list)) or raw_value is None:
            continue
        if isinstance(raw_value, bool):
            theme[key] = "true" if raw_value else "false"
        else:
            value = clean_scalar(str(raw_value))
            if value is not None:
                theme[key] = value
    return theme


def _bounded_number(value: Any, default: float, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    number = float(value)
    if not math.isfinite(number) or number < minimum or number > maximum:
        return default
    return number


def load_todo_reminder_config(path: Optional[Path] = None) -> dict[str, Any]:
    """Load the three user-facing DDL reminder thresholds.

    Invalid individual values fall back independently so one typo does not
    disable the entire reminder service. Invalid YAML still raises ConfigError
    and is reported by the application bootstrap.
    """

    source = path or config_path("todo.yaml")
    payload = load_yaml_mapping(Path(source))
    config = deepcopy(DEFAULT_TODO_REMINDER_CONFIG)
    config["desktop_guard_hours"] = _bounded_number(
        payload.get("desktop_guard_hours"),
        config["desktop_guard_hours"],
        0.0,
        24.0 * 30,
    )
    config["popup_reminder_hours"] = _bounded_number(
        payload.get("popup_reminder_hours"),
        config["popup_reminder_hours"],
        0.0,
        24.0 * 30,
    )
    config["snooze_minutes"] = int(
        _bounded_number(
            payload.get("snooze_minutes"),
            float(config["snooze_minutes"]),
            1.0,
            24.0 * 60,
        )
    )
    return config


DEFAULT_NOTION_SYNC_CONFIG = {
    "enabled": False,
    "database_id": "",
    "interval_minutes": 5,
    "title_property": "名称",
    "date_property": "日期",
    "done_property": "完成",
}


PRIVATE_CONFIG_FILENAME = "private.yaml"


def private_config_path() -> Path:
    """源码运行读 config/private.yaml；打包版读 exe 同目录的 private.yaml。

    安装包刻意不含个人配置，放在 exe 旁边便于修改，也不会随替换 exe 丢失。
    """

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / PRIVATE_CONFIG_FILENAME
    return config_path(PRIVATE_CONFIG_FILENAME)


def load_private_config(path: Optional[Path] = None) -> dict[str, Any]:
    """读取只保存在本地、不上传仓库的个人配置；文件不存在时返回空映射。

    模板见 config/private.example.yaml。数据库 ID 等个人信息只写在这里，
    令牌另存于系统加密存储，两者都不进入 Git 与安装包。
    """

    source = Path(path) if path is not None else private_config_path()
    if not source.is_file():
        return {}
    return load_yaml_mapping(source)


def load_notion_sync_config(path: Optional[Path] = None) -> dict[str, Any]:
    """读取 private.yaml 中可选的 notion_sync 段；缺失或无效时保持关闭。"""

    payload = load_private_config(path).get("notion_sync")
    config = deepcopy(DEFAULT_NOTION_SYNC_CONFIG)
    if not isinstance(payload, dict):
        return config
    config["enabled"] = payload.get("enabled") is True
    database_id = clean_scalar(payload.get("database_id"), max_chars=64) or ""
    # 接受带连字符的 UUID 或从网址里复制的 32 位十六进制 ID。
    compact = database_id.replace("-", "")
    if len(compact) == 32 and all(character in "0123456789abcdefABCDEF" for character in compact):
        config["database_id"] = compact.lower()
    config["interval_minutes"] = int(_bounded_number(
        payload.get("interval_minutes"), float(config["interval_minutes"]), 1.0, 24.0 * 60))
    for key in ("title_property", "date_property", "done_property"):
        name = clean_scalar(payload.get(key), max_chars=100)
        if name:
            config[key] = name
    if not config["database_id"]:
        config["enabled"] = False
    return config


ALLOWED_SEARCH_PROVIDERS = {"auto", "bing", "duckduckgo"}

DEFAULT_WEB_SEARCH_CONFIG = {
    "provider": "auto",
    "max_results": 5,
    "timeout_seconds": 12,
}

DEFAULT_AI_CONFIG = {
    # 在菜单里保存密钥即视为开启；写 enabled: false 可彻底关闭。
    "enabled": True,
    # 任何兼容 Anthropic Messages API 的服务都可用：换服务商只改地址和模型名。
    "base_url": "https://api.deepseek.com/anthropic",
    "model": "deepseek-v4-flash",
    "max_tokens": 400,
    "timeout_seconds": 30,
    # 追加到内置人设之后的个人设定，例如称呼、口癖。
    "persona": "",
    # 是否把今天的待办标题发给模型，用于提醒和闲聊。
    "share_todos": True,
    "stickers": True,
    "shortcuts": {},
    # 自主行动的平均间隔（分钟）：到点时由模型决定做个动作或说句话；0 表示关闭自主行动。
    "proactive_minutes": 12,
    # 自主开口的最短间隔（分钟）：冷却期内自主行动只做动作不说话；回答主人不受限制。0 表示不限制。
    "speak_cooldown_minutes": 45,
    # 安静时段内不主动搭话，格式 HH:MM-HH:MM，可跨零点。
    "quiet_hours": "23:30-08:00",
    # AI 工具权限：仅在主人主动对话时生效，后台自主行动不会调用工具。
    "tools": dict(DEFAULT_TOOL_PERMISSIONS),
    # 免 Key 联网搜索参数。
    "web_search": dict(DEFAULT_WEB_SEARCH_CONFIG),
}


def _is_allowed_base_url(url: str) -> bool:
    # 密钥会随请求发出：远程地址必须是 https，本机调试地址可以用 http。
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if not parsed.hostname:
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")


def _parse_quiet_hours(value: Any) -> Optional[str]:
    text = clean_scalar(value, max_chars=16)
    if not text or "-" not in text:
        return None
    parts = [part.strip() for part in text.split("-", 1)]
    for part in parts:
        hour, _, minute = part.partition(":")
        if not (hour.isdigit() and minute.isdigit() and int(hour) < 24 and int(minute) < 60):
            return None
    return f"{parts[0]}-{parts[1]}"


def load_ai_config(path: Optional[Path] = None) -> dict[str, Any]:
    """读取 private.yaml 中可选的 ai 段；缺失或无效字段回落默认值，接口地址不安全时保持关闭。"""

    payload = load_private_config(path).get("ai")
    config = deepcopy(DEFAULT_AI_CONFIG)
    if not isinstance(payload, dict):
        return config
    config["enabled"] = payload.get("enabled") is not False
    config["share_todos"] = payload.get("share_todos") is not False
    config["stickers"] = payload.get("stickers") is not False
    shortcuts = payload.get("shortcuts")
    if isinstance(shortcuts, dict):
        for key, value in shortcuts.items():
            label = clean_scalar(key, max_chars=24)
            command = clean_scalar(value, max_chars=500)
            if label and command:
                config["shortcuts"][label] = command
    base_url = clean_scalar(payload.get("base_url"), max_chars=300)
    if base_url is not None:
        if _is_allowed_base_url(base_url):
            # SDK 会自己拼上 /v1/messages；服务商文档常给出以 /v1 结尾的地址，这里去掉避免变成 /v1/v1。
            normalized = base_url.rstrip("/")
            if normalized.lower().endswith("/v1"):
                normalized = normalized[:-3]
            config["base_url"] = normalized
        else:
            print("ai.base_url 必须是 https 地址，AI 对话保持关闭")
            config["enabled"] = False
    model = clean_scalar(payload.get("model"), max_chars=100)
    if model:
        config["model"] = model
    config["max_tokens"] = int(_bounded_number(payload.get("max_tokens"), config["max_tokens"], 64, 4000))
    config["timeout_seconds"] = int(_bounded_number(
        payload.get("timeout_seconds"), config["timeout_seconds"], 5, 120))
    persona = payload.get("persona")
    if isinstance(persona, str):
        config["persona"] = persona.strip()[:2000]
    config["proactive_minutes"] = int(_bounded_number(
        payload.get("proactive_minutes"), config["proactive_minutes"], 0, 24 * 60))
    config["speak_cooldown_minutes"] = int(_bounded_number(
        payload.get("speak_cooldown_minutes"), config["speak_cooldown_minutes"], 0, 24 * 60))
    if "quiet_hours" in payload:
        # 写成空字符串表示全天都可以主动搭话。
        config["quiet_hours"] = _parse_quiet_hours(payload.get("quiet_hours")) or ""
    raw_tools = payload.get("tools")
    if isinstance(raw_tools, dict):
        for key in DEFAULT_TOOL_PERMISSIONS:
            if key in raw_tools and isinstance(raw_tools[key], bool):
                config["tools"][key] = raw_tools[key]
    raw_search = payload.get("web_search")
    if isinstance(raw_search, dict):
        provider = clean_scalar(raw_search.get("provider"), max_chars=32)
        if provider and provider.lower() in ALLOWED_SEARCH_PROVIDERS:
            config["web_search"]["provider"] = provider.lower()
        config["web_search"]["max_results"] = int(
            _bounded_number(raw_search.get("max_results"), float(config["web_search"]["max_results"]), 1.0, 8.0)
        )
        config["web_search"]["timeout_seconds"] = int(
            _bounded_number(
                raw_search.get("timeout_seconds"), float(config["web_search"]["timeout_seconds"]), 3.0, 30.0
            )
        )
    return config


AGENT_PROMPT_FILENAME = "agent.md"
MAX_AGENT_PROMPT_BYTES = 32 * 1024


def agent_prompt_paths() -> list[Path]:
    """打包版优先读 exe 旁边的 agent.md（便于修改人设），其次读随包附带的默认设定。"""
    paths = []
    if getattr(sys, "frozen", False):
        paths.append(Path(sys.executable).resolve().parent / AGENT_PROMPT_FILENAME)
    paths.append(config_path(AGENT_PROMPT_FILENAME))
    return paths


def load_agent_prompt(path: Optional[Path] = None) -> str:
    """读取 AI 角色设定（Markdown 原文）；文件缺失、过大或无法解码时返回空串，由调用方兜底。"""
    for candidate in [Path(path)] if path is not None else agent_prompt_paths():
        text = read_bundled_text(candidate, max_bytes=MAX_AGENT_PROMPT_BYTES)
        if text is not None:
            return text
    return ""
