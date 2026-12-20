"""SQLite 连接与顺序迁移。

`PRAGMA user_version` 记录 schema 版本；每次启动按顺序补齐缺列/新表。
旧库（user_version = 0 且已有表）会先升级到当前最新版本，再补齐种子数据。
加密后的 API Key 只在迁移时写入 `api_key_enc` 并清空明文 `api_key`。

约定：本文件中的所有 SQL 都是固定字面量，不使用任何字符串拼接或动态表名。
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from . import config, security

SCHEMA_VERSION = 10


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_date() -> str:
    """统计口径统一用本机日期，避免 UTC 跨日把今天的复习算到昨天。"""
    return datetime.now().strftime("%Y-%m-%d")


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or config.DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return bool(row)


def _migrate_legacy_provider_names(conn) -> None:
    """旧版本用 local-qwen / local-hymt 作为端点名，这里就地改名保留配置。"""
    old_names = ("local-qwen", "local-hymt")
    new_names = ("local-lmstudio", "local-llamacpp")
    labels = ("本地 · LM Studio", "本地 · llama.cpp server")
    for idx in range(2):
        old = old_names[idx]
        new = new_names[idx]
        old_row = conn.execute("SELECT name FROM providers WHERE name = ?", (old,)).fetchone()
        if not old_row:
            continue
        taken = conn.execute("SELECT name FROM providers WHERE name = ?", (new,)).fetchone()
        if taken:
            conn.execute("DELETE FROM providers WHERE name = ?", (old,))
        else:
            conn.execute(
                '''UPDATE providers SET name = ?, label = ?, kind = 'local' WHERE name = ?''',
                (new, labels[idx], old),
            )
        conn.execute(
            "UPDATE role_map SET provider = ? WHERE provider = ?", (new, old)
        )


def _encrypt_existing_keys(conn) -> None:
    rows = conn.execute("SELECT name, api_key FROM providers").fetchall()
    for r in rows:
        plain = (r["api_key"] or "").strip()
        if not plain:
            continue
        if plain.startswith(("dpapi:", "b64:", "plain:")):
            enc = plain
        else:
            enc = security.encrypt_key(plain)
        conn.execute(
            "UPDATE providers SET api_key_enc = ?, api_key = '' WHERE name = ?",
            (enc, r["name"]),
        )
    conn.execute("UPDATE providers SET api_key = '' WHERE api_key != ''")


def _migration_1(conn) -> None:
    """初始建表由 schema.sql 负责；这里只确认基础表存在。"""
    for table in ("words", "cards", "reviews", "sentences"):
        if not _table_exists(conn, table):
            return


def _migration_2(conn) -> None:
    """providers 增加网关/超时字段与加密存储，并加密旧明文 Key。"""
    if not _table_exists(conn, "providers"):
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(providers)")}
    if "kind" not in cols:
        conn.execute("ALTER TABLE providers ADD COLUMN kind TEXT NOT NULL DEFAULT 'local'")
    if "api_key_enc" not in cols:
        conn.execute("ALTER TABLE providers ADD COLUMN api_key_enc TEXT NOT NULL DEFAULT ''")
    if "connect_timeout" not in cols:
        conn.execute("ALTER TABLE providers ADD COLUMN connect_timeout INTEGER NOT NULL DEFAULT 10")
    if "read_timeout" not in cols:
        conn.execute("ALTER TABLE providers ADD COLUMN read_timeout INTEGER NOT NULL DEFAULT 180")
    if "price_json" not in cols:
        conn.execute("ALTER TABLE providers ADD COLUMN price_json TEXT NOT NULL DEFAULT '{}'")
    if "consent_at" not in cols:
        conn.execute("ALTER TABLE providers ADD COLUMN consent_at TEXT NOT NULL DEFAULT ''")
    _migrate_legacy_provider_names(conn)
    _encrypt_existing_keys(conn)


def _migration_3(conn) -> None:
    """新增反馈、计划调整、每日计划、AI 精讲缓存、对话、生成题表。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ai_word_cards (
            id            INTEGER PRIMARY KEY,
            word_id       INTEGER NOT NULL REFERENCES words(id) ON DELETE CASCADE,
            model_key     TEXT NOT NULL DEFAULT '',
            prompt_version TEXT NOT NULL DEFAULT '1',
            payload_json  TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            UNIQUE(word_id, model_key, prompt_version)
        );
        CREATE TABLE IF NOT EXISTS feedback (
            id            INTEGER PRIMARY KEY,
            created_at    TEXT NOT NULL,
            local_date    TEXT NOT NULL DEFAULT '',
            source        TEXT NOT NULL DEFAULT '',
            target_type   TEXT NOT NULL DEFAULT '',
            target_id     TEXT NOT NULL DEFAULT '',
            content       TEXT NOT NULL DEFAULT '',
            mood          INTEGER,
            available_minutes INTEGER,
            tags          TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS plan_adjustments (
            id            INTEGER PRIMARY KEY,
            date          TEXT NOT NULL,
            before_json   TEXT NOT NULL,
            after_json    TEXT NOT NULL,
            reason        TEXT NOT NULL DEFAULT '',
            engine        TEXT NOT NULL DEFAULT 'rule',
            status        TEXT NOT NULL DEFAULT 'pending',
            created_at    TEXT NOT NULL,
            decided_at    TEXT NOT NULL DEFAULT '',
            rolled_back_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS daily_plans (
            date          TEXT PRIMARY KEY,
            plan_json     TEXT NOT NULL,
            source        TEXT NOT NULL DEFAULT 'rule',
            updated_at    TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chat_messages (
            id            INTEGER PRIMARY KEY,
            role          TEXT NOT NULL,
            content       TEXT NOT NULL,
            engine        TEXT NOT NULL DEFAULT '',
            model         TEXT NOT NULL DEFAULT '',
            created_at    TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS generated_items (
            id            INTEGER PRIMARY KEY,
            word_id       INTEGER,
            kind          TEXT NOT NULL DEFAULT 'cloze',
            payload_json  TEXT NOT NULL,
            engine        TEXT NOT NULL DEFAULT 'rule',
            model         TEXT NOT NULL DEFAULT '',
            created_at    TEXT NOT NULL
        );
        """
    )


def _migration_4(conn) -> None:
    """句子库补统计/收藏字段，兼容最初版本建出的旧表。"""
    if not _table_exists(conn, "sentences"):
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(sentences)")}
    if "word_count" not in cols:
        conn.execute("ALTER TABLE sentences ADD COLUMN word_count INTEGER NOT NULL DEFAULT 0")
    if "practice_count" not in cols:
        conn.execute("ALTER TABLE sentences ADD COLUMN practice_count INTEGER NOT NULL DEFAULT 0")
    if "best_score" not in cols:
        conn.execute("ALTER TABLE sentences ADD COLUMN best_score REAL")
    if "last_practiced" not in cols:
        conn.execute("ALTER TABLE sentences ADD COLUMN last_practiced TEXT")
    if "zh_engine" not in cols:
        conn.execute("ALTER TABLE sentences ADD COLUMN zh_engine TEXT NOT NULL DEFAULT ''")
    if "favorite" not in cols:
        conn.execute("ALTER TABLE sentences ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")


def _migration_5(conn) -> None:
    """为旧 providers 表补 max_tokens 字段（更早版本没有）。"""
    if not _table_exists(conn, "providers"):
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(providers)")}
    if "max_tokens" not in cols:
        conn.execute("ALTER TABLE providers ADD COLUMN max_tokens INTEGER NOT NULL DEFAULT 0")


def _migration_6(conn) -> None:
    """旧 provider 标签里的具体型号去掉，改为中性的端点名。"""
    if not _table_exists(conn, "providers"):
        return
    conn.execute(
        """UPDATE providers SET label = '本地 · LM Studio'
           WHERE name = 'local-lmstudio'
             AND (label LIKE '%Qwen%' OR label LIKE '%（端口%' OR label = '')"""
    )
    conn.execute(
        """UPDATE providers SET label = '本地 · llama.cpp server'
           WHERE name = 'local-llamacpp'
             AND (label LIKE '%Hy-MT%' OR label LIKE '%（端口%' OR label = '')"""
    )


def _migration_7(conn) -> None:
    """AI 精讲缓存去重并保证唯一索引存在。"""
    if not _table_exists(conn, "ai_word_cards"):
        return
    conn.execute(
        """DELETE FROM ai_word_cards WHERE id NOT IN (
               SELECT MAX(id) FROM ai_word_cards GROUP BY word_id, model_key, prompt_version
           )"""
    )
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_word_cards_key
           ON ai_word_cards(word_id, model_key, prompt_version)"""
    )


def _migration_8(conn) -> None:
    """补齐 ai_logs 的降级/估算字段与索引。"""
    if not _table_exists(conn, "ai_logs"):
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(ai_logs)")}
    if "estimated" not in cols:
        conn.execute("ALTER TABLE ai_logs ADD COLUMN estimated INTEGER NOT NULL DEFAULT 0")
    if "est_cost" not in cols:
        conn.execute("ALTER TABLE ai_logs ADD COLUMN est_cost REAL NOT NULL DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_logs_created ON ai_logs(created_at)")


def _migration_9(conn) -> None:
    """补齐 attempts/reviews 上用于错题本与反馈的查询索引。"""
    if _table_exists(conn, "attempts"):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_attempts_kind ON attempts(kind, created_at)")
    if _table_exists(conn, "reviews"):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_reviews_card ON reviews(card_id, reviewed_at)")


def _migration_10(conn) -> None:
    """role_map 支持角色级模型覆盖（不填则用端点默认模型）。"""
    if not _table_exists(conn, "role_map"):
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(role_map)")}
    if "model" not in cols:
        conn.execute("ALTER TABLE role_map ADD COLUMN model TEXT NOT NULL DEFAULT ''")


MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migration_1),
    (2, _migration_2),
    (3, _migration_3),
    (4, _migration_4),
    (5, _migration_5),
    (6, _migration_6),
    (7, _migration_7),
    (8, _migration_8),
    (9, _migration_9),
    (10, _migration_10),
]
assert MIGRATIONS[-1][0] == SCHEMA_VERSION


def _set_user_version(conn, version: int) -> None:
    """固定的 PRAGMA 字面量分支（PRAGMA 不接受参数绑定）。"""
    if version == 1:
        conn.execute("PRAGMA user_version = 1")
    elif version == 2:
        conn.execute("PRAGMA user_version = 2")
    elif version == 3:
        conn.execute("PRAGMA user_version = 3")
    elif version == 4:
        conn.execute("PRAGMA user_version = 4")
    elif version == 5:
        conn.execute("PRAGMA user_version = 5")
    elif version == 6:
        conn.execute("PRAGMA user_version = 6")
    elif version == 7:
        conn.execute("PRAGMA user_version = 7")
    elif version == 8:
        conn.execute("PRAGMA user_version = 8")
    elif version == 9:
        conn.execute("PRAGMA user_version = 9")
    elif version == 10:
        conn.execute("PRAGMA user_version = 10")


def current_schema_version(conn) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def apply_migrations(conn) -> int:
    """顺序执行未应用的迁移，返回最终 user_version。幂等。"""
    version = current_schema_version(conn)
    for target, fn in MIGRATIONS:
        if version >= target:
            continue
        fn(conn)
        _set_user_version(conn, target)
        version = target
        conn.commit()
    return version


def _exec_schema_tolerant(conn, schema: str) -> None:
    """逐条执行 schema；旧库缺列导致索引创建失败时先跳过，迁移后再建。"""
    for stmt in schema.split(";"):
        stmt = stmt.strip()
        if not stmt:
            continue
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "no such column" in msg or "already exists" in msg:
                continue
            raise


def init_db() -> None:
    config.ensure_dirs()
    schema = config.SCHEMA_PATH.read_text(encoding="utf-8")
    conn = connect()
    try:
        # 旧库：先补列（迁移），再补齐索引/新表
        _exec_schema_tolerant(conn, schema)
        apply_migrations(conn)
        _exec_schema_tolerant(conn, schema)
        conn.commit()
    finally:
        conn.close()
    _seed_settings()


def _seed_settings() -> None:
    from .config import DEFAULT_ROLE_MAP, DefaultSettings, default_providers

    d = DefaultSettings()
    defaults = {
        "active_wordbook": d.active_wordbook,
        "new_per_day": str(d.new_per_day),
        "review_per_day": str(d.review_per_day),
        "tts_voice": d.tts_voice,
        "tts_rate": str(d.tts_rate),
        "tts_engine": d.tts_engine,
        "auto_audio": "1" if d.auto_audio else "0",
        "exam_date": d.exam_date,
        "daily_minutes": str(d.daily_minutes),
        "ai_grade_enabled": "1" if d.ai_grade_enabled else "0",
        "ai_timeout_s": str(d.ai_timeout_s),
        "skip_below_rank": str(d.skip_below_rank),
        "budget_daily_tokens": str(d.budget_daily_tokens),
        "budget_daily_cost": str(d.budget_daily_cost),
        "price_currency": d.price_currency,
        "cloud_share_consent": d.cloud_share_consent,
        "dictation_repeat": str(d.dictation_repeat),
        "schema_version": str(SCHEMA_VERSION),
    }
    with get_db() as conn:
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
        for p in default_providers():
            conn.execute(
                """INSERT OR IGNORE INTO providers(name, label, kind, base_url, api_key,
                                                     api_key_enc, model, timeout, max_tokens,
                                                     connect_timeout, read_timeout, price_json)
                   VALUES (?, ?, ?, ?, '', '', ?, ?, ?, ?, ?, ?)""",
                (
                    p["name"], p["label"], p["kind"], p["base_url"], p["model"],
                    p["timeout"], p["max_tokens"], p["connect_timeout"],
                    p["read_timeout"], p["price_json"],
                ),
            )
        for role, provider in DEFAULT_ROLE_MAP.items():
            conn.execute(
                "INSERT OR IGNORE INTO role_map(role, provider) VALUES (?, ?)", (role, provider)
            )
        conn.execute(
            "INSERT INTO settings(key, value) VALUES ('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )


def get_setting(key: str, default: str = "") -> str:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def get_int_setting(key: str, default: int = 0) -> int:
    try:
        return int(get_setting(key, str(default)))
    except (TypeError, ValueError):
        return default


def get_float_setting(key: str, default: float = 0.0) -> float:
    try:
        return float(get_setting(key, str(default)))
    except (TypeError, ValueError):
        return default


def set_setting(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def all_settings() -> dict[str, str]:
    with get_db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}
