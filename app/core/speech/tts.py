"""朗读引擎：Windows SAPI 离线优先；edge-tts 仅在已安装且明确启用时使用。

打包版默认使用 SAPI（`System.Speech` 通过隐藏窗口的 PowerShell 调用），
不依赖联网，也不随包分发 edge-tts。中文版 Windows 如果没装英文语音，
`sapi_voices()` 会返回空或中文音色，此时 `pick_english_voice()` 返回 None，
接口给出可操作提示（安装英语语音包或切换在线朗读）。

所有子进程调用统一使用 CREATE_NO_WINDOW + SW_HIDE，避免桌面窗口模式下
反复弹出黑色命令行窗口。
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import config


class TTSError(RuntimeError):
    pass


def _is_windows() -> bool:
    """独立的平台判断，便于测试 monkeypatch 而不改全局 sys.platform。"""
    return sys.platform == "win32"


def _no_window_kwargs() -> dict:
    """Windows 下禁止子进程弹出控制台窗口（CREATE_NO_WINDOW + STARTUPINFO）。"""
    if not _is_windows() or not hasattr(subprocess, "STARTUPINFO"):
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        "startupinfo": startupinfo,
    }


def _powershell_exe() -> str:
    """优先用系统自带 Windows PowerShell 的绝对路径，避免冻结环境下 PATH 解析异常。"""
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else "powershell"


def child_env() -> dict:
    """给子进程（PowerShell）准备干净的环境。

    PyInstaller 运行时会把自己的 `_internal`（含 VCRUNTIME / api-ms-win 等 DLL）
    塞到 PATH 最前面；PowerShell 子进程继承该 PATH 后可能加载打包目录里的
    不兼容 DLL 而以 -1 退出。这里去掉冻结目录条目与 PYTHON* 变量。
    """
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    # 纵深防御：本地服务会话令牌不传给子进程
    env.pop("ET_SESSION_TOKEN", None)
    base = getattr(sys, "_MEIPASS", None)
    if base:
        try:
            base_norm = os.path.normcase(os.path.abspath(base))
            parts = env.get("PATH", "").split(os.pathsep)
            kept = []
            for p in parts:
                if not p:
                    continue
                pn = os.path.normcase(os.path.abspath(p))
                if pn == base_norm or pn.startswith(base_norm + os.sep):
                    continue
                kept.append(p)
            env["PATH"] = os.pathsep.join(kept)
        except Exception:
            pass
    return env


def _key(text: str, voice: str, rate: int) -> str:
    """无歧义缓存键：JSON 数组编码后哈希，避免 | 拼接造成碰撞。"""
    raw = json.dumps([text.strip().lower(), str(voice), int(rate)], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def cache_path(text: str, voice: str, rate: int) -> Path:
    config.ensure_dirs()
    return config.TTS_DIR / f"{_key(text, voice, rate)}.mp3"


def _run_async(coro):
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    if not in_loop:
        return asyncio.run(coro)
    # 已在事件循环里：开新线程跑，避免嵌套循环
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(coro)).result()


# ---- SAPI（离线，Windows）----
# 说明：PowerShell 不使用 -WindowStyle Hidden（与 CREATE_NO_WINDOW 同用时部分环境
# 会以 -1 退出）；统一用 CREATE_NO_WINDOW + STARTUPINFO(SW_HIDE) 隐藏窗口，
# 脚本内用 try/catch 把错误输出到 stdout，便于诊断。

SAPI_VOICE_LIST_PS = (
    "try { "
    "Add-Type -AssemblyName System.Speech;"
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    "$s.GetInstalledVoices() | ForEach-Object { "
    "$v=$_.VoiceInfo; Write-Output ($v.Name + '|' + $v.Culture.Name + '|' + $v.Gender) "
    "} "
    "} catch { Write-Output ('ERR:' + $_.Exception.Message); exit 3 }"
)

_voice_cache_lock = threading.Lock()
_voice_refresh_lock = threading.Lock()
_voice_cache: dict = {"at": 0.0, "items": []}
_VOICE_CACHE_TTL = 60.0
_VOICE_NEGATIVE_TTL = 10.0


def _voice_ttl() -> float:
    """有语音时缓存 60 秒；失败/空结果只缓存 10 秒，便于装完语言包后重试。"""
    return _VOICE_CACHE_TTL if _voice_cache["items"] else _VOICE_NEGATIVE_TTL


def _remember_voices(items: list[dict]) -> None:
    with _voice_cache_lock:
        _voice_cache["at"] = time.monotonic()
        _voice_cache["items"] = [dict(v) for v in items]


def _run_ps_binary(
    script: str, timeout: int, extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """用隐藏窗口的 PowerShell 执行脚本，二进制捕获输出（避免编码参数干扰）。"""
    env = child_env()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [_powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=env,
        **_no_window_kwargs(),
    )


def _decode(b: bytes | None) -> str:
    if not b:
        return ""
    for enc in ("utf-8-sig", "gbk", "mbcs"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", "replace").lstrip("\ufeff")


def sapi_voice_details(force: bool = False) -> list[dict]:
    """枚举已安装 SAPI 语音：名称、区域、性别。非 Windows 返回空。

    结果缓存 60 秒，避免设置页/状态轮询反复启动 PowerShell 进程。
    并发首调由 _voice_refresh_lock 串行化（single-flight），避免同时拉起多个
    PowerShell 进程。
    """
    if not _is_windows():
        return []
    now = time.monotonic()
    with _voice_cache_lock:
        if not force and _voice_cache["at"] and now - _voice_cache["at"] < _voice_ttl():
            return [dict(v) for v in _voice_cache["items"]]
    with _voice_refresh_lock:
        now = time.monotonic()
        with _voice_cache_lock:
            if not force and _voice_cache["at"] and now - _voice_cache["at"] < _voice_ttl():
                return [dict(v) for v in _voice_cache["items"]]
        try:
            proc = _run_ps_binary(SAPI_VOICE_LIST_PS, 15)
        except Exception as exc:
            logging.getLogger("tidelex.tts").warning("sapi voice enumeration failed: %r", exc)
            _remember_voices([])
            return []
        stdout = _decode(proc.stdout)
        if proc.returncode != 0:
            logging.getLogger("tidelex.tts").warning(
                "sapi voice enumeration rc=%s out=%r err=%r", proc.returncode,
                stdout[:200], _decode(proc.stderr)[:200],
            )
            _remember_voices([])
            return []
        out: list[dict] = []
        for line in stdout.splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line or "|" not in line or line.startswith("ERR:"):
                continue
            parts = line.split("|")
            if len(parts) < 2:
                continue
            name, culture = parts[0].strip(), parts[1].strip()
            gender = parts[2].strip() if len(parts) > 2 else ""
            if name:
                out.append({"name": name, "culture": culture, "gender": gender})
        _remember_voices(out)
        return out


def sapi_voices() -> list[str]:
    return [v["name"] for v in sapi_voice_details()]


def pick_english_voice(details: list[dict] | None = None) -> str | None:
    """从已安装语音里挑一个英语音色；优先 en-US / en-GB，再退到任意 en。"""
    details = sapi_voice_details() if details is None else details
    for prefix in ("en-US", "en-GB", "en-AU", "en-CA"):
        for v in details:
            if (v.get("culture") or "").lower().startswith(prefix.lower()):
                return v["name"]
    for v in details:
        if (v.get("culture") or "").lower().startswith("en"):
            return v["name"]
    return None


def _resolve_sapi_voice(voice: str = "") -> str | None:
    """把设置里的音色解析成 SAPI 实际可用的语音名。

    设置页的音色下拉是 edge-tts 风格的 id（如 en-US-AriaNeural），
    不能直接传给 SAPI 的 SelectVoice；这里只在它恰好是已安装 SAPI
    语音名时采用，否则自动挑选一个英语系统语音。
    """
    details = sapi_voice_details()
    names = {v["name"] for v in details}
    if voice and voice in names:
        return voice
    return pick_english_voice(details)


def _sapi_rate(rate: int) -> int:
    """把百分比语速 (-50..30) 映射到 SAPI 的 -10..10 档位。"""
    try:
        return max(-10, min(10, int(round(int(rate) / 15.0))))
    except (TypeError, ValueError):
        return 0


def _sapi_synthesize(text: str, out: Path, voice: str = "", rate: int = 0) -> Path:
    """用隐藏窗口的 PowerShell 调 System.Speech，把文本合成成 wav。

    安全：text / 音色 / 输出路径全部通过环境变量（Base64 文本）传给固定脚本，
    绝不拼进 PowerShell 源码。PowerShell 会把 Unicode 弯引号也当引号，字符串
    拼接转义单引号并不可靠。
    """
    if not _is_windows():
        raise TTSError("SAPI 只在 Windows 可用")
    target_voice = _resolve_sapi_voice(voice)
    if not target_voice:
        raise TTSError(
            "系统没有可用的英语语音。可在 Windows 设置 → 时间和语言 → 语言 中安装英语语音包，"
            "或在设置里切换到在线朗读（需联网）。"
        )
    wav = out.with_suffix(".wav")
    # 先写唯一临时文件，成功后原子替换；失败/超时删除临时文件，避免半截 wav 被当成缓存
    tmp = wav.with_name(f"{wav.name}.{os.getpid()}.{threading.get_ident()}.part")
    b64 = lambda v: base64.b64encode(v.encode("utf-8")).decode("ascii")
    script = (
        "try { "
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "$v = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:TIDELEX_TTS_VOICE));"
        "$t = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:TIDELEX_TTS_TEXT));"
        "$s.SelectVoice($v);"
        "$s.Rate = [int]$env:TIDELEX_TTS_RATE;"
        "$s.SetOutputToWaveFile($env:TIDELEX_TTS_OUT);"
        "$s.Speak($t);"
        "$s.Dispose();"
        "} catch { Write-Output ('ERR:' + $_.Exception.Message); exit 3 }"
    )
    extra_env = {
        "TIDELEX_TTS_TEXT": b64(text),
        "TIDELEX_TTS_VOICE": b64(target_voice),
        "TIDELEX_TTS_OUT": str(tmp),
        "TIDELEX_TTS_RATE": str(_sapi_rate(rate)),
    }
    try:
        try:
            proc = _run_ps_binary(script, 45, extra_env=extra_env)
        except subprocess.TimeoutExpired as exc:
            raise TTSError("系统语音合成超时") from exc
        if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 512:
            err = _decode(proc.stderr)[:200] or _decode(proc.stdout)[:200]
            raise TTSError(f"系统语音合成失败：{err or '未知错误'}")
        try:
            os.replace(tmp, wav)
        except OSError:
            if not wav.exists():
                raise
        return wav
    finally:
        tmp.unlink(missing_ok=True)


# ---- edge-tts（在线，可选）----

_edge_lock = threading.Lock()


def _allowed_edge_voices() -> tuple[str, ...]:
    return tuple(v["id"] for v in config.VOICES)


async def _edge_synthesize(text: str, voice: str, rate: int, out: Path) -> None:
    import edge_tts

    if voice not in _allowed_edge_voices():
        voice = _allowed_edge_voices()[0]
    rate_str = f"{rate:+d}%" if rate else "+0%"
    # 先写同目录唯一临时文件，校验完整后原子替换；失败不留半截 mp3
    tmp = out.with_name(f"{out.name}.{os.getpid()}.{threading.get_ident()}.part")
    # edge-tts 底层 aiohttp 默认 trust_env=True 会读取 HTTP_PROXY/ALL_PROXY，
    # 经本地代理访问微软语音服务常拿 502。显式传 proxy="" 让 aiohttp 跳过
    # 环境代理（proxy 非 None 时不走 trust_env 分支），不修改进程级 os.environ，
    # 避免与并发 AI 请求/子进程产生竞态。
    try:
        with _edge_lock:
            communicate = edge_tts.Communicate(text, voice, rate=rate_str, proxy="")
            await communicate.save(str(tmp))
        if not tmp.exists() or tmp.stat().st_size < 512:
            raise TTSError("在线朗读返回了空音频")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)


# ---- 统一入口 ----

def synthesize(
    text: str,
    voice: str = "en-US-AriaNeural",
    rate: int = 0,
    engine: str = "auto",
) -> tuple[Path, str]:
    """返回 (音频路径, 实际使用的引擎)。优先命中缓存。

    engine:
      auto —— 优先 SAPI（离线），不可用时若已安装 edge-tts 才尝试在线
      sapi —— 只用系统离线语音
      edge —— 只用在线 edge-tts（需已安装且联网）
    """
    text = (text or "").strip()
    if not text:
        raise TTSError("没有要朗读的内容")
    if len(text) > 1500:
        raise TTSError("文本太长，请分段朗读")

    out = cache_path(text, voice, rate)
    if out.exists() and out.stat().st_size > 512:
        return out, "cache"
    wav_cached = out.with_suffix(".wav")
    if wav_cached.exists() and wav_cached.stat().st_size > 512:
        return wav_cached, "cache"
    eng = engine or "auto"
    if eng == "auto":
        order = ("sapi", "edge")
    else:
        order = (eng,)

    last_err: Exception | None = None
    first_err: Exception | None = None
    for name in order:
        try:
            if name == "sapi":
                wav = _sapi_synthesize(text, out, voice, rate)
                _maybe_purge()
                return wav, "sapi"
            if name == "edge":
                if not config.edge_tts_available():
                    # 未安装可选 edge-tts 时不要覆盖 SAPI 给出的可操作错误
                    if first_err is not None:
                        raise first_err
                    raise TTSError("在线朗读不可用：当前版本未启用 edge-tts 或未安装")
                _run_async(_edge_synthesize(text, voice, rate, out))
                _maybe_purge()
                return out, "edge"
            raise TTSError(f"未知朗读引擎：{name}")
        except Exception as exc:  # 网络/服务问题都应降级，不该冒泡成 500
            if first_err is None:
                first_err = exc
            last_err = exc
            continue
    raise TTSError(f"所有朗读引擎都失败：{last_err}")


def engine_status(force: bool = False) -> dict:
    """给设置页展示：离线语音可用性、在线引擎是否可用。"""
    details = sapi_voice_details(force=force)
    english = pick_english_voice(details)
    return {
        "sapi_installed": len(details) > 0,
        "english_voice": english,
        "voices": details,
        "edge_available": config.edge_tts_available(),
        "edge_label": "在线（需联网，可选）" if config.edge_tts_available() else "未安装/未启用",
        "offline_ready": bool(english),
    }


def purge_cache(max_mb: int = 300) -> int:
    """缓存超过上限时按最旧删除，返回删除的文件数。容错文件被并发删除。"""
    try:
        files = sorted(
            (p for p in config.TTS_DIR.glob("*") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
    except OSError:
        return 0
    total = sum(p.stat().st_size for p in files)
    removed = 0
    budget = max_mb * 1024 * 1024
    for p in files:
        if total <= budget:
            break
        try:
            size = p.stat().st_size
            p.unlink(missing_ok=True)
            total -= size
            removed += 1
        except OSError:
            continue
    return removed


def _maybe_purge() -> None:
    """合成成功后低开销检查缓存上限（每 20 次最多一次）。"""
    global _purge_counter
    _purge_counter += 1
    if _purge_counter % 20 == 0:
        try:
            purge_cache()
        except Exception:
            logging.getLogger("tidelex.tts").warning("tts cache purge failed", exc_info=True)


_purge_counter = 0
