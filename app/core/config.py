"""集中管理路径、默认设置与运行时约定。

开发态：项目根目录即数据根（可被 ET_HOME 覆盖）。
打包态：程序只读资源在 PyInstaller 的 _MEIPASS 里，可写数据落在
%LOCALAPPDATA%/Tidelex（可被 ET_HOME 覆盖；旧版 EnglishTrainer 目录存在时自动沿用）。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "Tidelex"
LEGACY_APP_NAME = "EnglishTrainer"
APP_TITLE = "Tidelex英语学习站"
APP_VERSION = "0.1.0-alpha.1"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    """只读资源根：打包后是 _MEIPASS，开发态是项目目录。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base)
    return Path(__file__).resolve().parents[2]


def default_data_root() -> Path:
    """可写数据根。ET_HOME 优先。

    - 非打包源码运行：ET_HOME 未设置时使用项目根，方便开发。
    - 打包发布运行：ET_HOME 未设置时优先用 %LOCALAPPDATA%/Tidelex；
      若新目录尚未建库而旧版 %LOCALAPPDATA%/EnglishTrainer 已有数据库，则沿用旧目录，
      避免升级后数据丢失。

    打包态数据直接落在 %LOCALAPPDATA%/Tidelex（数据库、词本、缓存、
    WebView2 用户数据都在这里）。
    """
    env = os.environ.get("ET_HOME")
    if env:
        return Path(env).expanduser().resolve()
    if is_frozen():
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        new_dir = Path(base) / APP_NAME
        old_dir = Path(base) / LEGACY_APP_NAME
        # 兼容旧版数据目录：新目录尚未建库而旧目录有库时，继续沿用旧目录
        if not (new_dir / "english.db").exists() and (old_dir / "english.db").exists():
            return old_dir
        return new_dir
    return Path(__file__).resolve().parents[2]


def resource_path(rel: str) -> Path:
    """相对资源路径：优先打包资源目录。"""
    return resource_root() / rel


ROOT = default_data_root()
RESOURCE_ROOT = resource_root()
# 数据目录即 ROOT：打包态是 %LOCALAPPDATA%/Tidelex，开发态是项目根。
DATA_DIR = ROOT
WEB_DIST = resource_path("web/dist")
if not (WEB_DIST / "index.html").exists() and (ROOT / "web" / "dist" / "index.html").exists():
    WEB_DIST = ROOT / "web" / "dist"
WORDBOOK_DIR = DATA_DIR / "wordbooks"
ECDICT_DIR = DATA_DIR / "ecdict"
DB_PATH = DATA_DIR / "english.db"
TTS_DIR = DATA_DIR / "tts"
RECORD_DIR = DATA_DIR / "recordings"
MODEL_DIR = DATA_DIR / "models"
LOG_DIR = DATA_DIR / "logs"
WEBVIEW_DIR = DATA_DIR / "webview2"
INSTANCE_FILE = DATA_DIR / "instance.json"
SCHEMA_PATH = resource_path("app/core/schema.sql")

HOST = os.environ.get("ET_HOST", "127.0.0.1")
PORT = int(os.environ.get("ET_PORT", "8765"))

# 可选考试日期（留空表示不启用倒计时；可在设置页填写 YYYY-MM-DD）
EXAM_DATE = os.environ.get("ET_EXAM_DATE", "")


def ensure_dirs() -> None:
    for p in (DATA_DIR, WORDBOOK_DIR, ECDICT_DIR, TTS_DIR, RECORD_DIR, MODEL_DIR, LOG_DIR, WEBVIEW_DIR):
        p.mkdir(parents=True, exist_ok=True)


def default_data_dir_for_user() -> Path:
    """文档/关于页展示用：当前数据根。"""
    return ROOT


def edge_tts_available() -> bool:
    """打包版不内置 edge-tts；开发/源码环境自行安装后可用。"""
    if is_frozen() and os.environ.get("ET_ALLOW_EDGE_TTS") != "1":
        return False
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


@dataclass
class DefaultSettings:
    """首次启动写进 settings 表的默认值。"""

    active_wordbook: str = "kaoyan-5500"
    new_per_day: int = 45
    review_per_day: int = 150
    tts_voice: str = "en-US-AriaNeural"
    tts_rate: int = 0
    tts_engine: str = "auto"                 # auto | sapi | edge
    auto_audio: bool = True
    exam_date: str = EXAM_DATE
    daily_minutes: int = 60
    ai_grade_enabled: bool = True
    ai_timeout_s: int = 180
    skip_below_rank: int = 1500
    # 云端/网关预算（0 = 不限制）
    budget_daily_tokens: int = 0
    budget_daily_cost: float = 0.0
    price_currency: str = "CNY"
    # 云端上下文外发确认：0 = 尚未确认
    cloud_share_consent: str = "0"
    dictation_repeat: int = 2


