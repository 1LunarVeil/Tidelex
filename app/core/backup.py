"""备份与恢复（v2）。

导出：全部学习数据 + providers 的非密钥配置（base_url / model / kind /
timeout / 计价等）。**任何 API Key 字段都不进入备份**。

恢复：
- 先把本地库迁移到最新 schema；
- 清空学习数据表后按表写入；旧版 v1 备份缺列时用默认值补齐；
- providers 只更新非密钥字段；若备份里的 base_url 或 kind 与现有不同，
  为防止已存 API Key 被引到新地址（密钥外泄），该 provider 的 Key 会被清空；
- settings 仅接受白名单键（config.public_settings），且 cloud_share_consent
  在恢复后强制重置为 0（需重新确认云端外发）；
- role_map 仅接受已知角色与已存在的 provider；
- 返回 key_cleared 列表供界面提示哪些端点需要重填 Key。
"""
from __future__ import annotations

from . import config, db

BACKUP_VERSION = 2


def backup_payload() -> dict:
    """每条 SELECT 都是独立字面量，无动态 SQL。"""
    with db.get_db() as conn:
        tables = {
            "words": [dict(r) for r in conn.execute(
                "SELECT id, headword, sw, lemma, ipa_uk, ipa_us, trans_json, def_en, pos_json, "
                "exchange, freq_rank, collins, oxford, tags, is_phrase FROM words")],
            "wordbooks": [dict(r) for r in conn.execute(
                "SELECT id, name, description, kind, word_count, created_at, source FROM wordbooks")],
            "wordbook_entries": [dict(r) for r in conn.execute(
                "SELECT wordbook_id, word_id, seq, sense_rank, trans_json, pos_json, "
                "ipa_uk, ipa_us, exchange, tags FROM wordbook_entries")],
            "cards": [dict(r) for r in conn.execute(
                "SELECT id, wordbook_id, word_id, state, step, stability, difficulty, due, "
                "last_review, reps, lapses, suspended, created_at FROM cards")],
            "reviews": [dict(r) for r in conn.execute(
                "SELECT id, card_id, rating, mode, correct, elapsed_ms, answer, reviewed_at, "
                "client_token FROM reviews")],
            "attempts": [dict(r) for r in conn.execute(
                "SELECT id, review_id, kind, prompt, expected, answer, verdict, score, "
                "feedback_json, created_at FROM attempts")],
            "sentences": [dict(r) for r in conn.execute(
                "SELECT id, en, zh, source, level, notes, created_at, word_count, practice_count, "
                "best_score, last_practiced, zh_engine, favorite FROM sentences")],
            "sentence_practice": [dict(r) for r in conn.execute(
                "SELECT id, sentence_id, direction, answer, score, engine, feedback_json, "
                "created_at FROM sentence_practice")],
            "sentence_words": [dict(r) for r in conn.execute(
                "SELECT sentence_id, word_id FROM sentence_words")],
            "exams": [dict(r) for r in conn.execute(
                "SELECT id, exam_date, paper, qtype, total, correct, causes, note, created_at "
                "FROM exams")],
            "settings": [dict(r) for r in conn.execute(
                "SELECT key, value FROM settings")],
            "feedback": [dict(r) for r in conn.execute(
                "SELECT id, created_at, local_date, source, target_type, target_id, content, "
                "mood, available_minutes, tags FROM feedback")],
            "plan_adjustments": [dict(r) for r in conn.execute(
                "SELECT id, date, before_json, after_json, reason, engine, status, created_at, "
                "decided_at, rolled_back_at, feedback_id FROM plan_adjustments")],
            "daily_plans": [dict(r) for r in conn.execute(
                "SELECT date, plan_json, source, updated_at FROM daily_plans")],
            "ai_word_cards": [dict(r) for r in conn.execute(
                "SELECT id, word_id, model_key, prompt_version, payload_json, created_at "
                "FROM ai_word_cards")],
            "chat_messages": [dict(r) for r in conn.execute(
                "SELECT id, role, content, engine, model, created_at FROM chat_messages")],
            "generated_items": [dict(r) for r in conn.execute(
                "SELECT id, word_id, kind, payload_json, engine, model, created_at "
                "FROM generated_items")],
            # providers：只导出非密钥配置，绝不包含 api_key / api_key_enc
            "providers": [dict(r) for r in conn.execute(
                "SELECT name, label, kind, base_url, model, timeout, enabled, max_tokens, "
                "connect_timeout, read_timeout, price_json, consent_at FROM providers")],
            "role_map": [dict(r) for r in conn.execute(
                "SELECT role, provider, model FROM role_map")],
        }
        schema_version = db.current_schema_version(conn)
    return {
        "version": BACKUP_VERSION,
        "schema_version": schema_version,
        "exported_at": db.utcnow(),
        "tables": tables,
    }


