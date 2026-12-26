"""Shared primitives for bounded, data-only configuration loading."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
from typing import Any, Optional

from src.config.restricted_yaml import RestrictedYamlError, load_restricted_mapping
from src.core.paths import is_bundled_path


MAX_CONFIG_BYTES = 256 * 1024

# PyInstaller --onefile 解压到 %TEMP%\_MEI... 的内置只读配置在长期运行后可能被系统清理；
# 仅缓存位于 _MEIPASS 内的文件，不影响源码热改与 exe 旁的 private.yaml / agent.md。
_BUNDLED_YAML_CACHE: dict[Path, dict[str, Any]] = {}
_BUNDLED_TEXT_CACHE: dict[Path, str] = {}


class ConfigError(ValueError):
    """Raised when a configuration file is unsafe or violates its schema."""


def clear_bundled_config_cache() -> None:
    _BUNDLED_YAML_CACHE.clear()
    _BUNDLED_TEXT_CACHE.clear()


def _cache_key(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def load_yaml_mapping(path: Path) -> dict[str, Any]:
    path = Path(path)
    bundled = is_bundled_path(path)
    key = _cache_key(path) if bundled else None
    if key is not None and key in _BUNDLED_YAML_CACHE:
        return deepcopy(_BUNDLED_YAML_CACHE[key])

    try:
        with path.open("rb") as handle:
            raw_payload = handle.read(MAX_CONFIG_BYTES + 1)
        if len(raw_payload) > MAX_CONFIG_BYTES:
            raise ConfigError(f"配置文件过大: {path}（限制 {MAX_CONFIG_BYTES} bytes）")
        # 记事本和 PowerShell 5.1 常写出带 BOM 的 UTF-8；不去掉 BOM，第一个键会带上 U+FEFF 而被静默忽略。
        text = raw_payload.decode("utf-8-sig")
        payload = load_restricted_mapping(text)
    except ConfigError:
        raise
    except (OSError, UnicodeError, RestrictedYamlError, RecursionError) as exc:
        raise ConfigError(f"YAML 配置无效 {path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise ConfigError(f"配置顶层必须是映射: {path}")
    if key is not None:
        _BUNDLED_YAML_CACHE[key] = deepcopy(payload)
    return payload


def read_bundled_text(path: Path, *, max_bytes: int) -> Optional[str]:
    """读取 UTF-8 文本；若位于 _MEIPASS 则缓存在内存，防止临时目录被清理后失效。"""
    path = Path(path)
    bundled = is_bundled_path(path)
    key = _cache_key(path) if bundled else None
    if key is not None and key in _BUNDLED_TEXT_CACHE:
        return _BUNDLED_TEXT_CACHE[key]
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if len(raw) > max_bytes:
        print(f"{path} 超过 {max_bytes // 1024} KB，已忽略")
        return None
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        print(f"{path} 不是 UTF-8 编码，已忽略")
        return None
    if key is not None:
        _BUNDLED_TEXT_CACHE[key] = text
    return text


def preload_bundled_configs() -> None:
    """在打包版刚启动时将 _MEIPASS/config 下的只读配置预热到内存。"""
    if not getattr(sys, "frozen", False):
        return
    bundle_root = getattr(sys, "_MEIPASS", None)
    if not bundle_root:
        return
    config_dir = Path(bundle_root) / "config"
    if not config_dir.is_dir():
        return
    for candidate in sorted(config_dir.iterdir()):
        if not candidate.is_file():
            continue
        lower = candidate.name.lower()
        if lower.endswith(".yaml"):
            try:
                load_yaml_mapping(candidate)
            except ConfigError:
                continue
        elif lower == "agent.md":
            read_bundled_text(candidate, max_bytes=32 * 1024)


def clean_scalar(value: Any, *, max_chars: int = 4096) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_chars or any(ord(char) < 32 for char in cleaned):
        return None
    return cleaned
