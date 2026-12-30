"""密钥存储、会话令牌与脱敏工具。

Windows 上用 DPAPI（CryptProtectData）加密 API Key；非 Windows / 测试
通过 `set_key_store()` 注入假实现或使用 base64 占位（前缀 b64:）。
解密失败（换用户/换机器/数据损坏）统一返回 None，由上层提示重填，
不抛异常卡死设置页。
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hmac
import os
import secrets
import sys
import threading
import time
from typing import Protocol

DPAPI_PREFIX = "dpapi:"
B64_PREFIX = "b64:"
SESSION_ENV = "ET_SESSION_TOKEN"
SESSION_COOKIE = "et_session"
# 一次性登录码（桌面窗口首次打开用）：短 TTL、单次消费，不进 URL 历史/命令行
LOGIN_CODE_TTL = 120.0
_login_codes: dict[str, float] = {}
_login_lock = threading.Lock()


def issue_login_code() -> str:
    code = secrets.token_urlsafe(24)
    with _login_lock:
        now = time.time()
        for key in [k for k, exp in _login_codes.items() if exp < now]:
            _login_codes.pop(key, None)
        _login_codes[code] = now + LOGIN_CODE_TTL
    return code


def consume_login_code(code: str) -> bool:
    if not code:
        return False
    with _login_lock:
        exp = _login_codes.pop(code, None)
    return bool(exp is not None and exp >= time.time())


class KeyDecryptError(RuntimeError):
    pass


class KeyStore(Protocol):
    name: str

    def protect(self, plain: str) -> str: ...

    def unprotect(self, token: str) -> str: ...


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


class WindowsDPAPIKeyStore:
    """Windows DPAPI（当前用户范围）。"""

    name = "dpapi"
    # 保留旧熵值，确保改名后已保存的 Key 仍可解密
    _ENTROPY = b"EnglishTrainer.v1"

    @staticmethod
    def _blob(data: bytes) -> _DataBlob:
        buf = ctypes.create_string_buffer(data, len(data))
        return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    def protect(self, plain: str) -> str:
        raw = plain.encode("utf-8")
        blob_in = self._blob(raw)
        blob_ent = self._blob(self._ENTROPY)
        blob_out = _DataBlob()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), "EnglishTrainer", ctypes.byref(blob_ent),
            None, None, 0, ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError("CryptProtectData failed")
        try:
            encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")

    def unprotect(self, token: str) -> str:
        payload = token[len(DPAPI_PREFIX):]
        try:
            encrypted = base64.b64decode(payload)
        except Exception as exc:
            raise KeyDecryptError("密文格式损坏") from exc
        blob_in = self._blob(encrypted)
        blob_ent = self._blob(self._ENTROPY)
        blob_out = _DataBlob()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, ctypes.byref(blob_ent),
            None, None, 0, ctypes.byref(blob_out),
        )
        if not ok:
            raise KeyDecryptError("DPAPI 解密失败（更换了用户或机器）")
        try:
            raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return raw.decode("utf-8")


class Base64KeyStore:
    """非 Windows 占位实现：仅做编码不做加密，界面会提示非安全存储。"""

    name = "b64"

    def protect(self, plain: str) -> str:
        return B64_PREFIX + base64.b64encode(plain.encode("utf-8")).decode("ascii")

    def unprotect(self, token: str) -> str:
        if not token.startswith(B64_PREFIX):
            raise KeyDecryptError("未知密文格式")
        try:
            return base64.b64decode(token[len(B64_PREFIX):]).decode("utf-8")
        except Exception as exc:
            raise KeyDecryptError("密文损坏") from exc


class PlainKeyStore:
    """测试用：明文前缀，便于断言。"""

    name = "plain"

    def protect(self, plain: str) -> str:
        return "plain:" + plain

    def unprotect(self, token: str) -> str:
        if not token.startswith("plain:"):
            raise KeyDecryptError("未知密文格式")
        return token[len("plain:"):]


def _default_store() -> KeyStore:
    if sys.platform == "win32":
        return WindowsDPAPIKeyStore()
    return Base64KeyStore()


_store: KeyStore = _default_store()


def set_key_store(store: KeyStore) -> None:
    """注入实现（测试或非 Windows 环境）。"""
    global _store
    _store = store


def get_key_store() -> KeyStore:
    return _store


def encrypt_key(plain: str) -> str:
    """空串保持为空；其余用当前 KeyStore 加密并带前缀。"""
    plain = plain or ""
    if not plain:
        return ""
    return _store.protect(plain)


def decrypt_key(stored: str) -> str | None:
    """解密；任何失败返回 None，交给调用方提示重新填写。"""
    if not stored:
        return None
    if stored.startswith("plain:"):
        # 仅测试/非 Windows 的 PlainKeyStore 允许；生产 DPAPI 环境拒绝明文前缀
        if isinstance(_store, PlainKeyStore):
            return stored[len("plain:"):]
        return None
    try:
        if stored.startswith(DPAPI_PREFIX) and not isinstance(_store, WindowsDPAPIKeyStore):
            # 从 Windows 迁移过来的密文在非 Windows 上无法解
            return None
        return _store.unprotect(stored)
    except Exception:
        return None


def stored_key(stored: str) -> tuple[str, str]:
    """返回 (可用的明文 Key, 状态)。

    状态：empty（未配置）、ok（解密成功）、unreadable（换用户/换机器/密文损坏）。
    unreadable 时调用方应展示 has_key: False 并提示重新填写，而不是抛异常。
    """
    if not stored:
        return "", "empty"
    plain = decrypt_key(stored)
    if plain is None:
        return "", "unreadable"
    return plain, "ok"


def mask_key(plain: str) -> str:
    if not plain:
        return ""
    if len(plain) <= 8:
        return "•" * len(plain)
    return "•" * min(max(len(plain) - 4, 4), 8) + plain[-4:]


def new_token() -> str:
    return secrets.token_urlsafe(32)


def tokens_equal(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def session_token() -> str:
    """当前进程会话令牌。打包启动器会写入 ET_SESSION_TOKEN。"""
    return os.environ.get(SESSION_ENV, "")


def redact(text: str, limit: int = 400) -> str:
    """把可能出现的 key/Authorization 片段替换掉，日志与审计用。

    覆盖：Authorization 任意 scheme、JSON/键值对形式的 api_key/key/token/secret、
    带引号的值、URL 里的 userinfo、常见厂商 Key 前缀。
    """
    if not text:
        return ""
    import re

    out = str(text)
    # 1) JSON 形式: "api_key": "xxx" / 'token': 'xxx'
    out = re.sub(
        r'(?i)(["\']?(?:api[_-]?key|access[_-]?token|secret|authorization|password)["\']?\s*[:=]\s*)(["\'])([^"\']+)\2',
        r"\1\2***\2",
        out,
    )
    # 2) 非引号键值: api_key=xxx / token: xxx
    out = re.sub(
        r"(?i)((?:api[_-]?key|access[_-]?token|secret|authorization|password)\s*[:=]\s*)[^\s,;\"']+",
        r"\1***",
        out,
    )
    # 3) Authorization 任意 scheme（Bearer/Basic/Token）
    out = re.sub(
        r"(?i)(authorization\s*[:=]\s*[a-z]+\s+)[^\s,;\"']+", r"\1***", out
    )
    # 4) URL userinfo: http://user:pass@host
    out = re.sub(r"(?i)(https?://)[^/\s:@]+:[^/\s@]+@", r"\1***:***@", out)
    # 5) 常见 Key 前缀
    out = re.sub(r"\bsk-[A-Za-z0-9_\-]{8,}", "sk-***", out)
    out = re.sub(r"\bAIza[0-9A-Za-z_\-]{10,}", "AIza***", out)
    out = re.sub(r"\bgh[pousr]_[A-Za-z0-9]{16,}", "gh*_***", out)
    return out[:limit]