VOICES = [
    {"id": "en-US-AriaNeural", "label": "美音 · Aria（女）", "accent": "us"},
    {"id": "en-US-GuyNeural", "label": "美音 · Guy（男）", "accent": "us"},
    {"id": "en-GB-SoniaNeural", "label": "英音 · Sonia（女）", "accent": "uk"},
    {"id": "en-GB-RyanNeural", "label": "英音 · Ryan（男）", "accent": "uk"},
]

# 云端/网关端点模板：只描述地址格式，不内置任何 Key、不做收费承诺
PROVIDER_TEMPLATES = [
    {
        "id": "one-api",
        "label": "One-API / New-API 网关",
        "kind": "cloud",
        "base_url": "http://127.0.0.1:3000/v1",
        "hint": "填写网关地址，末尾带 /v1；在网关后台创建令牌后填入 API Key。",
    },
    {
        "id": "litellm",
        "label": "LiteLLM 网关",
        "kind": "cloud",
        "base_url": "http://127.0.0.1:4000/v1",
        "hint": "LiteLLM 默认监听 4000 端口，OpenAI 兼容接口在 /v1。",
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "kind": "cloud",
        "base_url": "https://openrouter.ai/api/v1",
        "hint": "在 OpenRouter 控制台创建 API Key 后填入。",
    },
    {
        "id": "openai-compatible",
        "label": "其他 OpenAI 兼容服务",
        "kind": "cloud",
        "base_url": "https://your-gateway.example.com/v1",
        "hint": "任何提供 /v1/chat/completions 与 /v1/models 的服务均可接入。",
    },
]


def default_providers() -> list[dict]:
    """预置本地端点（不预置模型名、不预置任何 API Key）。"""
    return [
        {
            "name": "local-lmstudio",
            "label": "本地 · LM Studio",
            "kind": "local",
            "base_url": os.environ.get("ET_LMSTUDIO_URL", "http://127.0.0.1:1234/v1"),
            "api_key": "",
            "model": "",
            "timeout": 180,
            "max_tokens": 0,
            "connect_timeout": 10,
            "read_timeout": 180,
            "price_json": "{}",
        },
        {
            "name": "local-llamacpp",
            "label": "本地 · llama.cpp server",
            "kind": "local",
            "base_url": os.environ.get("ET_LLAMACPP_URL", "http://127.0.0.1:8080/v1"),
            "api_key": "",
            "model": "",
            "timeout": 180,
            "max_tokens": 0,
            "connect_timeout": 10,
            "read_timeout": 180,
            "price_json": "{}",
        },
        {
            "name": "local-ollama",
            "label": "本地 · Ollama",
            "kind": "local",
            "base_url": os.environ.get("ET_OLLAMA_URL", "http://127.0.0.1:11434/v1"),
            "api_key": "",
            "model": "",
            "timeout": 180,
            "max_tokens": 0,
            "connect_timeout": 10,
            "read_timeout": 180,
            "price_json": "{}",
        },
    ]


# 角色 -> provider 名。空字符串表示"按候选顺序自动"。
DEFAULT_ROLE_MAP = {
    "grade": "local-lmstudio",
    "explain": "local-lmstudio",
    "report": "local-lmstudio",
    "chat": "local-lmstudio",
    "translate_batch": "local-llamacpp",
}

ROLES = [
    {"key": "grade", "label": "批改", "desc": "翻译与造句批改"},
    {"key": "explain", "label": "讲解", "desc": "单词精讲、长难句结构、提示与出题"},
    {"key": "report", "label": "周报与诊断", "desc": "学习诊断与计划建议"},
    {"key": "chat", "label": "对话助教", "desc": "学习问答与计划讨论"},
    {"key": "translate_batch", "label": "批量翻译", "desc": "为句子库补参考译文"},
]


@dataclass
class RuntimeConfig:
    """启动期只读配置，避免每次请求都读环境变量。"""

    root: Path = ROOT
    data_dir: Path = DATA_DIR
    db_path: Path = DB_PATH
    web_dist: Path = WEB_DIST
    port: int = PORT
    defaults: DefaultSettings = field(default_factory=DefaultSettings)


def public_settings() -> dict[str, str]:
    """可写入的前端设置键白名单之外，后端也用它判断哪些键可以落库。"""
    return {
        "active_wordbook", "new_per_day", "review_per_day", "tts_voice",
        "tts_rate", "tts_engine", "auto_audio", "exam_date", "daily_minutes",
        "ai_grade_enabled", "ai_timeout_s", "skip_below_rank",
        "budget_daily_tokens", "budget_daily_cost", "price_currency",
        "cloud_share_consent", "dictation_repeat", "custom_ca_file",
        "plan_focus", "plan_pause_new",
    }
