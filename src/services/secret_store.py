"""令牌和 API Key 只保存在本机：优先环境变量，其次系统加密存储，绝不写入仓库配置。

Windows 使用当前用户的 DPAPI 加密后存放在应用数据目录；其他平台在安装了 keyring 时使用系统钥匙串。
每种凭据用一个 SecretSpec 描述，新增凭据只需再声明一个常量。
"""

import base64
import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path

KEYRING_SERVICE = "DigitMaid"


@dataclass(frozen=True)
class SecretSpec:
    env_var: str
    keyring_user: str
    filename: str
    label: str


NOTION_TOKEN = SecretSpec("DIGITMAID_NOTION_TOKEN", "notion-token", "notion_token.dpapi", "Notion 令牌")
LLM_API_KEY = SecretSpec("DIGITMAID_LLM_API_KEY", "llm-api-key", "llm_api_key.dpapi", "AI 接口密钥")


class CredentialError(RuntimeError):
    pass


def _secret_file(data_dir, spec):
    return Path(data_dir) / spec.filename


if sys.platform == "win32":
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _dpapi(data, protect):
        source = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
        target = _Blob()
        crypt32 = ctypes.windll.crypt32
        call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        if not call(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)):
            raise CredentialError("Windows 凭据加密/解密失败")
        try:
            return ctypes.string_at(target.pbData, target.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(target.pbData)


def _keyring():
    try:
        import keyring  # 可选依赖
    except ImportError:
        return None
    return keyring


def load_secret(data_dir, spec):
    value = os.environ.get(spec.env_var, "").strip()
    if value:
        return value
    if sys.platform == "win32":
        path = _secret_file(data_dir, spec)
        if path.is_file():
            try:
                return _dpapi(base64.b64decode(path.read_bytes()), protect=False).decode("utf-8")
            except (CredentialError, ValueError, OSError):
                return None
        return None
    keyring = _keyring()
    if keyring is not None:
        try:
            return keyring.get_password(KEYRING_SERVICE, spec.keyring_user)
        except Exception:  # 钥匙串后端缺失时按未配置处理
            return None
    return None


def save_secret(data_dir, spec, value):
    value = value.strip()
    if not value:
        raise CredentialError(f"{spec.label}不能为空")
    if sys.platform == "win32":
        path = _secret_file(data_dir, spec)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64encode(_dpapi(value.encode("utf-8"), protect=True)))
        return str(path)
    keyring = _keyring()
    if keyring is None:
        raise CredentialError(f"当前平台需要 `pip install keyring`，或改用环境变量 {spec.env_var}")
    keyring.set_password(KEYRING_SERVICE, spec.keyring_user, value)
    return "系统钥匙串"


def delete_secret(data_dir, spec):
    if sys.platform == "win32":
        _secret_file(data_dir, spec).unlink(missing_ok=True)
        return
    keyring = _keyring()
    if keyring is not None:
        try:
            keyring.delete_password(KEYRING_SERVICE, spec.keyring_user)
        except Exception:
            pass
