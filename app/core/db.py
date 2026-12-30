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

SCHEMA_VERSION = 14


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


def _migration_11(conn) -> None:
    """旧库核心表缺列修复（words / cards / reviews / attempts）。

    所有 ALTER 语句均为固定字面量，不拼接任何变量。
    """
    if _table_exists(conn, "words"):
        c = {r["name"] for r in conn.execute("PRAGMA table_info(words)")}
        if "sw" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN sw TEXT NOT NULL DEFAULT ''")
        if "lemma" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN lemma TEXT")
        if "ipa_uk" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN ipa_uk TEXT")
        if "ipa_us" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN ipa_us TEXT")
        if "trans_json" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN trans_json TEXT NOT NULL DEFAULT '[]'")
        if "def_en" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN def_en TEXT")
        if "pos_json" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN pos_json TEXT NOT NULL DEFAULT '[]'")
        if "exchange" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN exchange TEXT")
        if "freq_rank" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN freq_rank INTEGER")
        if "collins" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN collins INTEGER")
        if "oxford" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN oxford INTEGER")
        if "tags" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN tags TEXT NOT NULL DEFAULT ''")
        if "is_phrase" not in c:
            conn.execute("ALTER TABLE words ADD COLUMN is_phrase INTEGER NOT NULL DEFAULT 0")
        conn.execute(
            "UPDATE words SET sw = lower(headword) WHERE sw = '' AND headword != ''"
        )
    if _table_exists(conn, "cards"):
        c = {r["name"] for r in conn.execute("PRAGMA table_info(cards)")}
        if "state" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN state INTEGER NOT NULL DEFAULT 1")
        if "step" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN step INTEGER")
        if "stability" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN stability REAL")
        if "difficulty" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN difficulty REAL")
        if "due" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN due TEXT NOT NULL DEFAULT ''")
        if "last_review" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN last_review TEXT")
        if "reps" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN reps INTEGER NOT NULL DEFAULT 0")
        if "lapses" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN lapses INTEGER NOT NULL DEFAULT 0")
        if "suspended" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN suspended INTEGER NOT NULL DEFAULT 0")
        if "created_at" not in c:
            conn.execute("ALTER TABLE cards ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE cards SET due = '1970-01-01T00:00:00+00:00' WHERE due = ''")
    if _table_exists(conn, "reviews"):
        c = {r["name"] for r in conn.execute("PRAGMA table_info(reviews)")}
        if "rating" not in c:
            conn.execute("ALTER TABLE reviews ADD COLUMN rating INTEGER NOT NULL DEFAULT 1")
        if "mode" not in c:
            conn.execute("ALTER TABLE reviews ADD COLUMN mode TEXT NOT NULL DEFAULT 'spell'")
        if "correct" not in c:
            conn.execute("ALTER TABLE reviews ADD COLUMN correct INTEGER NOT NULL DEFAULT 1")
        if "elapsed_ms" not in c:
            conn.execute("ALTER TABLE reviews ADD COLUMN elapsed_ms INTEGER NOT NULL DEFAULT 0")
        if "answer" not in c:
            conn.execute("ALTER TABLE reviews ADD COLUMN answer TEXT")
        if "reviewed_at" not in c:
            conn.execute("ALTER TABLE reviews ADD COLUMN reviewed_at TEXT NOT NULL DEFAULT ''")
        if "client_token" not in c:
            conn.execute("ALTER TABLE reviews ADD COLUMN client_token TEXT NOT NULL DEFAULT ''")
    if _table_exists(conn, "attempts"):
        c = {r["name"] for r in conn.execute("PRAGMA table_info(attempts)")}
        if "review_id" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN review_id INTEGER")
        if "kind" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
        if "prompt" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN prompt TEXT NOT NULL DEFAULT ''")
        if "expected" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN expected TEXT NOT NULL DEFAULT ''")
        if "answer" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN answer TEXT NOT NULL DEFAULT ''")
        if "verdict" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN verdict TEXT NOT NULL DEFAULT ''")
        if "score" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN score REAL")
        if "feedback_json" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN feedback_json TEXT")
        if "created_at" not in c:
            conn.execute("ALTER TABLE attempts ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")


