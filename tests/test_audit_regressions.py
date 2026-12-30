"""质量审计（2026-12-22）修复的回归测试。

覆盖：计划-队列预算一致、每日累计配额、统计口径统一与词本隔离、
计划调整状态机、词库生命周期与释义隔离、安全边界（base_url 变更清 Key、
云端外发一次性确认、CA 路径、请求体/输入上限）、评分边界、TTS/构建器、
桌面登录码与 Host/Origin 校验。
"""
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
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(config, "WEBVIEW_DIR", tmp_path / "webview")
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


def _seed(client, n=10, wordbook="kaoyan-5500", rank_base=2000):
    entries = [{
        "headword": f"word{i:03d}", "trans": [f"v. 释义{i}"], "pos": ["v"],
        "freq_rank": rank_base + i,
    } for i in range(n)]
    r = client.post("/api/wordbooks", json={"id": wordbook, "name": "测试", "entries": entries})
    assert r.status_code == 200, r.text


def _answer(client, word_id, mode, answer, wb="kaoyan-5500", **extra):
    body = {
        "wordbook_id": wb, "word_id": word_id, "mode": mode,
        "answer": answer, "elapsed_ms": 1000, **extra,
    }
    return client.post("/api/answer", json=body)


class TestPlanQueueConsistency:
    def test_queue_respects_plan_budget_and_focus(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 40)
            r = c.put("/api/plan/settings", json={
                "new_per_day": 30, "review_per_day": 100, "daily_minutes": 10,
                "focus": "mixed", "pause_new": False,
            })
            assert r.status_code == 200
            plan = c.get("/api/plan/today").json()
            q = c.get("/api/queue?mode=mixed").json()
            new_ids = {i["word_id"] for i in q["items"] if i["is_new"]}
            assert len(new_ids) <= plan["plan_new"]
            assert plan["total_minutes"] <= plan["available_minutes"] or plan["plan_new"] == 0

            # focus=mistakes 时队列不下发新词
            c.put("/api/plan/settings", json={
                "new_per_day": 30, "review_per_day": 100, "daily_minutes": 60,
                "focus": "mistakes", "pause_new": False,
            })
            q2 = c.get("/api/queue?mode=mixed").json()
            assert not any(i["is_new"] for i in q2["items"])

            # pause_new 时队列不下发新词，今日新词为 0
            c.put("/api/plan/settings", json={
                "new_per_day": 30, "review_per_day": 100, "daily_minutes": 60,
                "focus": "mixed", "pause_new": True,
            })
            today = c.get("/api/today").json()
            assert today["today_new"] == 0
            assert today["pause_new"] is True
            q3 = c.get("/api/queue?mode=mixed").json()
            assert not any(i["is_new"] for i in q3["items"])

    def test_daily_quota_is_cumulative_across_queue_calls(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 20)
            c.put("/api/plan/settings", json={
                "new_per_day": 3, "review_per_day": 50, "daily_minutes": 60,
                "focus": "mixed", "pause_new": False,
            })
            q = c.get("/api/queue?mode=mixed").json()
            first_new = [i for i in q["items"] if i["is_new"] and i["mode"] == "recognize"]
            assert len(first_new) == 3
            # 学掉一个新词（首次建卡），再取队列：新词配额应少一个
            w = first_new[0]
            r = _answer(c, w["word_id"], "recognize", "", self_rating=3)
            assert r.status_code == 200
            q2 = c.get("/api/queue?mode=mixed").json()
            new_ids = {i["word_id"] for i in q2["items"] if i["is_new"]}
            assert len(new_ids) == 2
            assert w["word_id"] not in new_ids

    def test_project_finish_paused_not_one_per_day(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 5)
            c.put("/api/plan/settings", json={
                "new_per_day": 0, "review_per_day": 50, "daily_minutes": 60,
                "focus": "mixed", "pause_new": False,
            })
            proj = c.get("/api/today").json()["projection"]
            assert proj["days_to_first_pass"] is None and proj["paused"] is True
            c.put("/api/plan/settings", json={
                "new_per_day": 2, "review_per_day": 50, "daily_minutes": 60,
                "focus": "mixed", "pause_new": True,
            })
            proj = c.get("/api/today").json()["projection"]
            assert proj["days_to_first_pass"] is None and proj["paused"] is True