def _rows(tables: dict, name: str) -> list[dict]:
    return [r for r in (tables.get(name) or []) if isinstance(r, dict)]


def _v(row: dict, key: str, default=None):
    val = row.get(key, default)
    return default if val is None else val


def _valid_provider_base(url: str) -> bool:
    """恢复备份时校验 base_url：仅 http/https、无内嵌凭据、非元数据/链路本地地址。

    复用 AI 客户端的静态校验（不做 DNS 解析，避免离线恢复时卡住）；
    真正的连接阶段还有一次完整校验。
    """
    try:
        from .ai import client as ai_client

        ai_client.validate_base_url(url, resolve_dns=False)
        return True
    except Exception:
        return False


def restore_payload(payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("tables"), dict):
        raise ValueError("备份格式不对")
    tables = payload["tables"]
    counts: dict[str, int] = {}

    with db.get_db() as conn:
        db.apply_migrations(conn)

        # 清空学习数据（保留当前加密 Key，只依赖 providers 表非密钥列更新）
        conn.execute("DELETE FROM sentence_words")
        conn.execute("DELETE FROM sentence_practice")
        conn.execute("DELETE FROM attempts")
        conn.execute("DELETE FROM reviews")
        conn.execute("DELETE FROM cards")
        conn.execute("DELETE FROM wordbook_entries")
        conn.execute("DELETE FROM wordbooks")
        conn.execute("DELETE FROM words")
        conn.execute("DELETE FROM sentences")
        conn.execute("DELETE FROM exams")
        conn.execute("DELETE FROM feedback")
        conn.execute("DELETE FROM plan_adjustments")
        conn.execute("DELETE FROM daily_plans")
        conn.execute("DELETE FROM ai_word_cards")
        conn.execute("DELETE FROM chat_messages")
        conn.execute("DELETE FROM generated_items")
        conn.execute("DELETE FROM settings")

        rows = _rows(tables, "words")
        if rows:
            conn.executemany(
                """INSERT INTO words(id, headword, sw, lemma, ipa_uk, ipa_us, trans_json,
                                     def_en, pos_json, exchange, freq_rank, collins,
                                     oxford, tags, is_phrase)
                   VALUES (:id, :headword, :sw, :lemma, :ipa_uk, :ipa_us, :trans_json,
                           :def_en, :pos_json, :exchange, :freq_rank, :collins,
                           :oxford, :tags, :is_phrase)""",
                [{
                    "id": _v(r, "id"), "headword": _v(r, "headword", ""),
                    "sw": _v(r, "sw", ""), "lemma": _v(r, "lemma"),
                    "ipa_uk": _v(r, "ipa_uk"), "ipa_us": _v(r, "ipa_us"),
                    "trans_json": _v(r, "trans_json", "[]"), "def_en": _v(r, "def_en"),
                    "pos_json": _v(r, "pos_json", "[]"), "exchange": _v(r, "exchange"),
                    "freq_rank": _v(r, "freq_rank"), "collins": _v(r, "collins"),
                    "oxford": _v(r, "oxford"), "tags": _v(r, "tags", ""),
                    "is_phrase": _v(r, "is_phrase", 0),
                } for r in rows],
            )
        counts["words"] = len(rows)

        rows = _rows(tables, "wordbooks")
        if rows:
            conn.executemany(
                """INSERT INTO wordbooks(id, name, description, kind, word_count, created_at, source)
                   VALUES (:id, :name, :description, :kind, :word_count, :created_at, :source)""",
                [{
                    "id": _v(r, "id"), "name": _v(r, "name", ""),
                    "description": _v(r, "description", ""), "kind": _v(r, "kind", "imported"),
                    "word_count": _v(r, "word_count", 0), "created_at": _v(r, "created_at", ""),
                    "source": _v(r, "source", "user"),
                } for r in rows],
            )
        counts["wordbooks"] = len(rows)

        rows = _rows(tables, "wordbook_entries")
        if rows:
            conn.executemany(
                """INSERT INTO wordbook_entries(wordbook_id, word_id, seq, sense_rank,
                                                trans_json, pos_json, ipa_uk, ipa_us,
                                                exchange, tags)
                   VALUES (:wordbook_id, :word_id, :seq, :sense_rank,
                           :trans_json, :pos_json, :ipa_uk, :ipa_us,
                           :exchange, :tags)""",
                [{
                    "wordbook_id": _v(r, "wordbook_id"), "word_id": _v(r, "word_id"),
                    "seq": _v(r, "seq", 0), "sense_rank": _v(r, "sense_rank", 0),
                    "trans_json": _v(r, "trans_json"), "pos_json": _v(r, "pos_json"),
                    "ipa_uk": _v(r, "ipa_uk"), "ipa_us": _v(r, "ipa_us"),
                    "exchange": _v(r, "exchange"), "tags": _v(r, "tags"),
                } for r in rows],
            )
        counts["wordbook_entries"] = len(rows)

        rows = _rows(tables, "cards")
        if rows:
            conn.executemany(
                """INSERT INTO cards(id, wordbook_id, word_id, state, step, stability,
                                     difficulty, due, last_review, reps, lapses,
                                     suspended, created_at)
                   VALUES (:id, :wordbook_id, :word_id, :state, :step, :stability,
                           :difficulty, :due, :last_review, :reps, :lapses,
                           :suspended, :created_at)""",
                [{
                    "id": _v(r, "id"), "wordbook_id": _v(r, "wordbook_id"),
                    "word_id": _v(r, "word_id"), "state": _v(r, "state", 1),
                    "step": _v(r, "step"), "stability": _v(r, "stability"),
                    "difficulty": _v(r, "difficulty"),
                    "due": _v(r, "due", "1970-01-01T00:00:00+00:00"),
                    "last_review": _v(r, "last_review"), "reps": _v(r, "reps", 0),
                    "lapses": _v(r, "lapses", 0), "suspended": _v(r, "suspended", 0),
                    "created_at": _v(r, "created_at", ""),
                } for r in rows],
            )
        counts["cards"] = len(rows)

        rows = _rows(tables, "reviews")
        if rows:
            conn.executemany(
                """INSERT INTO reviews(id, card_id, rating, mode, correct, elapsed_ms,
                                       answer, reviewed_at, client_token)
                   VALUES (:id, :card_id, :rating, :mode, :correct, :elapsed_ms,
                           :answer, :reviewed_at, :client_token)""",
                [{
                    "id": _v(r, "id"), "card_id": _v(r, "card_id"),
                    "rating": _v(r, "rating", 1), "mode": _v(r, "mode", "spell"),
                    "correct": _v(r, "correct", 1), "elapsed_ms": _v(r, "elapsed_ms", 0),
                    "answer": _v(r, "answer"), "reviewed_at": _v(r, "reviewed_at", ""),
                    "client_token": _v(r, "client_token", ""),
                } for r in rows],
            )
        counts["reviews"] = len(rows)

        rows = _rows(tables, "attempts")
        if rows:
            conn.executemany(
                """INSERT INTO attempts(id, review_id, kind, prompt, expected, answer,
                                        verdict, score, feedback_json, created_at)
                   VALUES (:id, :review_id, :kind, :prompt, :expected, :answer,
                           :verdict, :score, :feedback_json, :created_at)""",
                [{
                    "id": _v(r, "id"), "review_id": _v(r, "review_id"),
                    "kind": _v(r, "kind", ""), "prompt": _v(r, "prompt", ""),
                    "expected": _v(r, "expected", ""), "answer": _v(r, "answer", ""),
                    "verdict": _v(r, "verdict", ""), "score": _v(r, "score"),
                    "feedback_json": _v(r, "feedback_json"),
                    "created_at": _v(r, "created_at", ""),
                } for r in rows],
            )
        counts["attempts"] = len(rows)

        rows = _rows(tables, "sentences")
        if rows:
            conn.executemany(
                """INSERT INTO sentences(id, en, zh, source, level, notes, created_at,
                                         word_count, practice_count, best_score,
                                         last_practiced, zh_engine, favorite)
                   VALUES (:id, :en, :zh, :source, :level, :notes, :created_at,
                           :word_count, :practice_count, :best_score,
                           :last_practiced, :zh_engine, :favorite)""",
                [{
                    "id": _v(r, "id"), "en": _v(r, "en", ""), "zh": _v(r, "zh"),
                    "source": _v(r, "source", ""), "level": _v(r, "level", "mid"),
                    "notes": _v(r, "notes"), "created_at": _v(r, "created_at", ""),
                    "word_count": _v(r, "word_count", len(str(_v(r, "en", "")).split())),
                    "practice_count": _v(r, "practice_count", 0),
                    "best_score": _v(r, "best_score"),
                    "last_practiced": _v(r, "last_practiced"),
                    "zh_engine": _v(r, "zh_engine", ""),
                    "favorite": _v(r, "favorite", 0),
                } for r in rows],
            )
        counts["sentences"] = len(rows)

        rows = _rows(tables, "sentence_practice")
        if rows:
            conn.executemany(
                """INSERT INTO sentence_practice(id, sentence_id, direction, answer, score,
                                                 engine, feedback_json, created_at)
                   VALUES (:id, :sentence_id, :direction, :answer, :score,
                           :engine, :feedback_json, :created_at)""",
                [{
                    "id": _v(r, "id"), "sentence_id": _v(r, "sentence_id"),
                    "direction": _v(r, "direction", "en2zh"),
                    "answer": _v(r, "answer", ""), "score": _v(r, "score"),
                    "engine": _v(r, "engine", ""), "feedback_json": _v(r, "feedback_json"),
                    "created_at": _v(r, "created_at", ""),
                } for r in rows],
            )
        counts["sentence_practice"] = len(rows)

        rows = _rows(tables, "sentence_words")
        if rows:
            conn.executemany(
                "INSERT INTO sentence_words(sentence_id, word_id) VALUES (:sentence_id, :word_id)",
                [{"sentence_id": _v(r, "sentence_id"), "word_id": _v(r, "word_id")} for r in rows],
            )
        counts["sentence_words"] = len(rows)

        rows = _rows(tables, "exams")
        if rows:
            conn.executemany(
                """INSERT INTO exams(id, exam_date, paper, qtype, total, correct,
                                     causes, note, created_at)
                   VALUES (:id, :exam_date, :paper, :qtype, :total, :correct,
                           :causes, :note, :created_at)""",
                [{
                    "id": _v(r, "id"), "exam_date": _v(r, "exam_date", ""),
                    "paper": _v(r, "paper", ""), "qtype": _v(r, "qtype", ""),
                    "total": _v(r, "total", 0), "correct": _v(r, "correct", 0),
                    "causes": _v(r, "causes", ""), "note": _v(r, "note", ""),
                    "created_at": _v(r, "created_at", ""),
                } for r in rows],
            )
        counts["exams"] = len(rows)

        rows = _rows(tables, "settings")
        allowed_keys = config.public_settings()
        restored_settings = 0
        for r in rows:
            key = _v(r, "key", "")
            if not key or key == "schema_version" or key not in allowed_keys:
                continue
            raw_value = str(_v(r, "value", ""))
            # 恢复备份不能替用户预先同意“数据外发云端”，必须重新确认
            if key == "cloud_share_consent":
                value = "0"
            elif key == "custom_ca_file":
                value = config.validate_ca_file(raw_value)
            else:
                try:
                    value = config.normalize_setting_value(key, raw_value)
                except ValueError:
                    continue
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            restored_settings += 1
        counts["settings"] = restored_settings

        rows = _rows(tables, "feedback")
        if rows:
            conn.executemany(
                """INSERT INTO feedback(id, created_at, local_date, source, target_type,
                                        target_id, content, mood, available_minutes, tags)
                   VALUES (:id, :created_at, :local_date, :source, :target_type,
                           :target_id, :content, :mood, :available_minutes, :tags)""",
                [{
                    "id": _v(r, "id"), "created_at": _v(r, "created_at", ""),
                    "local_date": _v(r, "local_date", ""), "source": _v(r, "source", ""),
                    "target_type": _v(r, "target_type", ""),
                    "target_id": _v(r, "target_id", ""), "content": _v(r, "content", ""),
                    "mood": _v(r, "mood"), "available_minutes": _v(r, "available_minutes"),
                    "tags": _v(r, "tags", ""),
                } for r in rows],
            )
        counts["feedback"] = len(rows)

        rows = _rows(tables, "plan_adjustments")
        if rows:
            conn.executemany(
                """INSERT INTO plan_adjustments(id, date, before_json, after_json, reason,
                                                engine, status, created_at, decided_at,
                                                rolled_back_at, feedback_id)
                   VALUES (:id, :date, :before_json, :after_json, :reason, :engine,
                           :status, :created_at, :decided_at, :rolled_back_at, :feedback_id)""",
                [{
                    "id": _v(r, "id"), "date": _v(r, "date", ""),
                    "before_json": _v(r, "before_json", "{}"),
                    "after_json": _v(r, "after_json", "{}"),
                    "reason": _v(r, "reason", ""), "engine": _v(r, "engine", "rule"),
                    "status": _v(r, "status", "applied"),
                    "created_at": _v(r, "created_at", ""),
                    "decided_at": _v(r, "decided_at", ""),
                    "rolled_back_at": _v(r, "rolled_back_at", ""),
                    "feedback_id": _v(r, "feedback_id"),
                } for r in rows],
            )
        counts["plan_adjustments"] = len(rows)

        rows = _rows(tables, "daily_plans")
        if rows:
            conn.executemany(
                """INSERT INTO daily_plans(date, plan_json, source, updated_at)
                   VALUES (:date, :plan_json, :source, :updated_at)""",
                [{
                    "date": _v(r, "date", ""), "plan_json": _v(r, "plan_json", "{}"),
                    "source": _v(r, "source", "rule"), "updated_at": _v(r, "updated_at", ""),
                } for r in rows],
            )
        counts["daily_plans"] = len(rows)

        rows = _rows(tables, "ai_word_cards")
        if rows:
            conn.executemany(
                """INSERT INTO ai_word_cards(id, word_id, model_key, prompt_version,
                                             payload_json, created_at)
                   VALUES (:id, :word_id, :model_key, :prompt_version, :payload_json,
                           :created_at)""",
                [{
                    "id": _v(r, "id"), "word_id": _v(r, "word_id"),
                    "model_key": _v(r, "model_key", ""),
                    "prompt_version": _v(r, "prompt_version", "1"),
                    "payload_json": _v(r, "payload_json", "{}"),
                    "created_at": _v(r, "created_at", ""),
                } for r in rows],
            )
        counts["ai_word_cards"] = len(rows)

        rows = _rows(tables, "chat_messages")
        if rows:
            conn.executemany(
                """INSERT INTO chat_messages(id, role, content, engine, model, created_at)
                   VALUES (:id, :role, :content, :engine, :model, :created_at)""",
                [{
                    "id": _v(r, "id"), "role": _v(r, "role", "user"),
                    "content": _v(r, "content", ""), "engine": _v(r, "engine", ""),
                    "model": _v(r, "model", ""), "created_at": _v(r, "created_at", ""),
                } for r in rows],
            )
        counts["chat_messages"] = len(rows)

        rows = _rows(tables, "generated_items")
        if rows:
            conn.executemany(
                """INSERT INTO generated_items(id, word_id, kind, payload_json, engine,
                                               model, created_at)
                   VALUES (:id, :word_id, :kind, :payload_json, :engine, :model,
                           :created_at)""",
                [{
                    "id": _v(r, "id"), "word_id": _v(r, "word_id"),
                    "kind": _v(r, "kind", "cloze"), "payload_json": _v(r, "payload_json", "{}"),
                    "engine": _v(r, "engine", "rule"), "model": _v(r, "model", ""),
                    "created_at": _v(r, "created_at", ""),
                } for r in rows],
            )
        counts["generated_items"] = len(rows)

        # providers：恢复非密钥配置；若 base_url/kind 变化则清空本机已存 Key，
        # 防止备份把旧 Key 引到攻击者地址（密钥外泄）。新端点从不写入 Key。
        rows = _rows(tables, "providers")
        restored_providers = 0
        key_cleared: list[str] = []
        for r in rows:
            name = _v(r, "name", "")
            if not name:
                continue
            new_base = str(_v(r, "base_url", "")).strip().rstrip("/")
            new_kind = "cloud" if _v(r, "kind", "local") == "cloud" else "local"
            if not _valid_provider_base(new_base):
                continue
            existing = conn.execute(
                "SELECT name, base_url, kind, api_key_enc FROM providers WHERE name = ?",
                (name,),
            ).fetchone()
            if existing:
                base_changed = (existing["base_url"] or "").rstrip("/") != new_base
                kind_changed = (existing["kind"] or "local") != new_kind
                had_key = bool(existing["api_key_enc"])
                if base_changed or kind_changed:
                    conn.execute(
                        "UPDATE providers SET api_key_enc = '', api_key = '' WHERE name = ?",
                        (name,),
                    )
                    if had_key:
                        key_cleared.append(name)
                conn.execute(
                    """UPDATE providers SET label = ?, kind = ?, base_url = ?, model = ?,
                                             timeout = ?, enabled = ?, max_tokens = ?,
                                             connect_timeout = ?, read_timeout = ?,
                                             price_json = ?, consent_at = ?
                       WHERE name = ?""",
                    (
                        _v(r, "label", ""), new_kind,
                        new_base, _v(r, "model", ""),
                        int(_v(r, "timeout", 180)), int(_v(r, "enabled", 1)),
                        int(_v(r, "max_tokens", 0)), int(_v(r, "connect_timeout", 10)),
                        int(_v(r, "read_timeout", 180)), _v(r, "price_json", "{}"),
                        _v(r, "consent_at", ""), name,
                    ),
                )
            else:
                conn.execute(
                    """INSERT INTO providers(name, label, kind, base_url, api_key, api_key_enc,
                                             model, timeout, enabled, max_tokens,
                                             connect_timeout, read_timeout, price_json,
                                             consent_at)
                       VALUES (?, ?, ?, ?, '', '', ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        name, _v(r, "label", ""), new_kind,
                        new_base, _v(r, "model", ""),
                        int(_v(r, "timeout", 180)), int(_v(r, "enabled", 1)),
                        int(_v(r, "max_tokens", 0)), int(_v(r, "connect_timeout", 10)),
                        int(_v(r, "read_timeout", 180)), _v(r, "price_json", "{}"),
                        _v(r, "consent_at", ""),
                    ),
                )
            restored_providers += 1
        counts["providers"] = restored_providers

        rows = _rows(tables, "role_map")
        known_roles = {rd["key"] for rd in config.ROLES}
        valid_providers = {
            r["name"] for r in conn.execute("SELECT name FROM providers").fetchall()
        }
        restored_roles = 0
        for r in rows:
            role = _v(r, "role", "")
            provider = _v(r, "provider", "")
            if not role or role not in known_roles:
                continue
            if provider and provider not in valid_providers:
                continue
            conn.execute(
                "INSERT INTO role_map(role, provider, model) VALUES (?, ?, ?) "
                "ON CONFLICT(role) DO UPDATE SET provider = excluded.provider, "
                "model = excluded.model",
                (role, provider, _v(r, "model", "")),
            )
            restored_roles += 1
        counts["role_map"] = restored_roles

    return {
        "restored": counts,
        "key_cleared": key_cleared,
        "from_version": payload.get("version", 1),
        "schema_version": payload.get("schema_version", 0),
    }