def _migration_12(conn) -> None:
    """词本成员支持按词本隔离释义/音标/词形覆盖。"""
    if not _table_exists(conn, "wordbook_entries"):
        return
    c = {r["name"] for r in conn.execute("PRAGMA table_info(wordbook_entries)")}
    if "trans_json" not in c:
        conn.execute("ALTER TABLE wordbook_entries ADD COLUMN trans_json TEXT")
    if "pos_json" not in c:
        conn.execute("ALTER TABLE wordbook_entries ADD COLUMN pos_json TEXT")
    if "ipa_uk" not in c:
        conn.execute("ALTER TABLE wordbook_entries ADD COLUMN ipa_uk TEXT")
    if "ipa_us" not in c:
        conn.execute("ALTER TABLE wordbook_entries ADD COLUMN ipa_us TEXT")
    if "exchange" not in c:
        conn.execute("ALTER TABLE wordbook_entries ADD COLUMN exchange TEXT")
    if "tags" not in c:
        conn.execute("ALTER TABLE wordbook_entries ADD COLUMN tags TEXT")


def _migration_13(conn) -> None:
    """reviews 增加 client_token 幂等键与唯一索引。"""
    if not _table_exists(conn, "reviews"):
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(reviews)")}
    if "client_token" not in cols:
        conn.execute("ALTER TABLE reviews ADD COLUMN client_token TEXT NOT NULL DEFAULT ''")
    conn.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS idx_reviews_client_token
           ON reviews(client_token) WHERE client_token <> ''"""
    )


def _migration_14(conn) -> None:
    """plan_adjustments 记录来源 feedback_id。"""
    if not _table_exists(conn, "plan_adjustments"):
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(plan_adjustments)")}
    if "feedback_id" not in cols:
        conn.execute(
            "ALTER TABLE plan_adjustments ADD COLUMN feedback_id INTEGER "
            "REFERENCES feedback(id) ON DELETE SET NULL"
        )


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
    (11, _migration_11),
    (12, _migration_12),
    (13, _migration_13),
    (14, _migration_14),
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
    elif version == 11:
        conn.execute("PRAGMA user_version = 11")
    elif version == 12:
        conn.execute("PRAGMA user_version = 12")
    elif version == 13:
        conn.execute("PRAGMA user_version = 13")
    elif version == 14:
        conn.execute("PRAGMA user_version = 14")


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


def _table_columns(conn, table: str) -> set[str]:
    """固定表名字面量分支读取列名（不接受外部输入）。"""
    if table == "words":
        rows = conn.execute("PRAGMA table_info(words)").fetchall()
    elif table == "wordbooks":
        rows = conn.execute("PRAGMA table_info(wordbooks)").fetchall()
    elif table == "wordbook_entries":
        rows = conn.execute("PRAGMA table_info(wordbook_entries)").fetchall()
    elif table == "cards":
        rows = conn.execute("PRAGMA table_info(cards)").fetchall()
    elif table == "reviews":
        rows = conn.execute("PRAGMA table_info(reviews)").fetchall()
    elif table == "attempts":
        rows = conn.execute("PRAGMA table_info(attempts)").fetchall()
    elif table == "sentences":
        rows = conn.execute("PRAGMA table_info(sentences)").fetchall()
    elif table == "plan_adjustments":
        rows = conn.execute("PRAGMA table_info(plan_adjustments)").fetchall()
    else:
        rows = []
    return {r["name"] for r in rows}


def _verify_core_schema(conn) -> None:
    """迁移完成后校验核心列与索引齐全，避免带病运行。"""
    missing: list[str] = []
    checks = (
        ("words", ("id", "headword", "sw", "ipa_uk", "ipa_us", "trans_json", "pos_json",
                   "exchange", "freq_rank", "tags", "is_phrase")),
        ("wordbooks", ("id", "name", "description", "kind", "word_count", "created_at", "source")),
        ("wordbook_entries", ("wordbook_id", "word_id", "seq", "trans_json", "pos_json")),
        ("cards", ("id", "wordbook_id", "word_id", "state", "step", "stability",
                   "difficulty", "due", "last_review", "reps", "lapses", "suspended", "created_at")),
        ("reviews", ("id", "card_id", "rating", "mode", "correct", "elapsed_ms",
                     "answer", "reviewed_at", "client_token")),
        ("attempts", ("id", "review_id", "kind", "prompt", "expected", "answer",
                      "verdict", "score", "feedback_json", "created_at")),
        ("plan_adjustments", ("id", "date", "before_json", "after_json", "status", "feedback_id")),
        ("sentences", ("id", "en", "zh", "source", "level", "notes", "created_at",
                       "word_count", "practice_count", "best_score", "last_practiced",
                       "zh_engine", "favorite")),
    )
    for table, required in checks:
        if not _table_exists(conn, table):
            missing.append(f"表 {table}")
            continue
        have = _table_columns(conn, table)
        for col in required:
            if col not in have:
                missing.append(f"{table}.{col}")
    indexes = {
        r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        ).fetchall()
    }
    for idx in (
        "idx_cards_due", "idx_wbe_wordbook", "idx_reviews_time", "idx_reviews_card",
        "idx_reviews_client_token", "idx_attempts_kind", "idx_words_headword",
        "idx_sentences_source", "idx_spractice_sentence", "idx_ai_logs_created",
        "idx_ai_word_cards_key",
    ):
        if idx not in indexes:
            missing.append(f"索引 {idx}")
    if missing:
        raise RuntimeError(
            "数据库迁移不完整，缺少：" + "、".join(missing[:12])
            + "。请先备份 english.db，再尝试重新打开；仍失败请重置数据库。"
        )


def _ensure_legacy_tables(conn) -> None:
    """旧库可能缺少部分新表（如 role_map）；迁移前先补缺表，不改已有表结构。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS wordbooks (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'builtin', word_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS wordbook_entries (
            wordbook_id TEXT NOT NULL, word_id INTEGER NOT NULL,
            seq INTEGER NOT NULL DEFAULT 0, sense_rank INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (wordbook_id, word_id)
        );
        CREATE TABLE IF NOT EXISTS sentence_practice (
            id INTEGER PRIMARY KEY, sentence_id INTEGER NOT NULL, direction TEXT NOT NULL,
            answer TEXT NOT NULL DEFAULT '', score REAL, engine TEXT NOT NULL DEFAULT '',
            feedback_json TEXT, created_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS sentence_words (
            sentence_id INTEGER NOT NULL, word_id INTEGER NOT NULL,
            PRIMARY KEY (sentence_id, word_id)
        );
        CREATE TABLE IF NOT EXISTS exams (
            id INTEGER PRIMARY KEY, exam_date TEXT NOT NULL, paper TEXT NOT NULL DEFAULT '',
            qtype TEXT NOT NULL, total INTEGER NOT NULL, correct INTEGER NOT NULL,
            causes TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS ai_logs (
            id INTEGER PRIMARY KEY, role TEXT NOT NULL, provider TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '', ok INTEGER NOT NULL DEFAULT 0,
            elapsed_ms INTEGER NOT NULL DEFAULT 0, prompt_tokens INTEGER NOT NULL DEFAULT 0,
            out_tokens INTEGER NOT NULL DEFAULT 0, fallback TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '',
            estimated INTEGER NOT NULL DEFAULT 0, est_cost REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS role_map (
            role TEXT PRIMARY KEY, provider TEXT NOT NULL, model TEXT NOT NULL DEFAULT ''
        );
        """
    )


_initialized_key: str | None = None


def init_db() -> None:
    """建库/迁移：新库直接执行完整 schema；旧库先幂等补表补列再补索引。

    同一进程内对同一 DB 路径只实际执行一次（desktop_entry 与 FastAPI lifespan
    会各调用一次，第二次直接跳过）。
    """
    global _initialized_key
    key = str(Path(config.DB_PATH).resolve())
    if _initialized_key == key and Path(config.DB_PATH).exists():
        return
    _init_db_impl()
    _initialized_key = key


def _init_db_impl() -> None:
    config.ensure_dirs()
    schema = config.SCHEMA_PATH.read_text(encoding="utf-8")
    conn = connect()
    try:
        if _table_exists(conn, "words"):
            # 旧库：先补缺失的新表/缺列（幂等迁移），再执行固定 schema 建索引
            _ensure_legacy_tables(conn)
            apply_migrations(conn)
            conn.executescript(schema)
        else:
            # 新库：按完整 schema 建表（保留外键/索引定义），再登记版本
            conn.executescript(schema)
            apply_migrations(conn)
        _verify_core_schema(conn)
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