class TestStatsConsistency:
    def test_recall_near_counts_as_wrong_everywhere(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/wordbooks", json={
                "id": "wb1", "name": "测试",
                "entries": [{"headword": "abandon", "trans": ["v. 放弃，抛弃，遗弃"]}],
            })
            assert r.status_code == 200
            wid = c.get("/api/words?wordbook_id=wb1").json()["items"][0]["id"]
            res = _answer(c, wid, "recall", "放弃", wb="wb1")
            assert res.json()["verdict"] == "near" and res.json()["correct"] is False
            s = c.get("/api/stats?wordbook_id=wb1").json()
            assert s["overview"]["today"]["wrong"] == 1
            assert s["daily"][-1]["wrong"] == 1
            assert s["modes"][0]["accuracy"] == 0.0
            assert s["hardest"][0]["lapses"] == 1
            m = c.get("/api/mistakes?wordbook_id=wb1").json()
            assert m["words"][0]["wrong_times"] == 1
            assert m["words"][0]["lapses"] == 1
            assert m["counts"]["missed_senses"] == 1

    def test_stats_are_isolated_per_wordbook(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            for wb, word in (("wbA", "abandon"), ("wbB", "zebra")):
                assert c.post("/api/wordbooks", json={
                    "id": wb, "name": wb,
                    "entries": [{"headword": word, "trans": ["v. 测试"]}],
                }).status_code == 200
            wid = c.get("/api/words?wordbook_id=wbA").json()["items"][0]["id"]
            _answer(c, wid, "spell", "wrong", wb="wbA")
            s_b = c.get("/api/stats?wordbook_id=wbB").json()
            assert s_b["overview"]["today"]["reviews"] == 0
            assert s_b["overview"]["streak"] == 0
            assert all(d["reviews"] == 0 for d in s_b["daily"])
            assert s_b["modes"] == []
            assert c.get("/api/today?wordbook_id=wbB").json()["today"]["reviews"] == 0
            rep_b = c.get("/api/report?wordbook_id=wbB").json()
            assert rep_b["diagnosis"]["total_reviews"] == 0
            m_b = c.get("/api/mistakes?wordbook_id=wbB").json()
            assert m_b["counts"]["missed_senses"] == 0 and m_b["words"] == []

    def test_elapsed_ms_clamped_and_rejected_negative(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 1, "wb")
            wid = c.get("/api/words?wordbook_id=wb").json()["items"][0]["id"]
            assert _answer(c, wid, "spell", "x", wb="wb", elapsed_ms=-1000).status_code == 422
            r = _answer(c, wid, "spell", "x", wb="wb", elapsed_ms=10_000_000)
            assert r.status_code == 422
            s = c.get("/api/stats?wordbook_id=wb").json()
            assert s["overview"]["today"]["minutes"] >= 0

    def test_weekly_report_weighted_accuracy_and_empty(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 3, "wb")
            rep = c.get("/api/report?wordbook_id=wb").json()
            assert "暂无作答" in rep["markdown"]
            assert rep["diagnosis"]["avg_accuracy"] is None
            # 一天 1 次全对 + 一天 10 次 5 错 → 加权正确率 6/11=54.5，不是简单平均 75
            from app.core import db as dbmod
            wid = c.get("/api/words?wordbook_id=wb").json()["items"][0]["id"]
            with dbmod.get_db() as conn:
                conn.execute(
                    "INSERT INTO cards(wordbook_id, word_id, state, due, created_at) VALUES ('wb', ?, 1, ?, ?)",
                    (wid, dbmod.utcnow(), dbmod.utcnow()),
                )
                cid = conn.execute("SELECT id FROM cards WHERE wordbook_id='wb'").fetchone()["id"]
                from datetime import datetime, timedelta, timezone
                d1 = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
                d2 = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
                conn.execute(
                    "INSERT INTO reviews(card_id, rating, mode, correct, elapsed_ms, reviewed_at) VALUES (?,3,'spell',1,1000,?)",
                    (cid, d1),
                )
                for i in range(10):
                    conn.execute(
                        "INSERT INTO reviews(card_id, rating, mode, correct, elapsed_ms, reviewed_at) VALUES (?,?,'spell',?,1000,?)",
                        (cid, 1 if i < 5 else 3, 0 if i < 5 else 1, d2),
                    )
            diag = c.get("/api/stats?wordbook_id=wb").json()["diagnosis"]
            assert diag["avg_accuracy"] == 54.5


class TestPlanStateMachine:
    def test_reject_applied_conflict_and_rollback_guard(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 5)
            c.put("/api/plan/settings", json={
                "new_per_day": 40, "review_per_day": 100, "daily_minutes": 60,
                "focus": "mixed", "pause_new": False,
            })
            adj = c.post("/api/plan/feedback", json={
                "content": "今天只有二十分钟", "available_minutes": 20, "use_ai": False,
            }).json()
            assert c.post(f"/api/plan/adjustments/{adj['id']}/confirm").status_code == 200
            # 已生效不能再拒绝
            assert c.post(f"/api/plan/adjustments/{adj['id']}/reject").status_code == 409
            # 后续手动修改覆盖后，旧调整不能回滚
            c.put("/api/plan/settings", json={
                "new_per_day": 7, "review_per_day": 40, "daily_minutes": 35,
                "focus": "dictation", "pause_new": False,
            })
            assert c.post(f"/api/plan/adjustments/{adj['id']}/rollback").status_code == 409
            s = c.get("/api/settings").json()
            assert s["new_per_day"] == "7" and s["plan_focus"] == "dictation"

    def test_plan_today_invalidates_on_settings_and_wordbook_change(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 20, "wbA")
            _seed(c, 5, "wbB")
            c.post("/api/settings", json={"values": {"active_wordbook": "wbA"}})
            p1 = c.get("/api/plan/today").json()
            assert p1["wordbook_id"] == "wbA"
            c.post("/api/settings", json={"values": {"active_wordbook": "wbB", "new_per_day": "3"}})
            p2 = c.get("/api/plan/today").json()
            assert p2["wordbook_id"] == "wbB" and p2["new_per_day"] == 3
            assert c.delete("/api/wordbooks/wbB").status_code == 200
            p3 = c.get("/api/plan/today").json()
            assert p3["wordbook_id"] == "wbA"

    def test_adjustment_records_feedback_id(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 3)
            adj = c.post("/api/plan/feedback", json={"content": "累", "mood": 1, "use_ai": False}).json()
            items = c.get("/api/plan/adjustments").json()["items"]
            assert items[0]["feedback_id"] == adj["feedback_id"]

    def test_rule_suggestions_never_raise_paused_new(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 3)
            c.put("/api/plan/settings", json={
                "new_per_day": 0, "review_per_day": 50, "daily_minutes": 60,
                "focus": "mixed", "pause_new": True,
            })
            for tag in ("hard", "hard"):
                c.post("/api/plan/feedback", json={
                    "content": "太难", "tags": [tag], "source": "card", "use_ai": False,
                })
            items = c.get("/api/plan/adjustments").json()["items"]
            assert all(i["after"]["new_per_day"] == 0 for i in items)


class TestWordbookLifecycle:
    def test_reload_replaces_members(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/wordbooks", json={
                "id": "reload", "name": "重载",
                "entries": [{"headword": "oldword", "trans": ["n. 旧"]},
                            {"headword": "keep", "trans": ["n. 保留"]}],
            })
            c.post("/api/wordbooks", json={
                "id": "reload", "name": "重载",
                "entries": [{"headword": "keep", "trans": ["n. 新"]},
                            {"headword": "newword", "trans": ["n. 新词"]}],
            })
            r = c.get("/api/words?wordbook_id=reload").json()
            names = {w["headword"] for w in r["items"]}
            assert names == {"keep", "newword"}
            assert r["total"] == 2

    def test_same_word_isolated_between_wordbooks(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/wordbooks", json={
                "id": "custom", "name": "我的",
                "entries": [{"headword": "abandon", "trans": ["我的记忆法"]}],
            })
            c.post("/api/wordbooks", json={
                "id": "other", "name": "别的",
                "entries": [{"headword": "abandon", "trans": ["v. 放弃"]}],
            })
            a = c.get("/api/words?wordbook_id=custom").json()["items"][0]
            b = c.get("/api/words?wordbook_id=other").json()["items"][0]
            assert a["trans"] == ["我的记忆法"]
            assert b["trans"] == ["v. 放弃"]
            q = c.get("/api/queue?wordbook_id=custom&mode=mixed").json()
            assert q["items"][0]["trans"] == ["我的记忆法"]

    def test_delete_then_reimport_keeps_stats_bounded(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/wordbooks", json={
                "id": "wbTmp", "name": "临时",
                "entries": [{"headword": "cat", "trans": ["n. 猫"]},
                            {"headword": "dog", "trans": ["n. 狗"]}],
            })
            words = c.get("/api/words?wordbook_id=wbTmp").json()["items"]
            for w in words:
                c.post("/api/answer", json={
                    "wordbook_id": "wbTmp", "word_id": w["id"], "mode": "spell",
                    "answer": w["headword"], "elapsed_ms": 500,
                })
            assert c.delete("/api/wordbooks/wbTmp").status_code == 200
            c.post("/api/wordbooks", json={
                "id": "wbTmp", "name": "临时",
                "entries": [{"headword": "bird", "trans": ["n. 鸟"]}],
            })
            today = c.get("/api/today?wordbook_id=wbTmp").json()
            assert today["learned"] == 0 and today["unseen"] == 1
            assert today["progress"] == 0
            assert sum(b["count"] for b in today["bands"]) == today["total"]

    def test_trans_string_normalized_and_cjk_headwords_skipped(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/wordbooks", json={
                "id": "strtrans", "name": "x",
                "entries": [
                    {"headword": "apple", "trans": "n. 苹果"},
                    {"headword": "苹果", "trans": ["n. 苹果"]},
                ],
            })
            assert r.status_code == 200
            q = c.get("/api/queue?wordbook_id=strtrans&mode=mixed").json()
            assert q["count"] == 3
            assert all(isinstance(i["trans"], list) for i in q["items"])
            assert c.get("/api/words?wordbook_id=strtrans").json()["total"] == 1

    def test_upload_default_ids_do_not_collide(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            ids = []
            for name in ("a.csv", "b.csv"):
                r = c.post("/api/wordbooks/upload?name=x", files={
                    "file": (name, b"apple,n. apple\nbanana,n. banana\n", "text/csv"),
                })
                assert r.status_code == 200, r.text
                ids.append(r.json()["id"])
            assert ids[0] != ids[1]

    def test_upload_rejects_invalid_json_entries(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/wordbooks/upload", files={
                "file": ("bad.json", b'{"entries":[{"headword":123}]}', "application/json"),
            })
            assert r.status_code == 400


