"""Notion 令牌只保存在本机：优先环境变量，其次系统加密存储，绝不写入仓库配置。

Windows 使用当前用户的 DPAPI 加密后存放在应用数据目录；其他平台在安装了 keyring 时使用系统钥匙串。
"""

import base64
import ctypes
import os
import sys
from pathlib import Path

ENV_VAR = "DIGITMAID_NOTION_TOKEN"
KEYRING_SERVICE = "DigitMaid"
KEYRING_USER = "notion-token"
TOKEN_FILENAME = "notion_token.dpapi"


class CredentialError(RuntimeError):
    pass


def _token_file(data_dir):
    return Path(data_dir) / TOKEN_FILENAME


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


def load_token(data_dir):
    token = os.environ.get(ENV_VAR, "").strip()
    if token:
        return token
    if sys.platform == "win32":
        path = _token_file(data_dir)
        if path.is_file():
            try:
                return _dpapi(base64.b64decode(path.read_bytes()), protect=False).decode("utf-8")
            except (CredentialError, ValueError, OSError):
                return None
        return None
    keyring = _keyring()
    if keyring is not None:
        try:
            return keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        except Exception:  # 钥匙串后端缺失时按未配置处理
            return None
    return None


def save_token(data_dir, token):
    token = token.strip()
    if not token:
        raise CredentialError("令牌不能为空")
    if sys.platform == "win32":
        path = _token_file(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64encode(_dpapi(token.encode("utf-8"), protect=True)))
        return str(path)
    keyring = _keyring()
    if keyring is None:
        raise CredentialError(f"当前平台需要 `pip install keyring`，或改用环境变量 {ENV_VAR}")
    keyring.set_password(KEYRING_SERVICE, KEYRING_USER, token)
    return "系统钥匙串"


def delete_token(data_dir):
    if sys.platform == "win32":
        _token_file(data_dir).unlink(missing_ok=True)
        return
    keyring = _keyring()
    if keyring is not None:
        try:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
        except Exception:
            pass
