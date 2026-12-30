"""新增功能测试：桌面鉴权、密钥加密、迁移、计划调整、预算降级、错题本、文案守卫。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _client(tmp_path, monkeypatch, desktop: bool = False, token: str = ""):
    schema = Path(__file__).resolve().parents[1] / "app" / "core" / "schema.sql"
    from app.core import config, db as dbmod, security

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "WORDBOOK_DIR", tmp_path / "wordbooks")
    monkeypatch.setattr(config, "TTS_DIR", tmp_path / "tts")
    monkeypatch.setattr(config, "SCHEMA_PATH", schema)
    monkeypatch.setattr(dbmod.config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(dbmod.config, "SCHEMA_PATH", schema)
    if desktop:
        monkeypatch.setenv("ET_DESKTOP", "1")
        monkeypatch.setenv(security.SESSION_ENV, token)
    else:
        monkeypatch.delenv("ET_DESKTOP", raising=False)
        monkeypatch.delenv(security.SESSION_ENV, raising=False)

    import importlib
    import app.main as main_mod
    importlib.reload(main_mod)
    dbmod.init_db()
    from fastapi.testclient import TestClient
    return TestClient(main_mod.app)


def seed(client, n: int = 12, wordbook: str = "kaoyan-5500") -> None:
    entries = [{
        "headword": f"word{i:03d}", "trans": [f"v. 释义{i}"], "pos": ["v"],
        "freq_rank": 2000 + i,
    } for i in range(n)]
    r = client.post("/api/wordbooks", json={
        "id": wordbook, "name": "测试词本", "entries": entries,
    })
    assert r.status_code == 200, r.text


class TestDesktopAuth:
    def test_api_requires_token_and_session_cookie(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch, desktop=True, token="tok-abc")
        with c:
            assert c.get("/api/today").status_code == 401
            assert c.get("/api/today", headers={"X-ET-Token": "wrong"}).status_code == 401
            assert c.get("/api/today", headers={"X-ET-Token": "tok-abc"}).status_code == 200
            r = c.get("/auth/session?token=tok-abc", follow_redirects=False)
            assert r.status_code == 302
            assert "et_session" in (r.headers.get("set-cookie") or "")
            # 已持有效 cookie 时，坏的 token/code 仍回到首页（不再返回 401 JSON）
            assert c.get("/auth/session?token=bad", follow_redirects=False).status_code == 302
            # 未持 cookie 的客户端使用坏 token 必须 401
            c.cookies.clear()
            assert c.get("/auth/session?token=bad", follow_redirects=False).status_code == 401
            # 生产模式关闭 docs/openapi
            assert c.get("/docs").status_code == 404
            assert c.get("/openapi.json").status_code == 404
            # 首页静态资源仍可访问
            assert c.get("/").status_code == 200


class TestKeySecurity:
    def test_key_roundtrip_mask_redact(self, monkeypatch):
        from app.core import security

        class FakeStore:
            name = "fake"
            def protect(self, plain): return "enc:" + plain[::-1]
            def unprotect(self, token):
                if not token.startswith("enc:"):
                    raise security.KeyDecryptError("bad")
                return token[4:][::-1]

        monkeypatch.setattr(security, "_store", FakeStore())
        enc = security.encrypt_key("sk-secret-abcd1234")
        assert enc.startswith("enc:") and "sk-secret" not in enc
        assert security.decrypt_key(enc) == "sk-secret-abcd1234"
        masked = security.mask_key("sk-secret-abcd1234")
        assert masked.endswith("1234") and "secret" not in masked
        assert security.decrypt_key("garbage-token") is None
        plain, state = security.stored_key("garbage-token")
        assert plain == "" and state == "unreadable"
        out = security.redact("Authorization: Bearer sk-1234567890abcdef api_key=abc")
        assert "1234567890abcdef" not in out

    def test_provider_api_never_returns_plaintext_key(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/providers", json={
                "name": "cloud-key-test", "label": "云端", "kind": "cloud",
                "base_url": "https://gateway.example.com/v1", "api_key": "sk-verysecret-9999",
                "model": "m", "timeout": 60, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 5, "read_timeout": 60, "price_json": "{}",
            })
            assert r.status_code == 200
            items = c.get("/api/providers").json()["items"]
            p = next(x for x in items if x["name"] == "cloud-key-test")
            assert p["has_key"] is True and p["key_state"] == "ok"
            assert "api_key" not in p
            assert "verysecret" not in json.dumps(items)
            # 编辑但不传 api_key：原 Key 保留
            c.post("/api/providers", json={
                "name": "cloud-key-test", "label": "改名", "kind": "cloud",
                "base_url": "https://gateway.example.com/v1", "model": "m2",
                "timeout": 60, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 5, "read_timeout": 60, "price_json": "{}",
            })
            p = next(x for x in c.get("/api/providers").json()["items"] if x["name"] == "cloud-key-test")
            assert p["has_key"] is True and p["model"] == "m2"
            # 备份不含密钥字段
            snap = c.get("/api/backup").json()
            for row in snap["tables"]["providers"]:
                assert "api_key" not in row and "api_key_enc" not in row


class TestMigrations:
    def test_fresh_db_reports_latest_version(self, tmp_path, monkeypatch):
        from app.core import db as dbmod
        c = _client(tmp_path, monkeypatch)
        with c:
            with dbmod.get_db() as conn:
                assert dbmod.current_schema_version(conn) == dbmod.SCHEMA_VERSION

    def test_legacy_db_upgraded_and_key_encrypted(self, tmp_path, monkeypatch):
        import sqlite3
        from app.core import config, db as dbmod, security

        db_file = tmp_path / "legacy.db"
        conn = sqlite3.connect(db_file)
        conn.executescript(
            """
            CREATE TABLE providers(name TEXT PRIMARY KEY, label TEXT, base_url TEXT,
                api_key TEXT, model TEXT, timeout INTEGER, enabled INTEGER);
            INSERT INTO providers VALUES ('local-qwen','旧标签','http://127.0.0.1:1234/v1','sk-old','old',60,1);
            CREATE TABLE sentences(id INTEGER PRIMARY KEY, en TEXT, zh TEXT, source TEXT,
                level TEXT, notes TEXT, created_at TEXT);
            CREATE TABLE words(id INTEGER PRIMARY KEY, headword TEXT);
            CREATE TABLE cards(id INTEGER PRIMARY KEY, wordbook_id TEXT, word_id INTEGER);
            CREATE TABLE reviews(id INTEGER PRIMARY KEY, card_id INTEGER, reviewed_at TEXT);
            CREATE TABLE attempts(id INTEGER PRIMARY KEY, kind TEXT, created_at TEXT);
            """
        )
        conn.commit()
        conn.close()

        monkeypatch.setattr(config, "DB_PATH", db_file)
        monkeypatch.setattr(dbmod.config, "DB_PATH", db_file)
        schema = Path(__file__).resolve().parents[1] / "app" / "core" / "schema.sql"
        monkeypatch.setattr(config, "SCHEMA_PATH", schema)
        monkeypatch.setattr(dbmod.config, "SCHEMA_PATH", schema)
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        for name in ("WORDBOOK_DIR", "ECDICT_DIR", "TTS_DIR",
                     "LOG_DIR", "WEBVIEW_DIR"):
            monkeypatch.setattr(config, name, tmp_path / name.lower())
        dbmod.init_db()

        with dbmod.get_db() as c:
            assert dbmod.current_schema_version(c) == dbmod.SCHEMA_VERSION
            row = c.execute("SELECT * FROM providers WHERE name='local-lmstudio'").fetchone()
            assert row is not None
            assert row["api_key"] == ""
            assert row["api_key_enc"].startswith(("dpapi:", "b64:", "plain:"))
            assert security.decrypt_key(row["api_key_enc"]) == "sk-old"
            cols = {r["name"] for r in c.execute("PRAGMA table_info(sentences)")}
            assert {"word_count", "practice_count", "best_score", "favorite"} <= cols


class TestBackupV2:
    def test_backup_and_restore_roundtrip_with_new_tables(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            seed(c, 3)
            q = c.get("/api/queue").json()["items"]
            item = next(i for i in q if i["mode"] == "spell")
            c.post("/api/answer", json={
                "wordbook_id": "kaoyan-5500", "word_id": item["word_id"],
                "mode": "spell", "answer": "wrong", "elapsed_ms": 1000,
            })
            c.post("/api/sentences/import", json={
                "text": "Although the plan was ambitious, the team delivered it on time.",
                "source": "t",
            })
            sid = c.get("/api/sentences").json()["items"][0]["id"]
            c.patch(f"/api/sentences/{sid}", json={"favorite": True})
            snap = c.get("/api/backup").json()
            assert snap["version"] == 2 and snap["schema_version"] == 14
            assert len(snap["tables"]["sentences"]) == 1
            assert snap["tables"]["sentences"][0]["favorite"] == 1
            r = c.post("/api/backup/restore", json=snap)
            assert r.status_code == 200, r.text
            assert c.get("/api/sentences?state=favorite").json()["total"] == 1
            assert c.get("/api/today").json()["learned"] == 1

    def test_legacy_v1_backup_restores_with_defaults(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            payload = {
                "version": 1,
                "tables": {
                    "words": [{
                        "id": 1, "headword": "alpha", "sw": "alpha", "trans_json": "[\"n. 阿尔法\"]",
                        "pos_json": "[]", "tags": "", "is_phrase": 0,
                    }],
                    "sentences": [{
                        "id": 5, "en": "This is a legacy sentence.", "zh": None,
                        "source": "old", "level": "mid", "notes": None,
                        "created_at": "2025-01-01T00:00:00+00:00",
                    }],
                },
            }
            r = c.post("/api/backup/restore", json=payload)
            assert r.status_code == 200, r.text
            s = c.get("/api/sentences").json()["items"][0]
            assert s["word_count"] == 5 and s["favorite"] == 0


class TestPlanAdjust:
    def test_checkin_adjust_confirm_rollback(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            seed(c, 5)
            c.post("/api/settings", json={"values": {
                "new_per_day": "40", "review_per_day": "100", "daily_minutes": "60",
            }})
            r = c.post("/api/plan/feedback", json={
                "content": "今天只有二十分钟", "mood": 3, "available_minutes": 20,
                "source": "checkin", "use_ai": False,
            })
            assert r.status_code == 200, r.text
            adj = r.json()
            assert adj["engine"] == "rule" and adj["changes"]
            assert adj["before"]["new_per_day"] == 40
            assert adj["after"]["new_per_day"] < 40
            # 未确认不生效
            assert c.get("/api/settings").json()["new_per_day"] == "40"
            assert c.post(f"/api/plan/adjustments/{adj['id']}/confirm").status_code == 200
            assert c.get("/api/settings").json()["new_per_day"] == str(adj["after"]["new_per_day"])
            assert c.post(f"/api/plan/adjustments/{adj['id']}/rollback").status_code == 200
            s = c.get("/api/settings").json()
            assert s["new_per_day"] == "40" and s["daily_minutes"] == "60"

    def test_daily_limit(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            for _ in range(2):
                r = c.post("/api/plan/feedback", json={
                    "content": "短时间", "available_minutes": 20, "source": "checkin", "use_ai": False,
                })
                assert r.status_code == 200
            r = c.post("/api/plan/feedback", json={
                "content": "第三次", "available_minutes": 20, "source": "checkin", "use_ai": False,
            })
            assert r.status_code == 429

    def test_reject_and_low_mood_rule(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/plan/feedback", json={"content": "累", "mood": 1, "use_ai": False})
            r = c.post("/api/plan/feedback", json={"content": "还是累", "mood": 1, "use_ai": False})
            adj = r.json()
            assert adj["after"]["pause_new"] is True
            assert adj["after"]["focus"] == "review"
            c.post(f"/api/plan/adjustments/{adj['id']}/reject")
            assert c.get("/api/plan/adjustments").json()["items"][0]["status"] == "rejected"

    def test_plan_today(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            seed(c, 30)
            r = c.get("/api/plan/today")
            assert r.status_code == 200
            plan = r.json()
            assert plan["tasks"] and plan["total_minutes"] >= 0
            assert "available_minutes" in plan

    def test_manual_plan_settings_and_queue_focus(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            seed(c, 10)
            r = c.put("/api/plan/settings", json={
                "new_per_day": 7, "review_per_day": 40, "daily_minutes": 35,
                "focus": "dictation", "pause_new": False,
            })
            assert r.status_code == 200, r.text
            plan = r.json()
            assert plan["available_minutes"] == 35 and plan["new_per_day"] == 7
            assert plan["focus"] == "dictation"
            assert plan["total_minutes"] <= 35 or plan["tasks"][0]["count"] == 0
            s = c.get("/api/settings").json()
            assert s["new_per_day"] == "7" and s["plan_focus"] == "dictation"
            # 只影响当前队列的 focus 覆盖
            q = c.get("/api/queue?mode=mixed&focus=dictation").json()
            assert any(i["mode"] == "dictation" for i in q["items"])
            # 手动保存不占用 AI 签到调整次数，且可在当天多次修改
            for _ in range(3):
                assert c.put("/api/plan/settings", json={
                    "new_per_day": 5, "review_per_day": 20, "daily_minutes": 20,
                    "focus": "review", "pause_new": True,
                }).status_code == 200
            # 非法参数 422
            bad = c.put("/api/plan/settings", json={
                "new_per_day": 999, "review_per_day": 20, "daily_minutes": 20,
                "focus": "review", "pause_new": False,
            })
            assert bad.status_code == 422

    def test_duplicate_attempts_not_written_for_answer(self, tmp_path, monkeypatch):
        from app.core import db as dbmod
        c = _client(tmp_path, monkeypatch)
        with c:
            seed(c, 2)
            q = c.get("/api/queue").json()["items"]
            item = next(i for i in q if i["mode"] == "recall")
            r = c.post("/api/answer", json={
                "wordbook_id": "kaoyan-5500", "word_id": item["word_id"],
                "mode": "recall", "answer": "释义0", "elapsed_ms": 1000,
            })
            assert r.status_code == 200
            with dbmod.get_db() as conn:
                n = conn.execute("SELECT COUNT(*) AS n FROM attempts WHERE kind='recall'").fetchone()["n"]
            assert n == 1

    def test_sentence_samples_and_translation_stats(self, tmp_path, monkeypatch):
        from app.core import db as dbmod
        c = _client(tmp_path, monkeypatch)
        with c:
            with dbmod.get_db() as conn:
                conn.execute("UPDATE providers SET enabled = 0")
            r = c.post("/api/sentences/samples")
            assert r.status_code == 200 and r.json()["inserted"] >= 5
            again = c.post("/api/sentences/samples").json()
            assert again["inserted"] == 0 and again["skipped"] >= 5
            # 中文译文句型只导入英文，zh2en 不可用；en2zh 可用
            g = c.post("/api/translate/grade", json={
                "source": "This is a test sentence for translation statistics.",
                "answer": "这是一个用于翻译统计的测试句子。",
                "direction": "en2zh", "persist": True,
            })
            assert g.status_code == 200
            st = c.get("/api/stats").json()
            assert st["translation"]["total"] == 1
            assert st["translation"]["rule_count"] == 1
            assert st["overview"]["today"]["minutes"] >= 0
            rep = c.get("/api/report").json()
            assert rep["data"]["长难句"]["总句数"] >= 5
            assert "翻译批改" in rep["data"]
            assert st["diagnosis"]["advice"]

    def test_exam_record_flow_updates_stats_and_report(self, tmp_path, monkeypatch):
        from app.core import db as dbmod
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/exams", json={
                "qtype": "阅读理解", "total": 20, "correct": 8,
                "causes": ["词汇不认识", "长难句没读懂"], "note": "错在定位",
                "paper": "2024 英一 Text1", "exam_date": dbmod.local_date(),
            })
            assert r.status_code == 200
            st = c.get("/api/stats").json()
            assert st["exams"]["sessions"] == 1
            assert st["exams"]["by_type"][0]["accuracy"] == 40.0
            assert st["exams"]["recent"][0]["paper"] == "2024 英一 Text1"
            assert st["error_tags"][0]["tag"] in ("词汇不认识", "长难句没读懂")
            assert any("真题" in a for a in st["diagnosis"]["advice"])
            rep = c.get("/api/report").json()
            assert rep["data"]["真卷成绩"][0]["accuracy"] == 40.0
            # 非法日期和越界数字拒绝
            assert c.post("/api/exams", json={
                "qtype": "阅读", "total": 10, "correct": 11, "causes": [], "note": "", "paper": "",
            }).status_code == 400
            assert c.post("/api/exams", json={
                "qtype": "阅读", "total": 10, "correct": 5, "causes": [], "note": "", "paper": "",
                "exam_date": "2026/12/20",
            }).status_code == 400


class TestAiFallbackAndRules:
    def test_hint_and_quiz_rule_fallback(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import db as dbmod
            with dbmod.get_db() as conn:
                conn.execute("UPDATE providers SET enabled = 0")
            r = c.post("/api/ai/hint", json={
                "word": "abandon", "trans": ["v. 放弃"], "pos": ["v"],
                "mode": "spell", "attempt": "", "hints_used": 0,
            }).json()
            assert r["engine"] == "rule" and "abandon" not in r["hint"].lower()
            r = c.post("/api/ai/quiz", json={
                "word": "abandon", "trans": ["v. 放弃"], "pos": ["v"],
                "exchange": "d:abandoned/p:abandoned",
            }).json()
            assert r["engine"] == "rule" and len(r["items"]) >= 1

    def test_mistakes_aggregation(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            seed(c, 3)
            q = c.get("/api/queue").json()["items"]
            item = next(i for i in q if i["mode"] == "spell")
            c.post("/api/answer", json={
                "wordbook_id": "kaoyan-5500", "word_id": item["word_id"],
                "mode": "spell", "answer": "zzzzzz", "elapsed_ms": 2000,
            })
            r = c.get("/api/mistakes").json()
            assert r["counts"]["words"] >= 1
            assert r["words"][0]["last_wrong_answer"] == "zzzzzz"
            assert c.get("/api/mistakes/queue").json()["count"] >= 1

    def test_budget_exceeded_skips_cloud(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import db as dbmod
            c.post("/api/providers", json={
                "name": "cloud-budget", "label": "云端", "kind": "cloud",
                "base_url": "https://example.invalid/v1", "api_key": "sk-x",
                "model": "m", "timeout": 5, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 2, "read_timeout": 5, "price_json": "{}",
            })
            c.post("/api/providers/role", json={"role": "explain", "provider": "cloud-budget"})
            with dbmod.get_db() as conn:
                conn.execute(
                    "INSERT INTO ai_logs(role, provider, model, ok, elapsed_ms, prompt_tokens, out_tokens, created_at) "
                    "VALUES ('grade','cloud-budget','m',1,10,1000,1000,?)", (dbmod.utcnow(),),
                )
                conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('budget_daily_tokens','500')")
                conn.execute("UPDATE providers SET enabled = 0 WHERE kind = 'local'")
            r = c.post("/api/ai/explain", json={"sentence": "Although it rained, we went out."})
            assert r.status_code == 200
            assert r.json()["engine"] == "rule" and r.json()["degraded"] is True

    def test_zh2en_rule_fallback_has_score(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import db as dbmod
            with dbmod.get_db() as conn:
                conn.execute("UPDATE providers SET enabled = 0")
            r = c.post("/api/translate/grade", json={
                "source": "环境很脆弱。", "answer": "The environment is fragile.",
                "direction": "zh2en", "persist": False,
            })
            assert r.status_code == 200
            body = r.json()
            assert body["engine"] == "rule" and 0 <= body["score"] <= 100 and body["summary"]

    def test_sentence_favorite_and_local_hint(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/sentences/import", json={
                "text": "Although the plan was ambitious, the team delivered it on time.",
                "source": "test",
            })
            sid = c.get("/api/sentences").json()["items"][0]["id"]
            r = c.patch(f"/api/sentences/{sid}", json={"favorite": True, "notes": "主干"})
            assert r.status_code == 200 and r.json()["favorite"] == 1
            assert c.get("/api/sentences?state=favorite").json()["total"] == 1
            full = c.get(f"/api/sentences/{sid}").json()
            assert "although" in full["local_hint"].lower()

    def test_system_status(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.get("/api/system/status")
            assert r.status_code == 200
            body = r.json()
            assert "tts" in body and "ai" in body and "version" in body


class TestCopyGuard:
    FORBIDDEN = [
        "模型不写死", "8GB", "Qwen3.5", "Qwen4", "Ling3", "ling3",
        "30~120", "run.bat", "每天一小时", "2027 · 每天一小时",
    ]

    def test_ui_copy_has_no_personal_notes(self):
        root = Path(__file__).resolve().parents[1]
        files = list((root / "web" / "src").rglob("*.tsx")) + list((root / "web" / "src").rglob("*.ts"))
        hits = []
        for f in files:
            if f.name in ("copy.ts", "help.ts"):
                continue
            txt = f.read_text(encoding="utf-8")
            for word in self.FORBIDDEN:
                if word in txt:
                    hits.append(f"{f.name}: {word}")
        assert not hits, hits

    def test_generic_exam_date_and_report_title(self):
        root = Path(__file__).resolve().parents[1]
        for rel in ("app/core/config.py", "app/core/analytics.py", "app/core/diagnosis.py",
                    "app/core/scheduler.py", "web/src/pages/Settings.tsx"):
            assert "2027-12-25" not in (root / rel).read_text(encoding="utf-8"), rel
        md = (root / "app/core/analytics.py").read_text(encoding="utf-8")
        assert "英语学习周报" in md and "考研英语周报" not in md
        prompts = (root / "app/core/ai/prompts.py").read_text(encoding="utf-8")
        assert "考研" not in prompts


class TestReleaseReadiness:
    def test_exam_date_optional_and_validated(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            today = c.get("/api/today").json()
            assert today["projection"]["days_until_exam"] is None
            assert today["projection"]["fits"] is None

            bad = c.post("/api/settings", json={"values": {"exam_date": "2027/12/25"}})
            assert bad.status_code == 400
            assert c.get("/api/settings").json()["exam_date"] == ""

            ok = c.post("/api/settings", json={"values": {"exam_date": "2030-01-02"}})
            assert ok.status_code == 200
            assert ok.json()["exam_date"] == "2030-01-02"
            proj = c.get("/api/today").json()["projection"]
            assert isinstance(proj["days_until_exam"], int) and proj["days_until_exam"] > 0
            assert isinstance(proj["fits"], bool)

            cleared = c.post("/api/settings", json={"values": {"exam_date": ""}})
            assert cleared.status_code == 200 and cleared.json()["exam_date"] == ""
            assert c.get("/api/today").json()["projection"]["days_until_exam"] is None

    def test_system_status_exposes_release_version(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            body = c.get("/api/system/status").json()
            assert body["version"] == "0.1.0-alpha.1"