class TestAnswerIntegrity:
    def test_answer_rejects_ghost_wordbook_and_foreign_word(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 2, "wb1")
            c.post("/api/wordbooks", json={
                "id": "wb2", "name": "另一个",
                "entries": [{"headword": "zebra", "trans": ["n. 斑马"], "freq_rank": 3000}],
            })
            wid = c.get("/api/words?wordbook_id=wb1").json()["items"][0]["id"]
            r = c.post("/api/answer", json={
                "wordbook_id": "ghost", "word_id": wid, "mode": "spell",
                "answer": "x", "elapsed_ms": 100,
            })
            assert r.status_code == 404
            w2 = c.get("/api/words?wordbook_id=wb2").json()["items"][0]["id"]
            assert w2 not in {w["id"] for w in c.get("/api/words?wordbook_id=wb1").json()["items"]}
            r = c.post("/api/answer", json={
                "wordbook_id": "wb1", "word_id": w2, "mode": "spell",
                "answer": "x", "elapsed_ms": 100,
            })
            assert r.status_code == 404

    def test_answer_idempotent_with_client_token(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 1, "wb")
            wid = c.get("/api/words?wordbook_id=wb").json()["items"][0]["id"]
            body = {
                "wordbook_id": "wb", "word_id": wid, "mode": "spell",
                "answer": "word000", "elapsed_ms": 500, "client_token": "tok-1",
            }
            r1 = c.post("/api/answer", json=body).json()
            r2 = c.post("/api/answer", json=body).json()
            assert r1["review_id"] == r2["review_id"]
            assert r2.get("idempotent") is True
            from app.core import db as dbmod
            with dbmod.get_db() as conn:
                assert conn.execute("SELECT COUNT(*) AS n FROM reviews").fetchone()["n"] == 1
                assert conn.execute("SELECT COUNT(*) AS n FROM attempts").fetchone()["n"] == 1


class TestSecurityBoundaries:
    def test_provider_base_change_clears_key(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            base = {
                "name": "cloud-a", "label": "A", "kind": "cloud",
                "base_url": "https://good.example.com/v1", "api_key": "sk-test-value",
                "model": "m", "timeout": 60, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 5, "read_timeout": 60, "price_json": "{}",
            }
            assert c.post("/api/providers", json=base).status_code == 200
            # 只改 label/model：Key 保留
            edit = {k: v for k, v in base.items() if k != "api_key"}
            edit["label"] = "改名"
            assert c.post("/api/providers", json=edit).json().get("key_cleared") is False
            p = next(x for x in c.get("/api/providers").json()["items"] if x["name"] == "cloud-a")
            assert p["has_key"] is True
            # 改 base_url 不传 Key：Key 清空
            edit2 = dict(edit, base_url="https://attacker.example.com/v1")
            r = c.post("/api/providers", json=edit2)
            assert r.status_code == 200 and r.json().get("key_cleared") is True
            p = next(x for x in c.get("/api/providers").json()["items"] if x["name"] == "cloud-a")
            assert p["has_key"] is False

    def test_cloud_chat_requires_server_consent_challenge(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import db as dbmod
            from app.core.ai import client as ai_client
            c.post("/api/providers", json={
                "name": "cloud-b", "label": "B", "kind": "cloud",
                "base_url": "https://api.example.com/v1", "api_key": "test-key",
                "model": "m", "timeout": 60, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 5, "read_timeout": 60, "price_json": "{}",
            })
            c.post("/api/providers/role", json={"role": "chat", "provider": "cloud-b"})
            with dbmod.get_db() as conn:
                conn.execute("UPDATE settings SET value='0' WHERE key='cloud_share_consent'")
                conn.execute("UPDATE providers SET enabled=0 WHERE kind='local'")
            called = {"n": 0}
            def fake_chat(*a, **k):
                called["n"] += 1
                raise ai_client.AIUnavailable("mock")
            monkeypatch.setattr(ai_client, "chat", fake_chat)
            # 仅传 allow_cloud=true 不能绕过
            r = c.post("/api/ai/chat", json={"question": "hi", "context": {"page": "study"}, "allow_cloud": True})
            body = r.json()
            assert body["needs_consent"] is True and body["consent_token"]
            assert called["n"] == 0
            # 用服务器签发的一次性码确认后放行一次
            token = body["consent_token"]
            r2 = c.post("/api/ai/chat", json={"question": "hi", "context": {"page": "study"}, "consent_token": token})
            assert r2.json().get("needs_consent") is not True
            assert called["n"] == 1
            # 同一码重放被拒绝
            r3 = c.post("/api/ai/chat", json={"question": "hi", "context": {"page": "study"}, "consent_token": token})
            assert r3.json()["needs_consent"] is True

    def test_custom_ca_rejects_unc_and_missing(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            for bad in ("\\\\host\\share\\ca.pem", "//host/share/ca.pem", "C:\\no\\such\\ca.pem", ""):
                r = c.post("/api/settings", json={"values": {"custom_ca_file": bad}})
                if bad:
                    assert r.status_code == 400, bad
                else:
                    assert r.status_code == 200
            # 扩展名不符
            txt = tmp_path / "x.txt"
            txt.write_text("x", encoding="utf-8")
            assert c.post("/api/settings", json={"values": {"custom_ca_file": str(txt)}}).status_code == 400

    def test_settings_values_validated(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            assert c.post("/api/settings", json={"values": {"new_per_day": "-10"}}).status_code == 400
            assert c.post("/api/settings", json={"values": {"daily_minutes": "999999"}}).status_code == 400
            assert c.post("/api/settings", json={"values": {"tts_engine": "evil"}}).status_code == 400
            assert c.get("/api/settings").json()["new_per_day"] == "45"

    def test_host_and_origin_guards(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            assert c.get("/api/settings", headers={"host": "attacker.example"}).status_code == 400
            r = c.post("/api/settings", json={"values": {"new_per_day": "10"}},
                       headers={"origin": "https://evil.example"})
            assert r.status_code == 403

    def test_login_code_single_use_and_ttl(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch, desktop=True, token="sess-token")
        with c:
            from app.core import security
            code = security.issue_login_code()
            r = c.get(f"/auth/session?code={code}", follow_redirects=False)
            assert r.status_code == 302 and "et_session" in (r.headers.get("set-cookie") or "")
            # 同一码第二次失效（未持 cookie 的新客户端必须 401）
            c.cookies.clear()
            assert c.get(f"/auth/session?code={code}", follow_redirects=False).status_code == 401
            assert c.get("/auth/session?code=bad", follow_redirects=False).status_code == 401
            assert c.get("/auth/session?token=sess-token", follow_redirects=False).status_code == 302

    def test_ai_payload_limits_and_tts_voice_validation(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            assert c.post("/api/ai/chat", json={"question": "x" * 5000}).status_code == 422
            assert c.get("/api/tts", params={"text": "hi", "voice": "evil|voice"}).status_code == 400
            assert c.get("/api/tts", params={"text": "hi", "engine": "evil"}).status_code == 400


class TestGradingBoundaries:
    def test_short_word_transposition_and_other_word(self):
        from app.core.grading import grade_spell, grade_recall, sense_keywords
        assert grade_spell("their", "thier").verdict == "near"
        assert grade_spell("form", "from").verdict == "near"
        assert grade_spell("though", "thought").verdict == "wrong"
        assert grade_spell("", "").verdict == "wrong"

    def test_recall_negation_and_parentheses(self):
        from app.core.grading import grade_recall
        assert grade_recall(["adj. 重要的，重大的"], "不重要").verdict == "wrong"
        assert grade_recall(["n. 图书馆"], "图书").verdict == "wrong"
        r = grade_recall(["n. 银行（河岸）"], "河岸")
        assert r.verdict == "partial" and "河岸" in r.hit


class TestRuntimeFixes:
    def test_tts_cache_key_no_collision(self):
        from app.core.speech import tts
        assert tts._key("hello|foo", "bar", 0) != tts._key("hello", "foo|bar", 0)

    def test_tts_failed_sapi_leaves_no_half_file(self, tmp_path, monkeypatch):
        from app.core.speech import tts
        monkeypatch.setattr(tts, "_is_windows", lambda: True)
        monkeypatch.setattr(tts, "_resolve_sapi_voice", lambda v="": "Zira")
        def fake_run(script, timeout, extra_env=None):
            # 模拟写到一半失败：留下部分文件
            Path(extra_env["TIDELEX_TTS_OUT"]).write_bytes(b"x" * 1000)
            class P:
                returncode = 1
                stdout = b"ERR: fail"
                stderr = b""
            return P()
        monkeypatch.setattr(tts, "_run_ps_binary", fake_run)
        out = tmp_path / "abc.mp3"
        with pytest.raises(tts.TTSError):
            tts._sapi_synthesize("hello", out, "v", 0)
        assert not out.with_suffix(".wav").exists()
        assert not list(tmp_path.glob("*.part"))

    def test_builder_corrupt_db_detection_and_cancel(self, tmp_path, monkeypatch):
        from app.core import wordbook_builder as wb
        bad = tmp_path / "stardict.db"
        bad.write_bytes(b"not a sqlite db" * 20)
        assert wb._sqlite_usable(bad) is False
        # 解压阶段响应取消
        import threading, zipfile
        zip_path = tmp_path / "x.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("stardict.db", b"x" * (2 * 1024 * 1024))
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(wb.JobCancelled):
            wb.extract_ecdict(zip_path, tmp_path / "out", lambda *a: None, cancel)

    def test_sentence_practice_count_not_capped(self, tmp_path, monkeypatch):
        from tests.test_features import _client
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/sentences/import", json={"text": "This is a fairly long English sentence for practice."})
            sid = c.get("/api/sentences").json()["items"][0]["id"]
            from app.core import sentences as s_mod
            last = None
            for _ in range(12):
                last = s_mod.record_practice(sid, "en2zh", "x", 60.0, "rule", {})
            assert last["practice_count"] == 12 and len(last["history"]) == 10

    def test_sentence_avg_best_zero_not_none(self, tmp_path, monkeypatch):
        from tests.test_features import _client
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/sentences/import", json={"text": "This is a fairly long English sentence for practice."})
            sid = c.get("/api/sentences").json()["items"][0]["id"]
            from app.core import sentences as s_mod
            s_mod.record_practice(sid, "en2zh", "x", 0.0, "rule", {})
            assert c.get("/api/sentences/stats").json()["avg_best"] == 0.0

    def test_translation_cache_ttl_and_stats_split(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import db as dbmod
            from datetime import datetime, timedelta, timezone
            with dbmod.get_db() as conn:
                conn.execute("UPDATE providers SET enabled=0")
            r1 = c.post("/api/translate/grade", json={
                "source": "Hello world.", "answer": "你好世界。", "direction": "en2zh",
            }).json()
            assert r1["engine"] == "rule"
            # 写入 40 分钟前的 AI 缓存：不应命中
            old = (datetime.now(timezone.utc) - timedelta(minutes=40)).isoformat(timespec="seconds")
            with dbmod.get_db() as conn:
                conn.execute(
                    "INSERT INTO attempts(kind, prompt, expected, answer, verdict, score, feedback_json, created_at) "
                    "VALUES ('translate-cache', 'k-old', '', '', 'ai', 99, ?, ?)",
                    (json.dumps({"score": 99, "engine": "ai", "errors": []}), old),
                )
            from app.api import routes as routes_mod
            assert routes_mod._read_translation_cache("k-old") is None
            # 翻译统计：AI 与规则分别均分
            with dbmod.get_db() as conn:
                conn.execute(
                    "INSERT INTO attempts(kind, prompt, expected, answer, verdict, score, feedback_json, created_at) "
                    "VALUES ('translate', 's', '', 'a', 'ai', 95, '{}', ?)",
                    (dbmod.utcnow(),),
                )
            tr = c.get("/api/stats").json()["translation"]
            assert tr["avg_score_ai"] == 95.0 and tr["avg_score_rule"] is not None
