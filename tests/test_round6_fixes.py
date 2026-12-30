"""第六轮验收遗留修复的回归测试。

覆盖：错题队列与计划预算同源、当日去重、无错题回退、focus 显式覆盖、
今日新建错题计入配额、mode=review 时长压缩、PUT /plan/settings 词本隔离、
规则建议 reason 与实际变化一致。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_acceptance_fixes import _answer, _client, _seed


def _plan_settings(c, **kw):
    body = {
        "new_per_day": 5, "review_per_day": 50, "daily_minutes": 60,
        "focus": "mixed", "pause_new": False,
    }
    body.update(kw)
    r = c.put("/api/plan/settings", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _setup_mistakes(c, n=5, wb="wb", backdate=True):
    entries = [
        {"headword": f"word{i:03d}", "trans": [f"v. 释义{i}"], "freq_rank": 3000}
        for i in range(n)
    ]
    assert c.post("/api/wordbooks", json={"id": wb, "name": "x", "entries": entries}).status_code == 200
    ids = [w["id"] for w in c.get(f"/api/words?wordbook_id={wb}&limit=500").json()["items"]]
    for wid in ids:
        assert _answer(c, wid, "spell", "wrong", wb=wb).status_code == 200
    if backdate:
        from app.core import db as dbmod
        with dbmod.get_db() as conn:
            conn.execute("UPDATE cards SET created_at = '2026-01-01T00:00:00+00:00' WHERE wordbook_id = ?", (wb,))
            conn.execute(
                "UPDATE reviews SET reviewed_at = '2026-01-01T00:00:00+00:00' "
                "WHERE card_id IN (SELECT id FROM cards WHERE wordbook_id = ?)", (wb,),
            )
    return ids


def _counts(c, wb):
    p = c.get(f"/api/plan/today?wordbook_id={wb}").json()
    t = c.get(f"/api/today?wordbook_id={wb}").json()
    return {
        "plan": p["plan_review"], "today": t["today_review"],
        "mixed": c.get(f"/api/queue?wordbook_id={wb}&mode=mixed").json()["count"],
        "mistakes": c.get(f"/api/queue?wordbook_id={wb}&mode=mistakes").json()["count"],
        "review": c.get(f"/api/queue?wordbook_id={wb}&mode=review").json()["count"],
        "mq": c.get(f"/api/mistakes/queue?wordbook_id={wb}").json()["count"],
    }


class TestMistakeQueueConsistency:
    def test_focus_mistakes_budgets_agree_across_entries(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _setup_mistakes(c, 25)
            _plan_settings(c, focus="mistakes", review_per_day=150, daily_minutes=5)
            cnt = _counts(c, "wb")
            assert cnt["plan"] == cnt["today"] == cnt["mixed"] == cnt["mistakes"] == cnt["mq"] == 13
            q = c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()
            first = q["items"][0]
            assert _answer(c, first["word_id"], "spell", "wrong", wb="wb").status_code == 200
            # 5 分钟预算仍钳制在 13；已答卡从当日队列移除，队列换到下一张
            cnt2 = _counts(c, "wb")
            assert cnt2["plan"] == cnt2["today"] == cnt2["mixed"] == cnt2["mistakes"] == cnt2["mq"] == 13
            qm_ids = [i["card_id"] for i in c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()["items"]]
            mq_ids = [i["card_id"] for i in c.get("/api/mistakes/queue?wordbook_id=wb").json()["items"]]
            assert first["card_id"] not in qm_ids and first["card_id"] not in mq_ids
            # 非时长钳制场景（review_per_day=3）：此前已答 1 张，预算从 3-1=2 递减到 1
            _plan_settings(c, focus="mistakes", review_per_day=3, daily_minutes=60)
            before3 = _counts(c, "wb")
            assert before3["plan"] == before3["today"] == before3["mixed"] == before3["mistakes"] == before3["mq"] == 2
            q3 = c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()
            second = q3["items"][0]
            assert _answer(c, second["word_id"], "spell", "wrong", wb="wb").status_code == 200
            after3 = _counts(c, "wb")
            assert after3["plan"] == after3["today"] == after3["mixed"] == after3["mistakes"] == after3["mq"] == 1

    def test_focus_mistakes_without_mistakes_falls_back_to_due_review(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _setup_mistakes(c, 10, backdate=False)
            from app.core import db as dbmod
            with dbmod.get_db() as conn:
                conn.execute(
                    "UPDATE reviews SET correct = 1, rating = 3 "
                    "WHERE card_id IN (SELECT id FROM cards WHERE wordbook_id = 'wb')"
                )
                conn.execute(
                    "UPDATE cards SET created_at = '2026-01-01T00:00:00+00:00', "
                    "due = '2026-01-01T00:00:00+00:00' WHERE wordbook_id = 'wb'"
                )
                conn.execute(
                    "UPDATE reviews SET reviewed_at = '2026-01-01T00:00:00+00:00' "
                    "WHERE card_id IN (SELECT id FROM cards WHERE wordbook_id = 'wb')"
                )
            _plan_settings(c, focus="mistakes")
            p = c.get("/api/plan/today?wordbook_id=wb").json()
            assert p["plan_review"] == 10
            assert p["tasks"][0]["label"] == "复习到期词"
            q = c.get("/api/queue?wordbook_id=wb&mode=mixed").json()
            assert q["count"] == 10
            assert q["items"][0]["is_new"] is False

    def test_today_created_mistakes_count_toward_quota(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _setup_mistakes(c, 8, backdate=False)
            _plan_settings(c, focus="mistakes", review_per_day=10, new_per_day=0)
            base = _counts(c, "wb")
            assert base["plan"] == base["today"] == base["mixed"] == base["mistakes"] == base["mq"] == 8
            q = c.get("/api/queue?wordbook_id=wb&mode=mixed").json()
            first = q["items"][0]
            assert _answer(c, first["word_id"], "spell", "wrong", wb="wb").status_code == 200
            after = _counts(c, "wb")
            assert after["plan"] == after["today"] == after["mixed"] == after["mistakes"] == after["mq"] == 7
            assert c.get("/api/today?wordbook_id=wb").json()["review_used"] == 1
            qm_ids = [i["card_id"] for i in c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()["items"]]
            assert first["card_id"] not in qm_ids

    def test_mode_review_respects_time_compression(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _setup_mistakes(c, 25, backdate=False)
            from app.core import db as dbmod
            with dbmod.get_db() as conn:
                conn.execute(
                    "UPDATE cards SET created_at = '2026-01-01T00:00:00+00:00', "
                    "due = '2026-01-01T00:00:00+00:00' WHERE wordbook_id = 'wb'"
                )
                conn.execute(
                    "UPDATE reviews SET correct = 1, rating = 3, "
                    "reviewed_at = '2026-01-01T00:00:00+00:00' "
                    "WHERE card_id IN (SELECT id FROM cards WHERE wordbook_id = 'wb')"
                )
            _plan_settings(c, focus="mixed", review_per_day=150, daily_minutes=5)
            cnt = _counts(c, "wb")
            assert cnt["plan"] == cnt["today"] == cnt["mixed"] == cnt["review"] == 13

    def test_explicit_focus_overrides_global_setting(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _setup_mistakes(c, 25)
            _plan_settings(c, focus="mixed", review_per_day=150, daily_minutes=5)
            q = c.get("/api/queue?wordbook_id=wb&mode=mistakes&focus=mistakes").json()
            assert q["focus"] == "mistakes" and q["count"] == 13
            _plan_settings(c, focus="mistakes", review_per_day=150, daily_minutes=5)
            # 全局 focus=mistakes 时显式 focus=mixed：按混合预算（无新词可学、无到期卡）下发 0
            q2 = c.get("/api/queue?wordbook_id=wb&mode=mixed&focus=mixed").json()
            assert q2["focus"] == "mixed" and q2["count"] == 0
            # 不带 focus 时仍按全局设置走错题队列
            assert c.get("/api/queue?wordbook_id=wb&mode=mixed").json()["count"] == 13
            assert c.get("/api/settings").json()["plan_focus"] == "mistakes"

    def test_put_plan_settings_returns_active_wordbook_mistakes(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _setup_mistakes(c, 3, wb="wbA")
            assert c.post("/api/wordbooks", json={
                "id": "wbB", "name": "b",
                "entries": [{"headword": "zeta", "trans": ["n. z"], "freq_rank": 3000}],
            }).status_code == 200
            c.post("/api/settings", json={"values": {"active_wordbook": "wbA"}})
            r = _plan_settings(c)
            assert r["wordbook_id"] == "wbA" and r["mistakes"]["wrong_words"] == 3


class TestRuleReasonConsistency:
    def test_low_mood_floor_has_no_adjust_claim(self, tmp_path, monkeypatch):
        from app.core import plan_adjust
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 3)
            _plan_settings(c, new_per_day=1, review_per_day=10, focus="review", pause_new=True)
            plan_adjust.add_feedback("checkin", "", mood=2)
            plan_adjust.add_feedback("checkin", "", mood=2)
            res = plan_adjust._suggest_rule("", 2, None)
            assert res["need_adjust"] is False
            assert "暂停新词" not in res["reason"]

    def test_hard_focus_only_change_does_not_claim_new_cut(self, tmp_path, monkeypatch):
        from app.core import plan_adjust
        from app.core import db as dbmod
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 3)
            _plan_settings(c, new_per_day=1, review_per_day=10, focus="mixed")
            plan_adjust.add_feedback("card", "太难", tags=["hard"])
            plan_adjust.add_feedback("card", "太难", tags=["hard"])
            res = plan_adjust._suggest_rule("太难", None, None)
            assert res["changes"]["focus"] == "mistakes"
            assert res["changes"]["new_per_day"] == 1
            assert "降低新词量" not in res["reason"]
            assert "错题" in res["reason"]
            with dbmod.get_db() as conn:
                conn.execute("DELETE FROM feedback")


class TestBuilderJobGuard:
    def test_old_worker_does_not_touch_new_task_state(self, tmp_path, monkeypatch):
        import app.core.wordbook_builder as wb
        from app.core import config, db as dbmod
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        monkeypatch.setattr(config, "WORDBOOK_DIR", tmp_path / "wordbooks")
        monkeypatch.setattr(config, "ECDICT_DIR", tmp_path / "ecdict")
        monkeypatch.setattr(config, "TTS_DIR", tmp_path / "tts")
        monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
        monkeypatch.setattr(config, "WEBVIEW_DIR", tmp_path / "webview")
        monkeypatch.setattr(dbmod.config, "DB_PATH", tmp_path / "test.db")
        dbmod.init_db()
        monkeypatch.setattr(wb, "ecdict_ready", lambda: True)
        def boom(*a, **k):
            raise wb.JobFailed("old job failed")
        monkeypatch.setattr(wb, "build_books_from_ecdict", boom)
        with wb._state.lock:
            wb._state.job_id = 7
            wb._state.running = True
            wb._state.stopping = False
            wb._state.status = "running"
            wb._state.cancel.clear()
        wb._worker(6)
        with wb._state.lock:
            assert wb._state.job_id == 7
            assert wb._state.running is True
            assert wb._state.status == "running"
            wb._state.running = False
            wb._state.job_id = 0
            wb._state.cancel.clear()
            wb._state.stopping = False


class TestMistakesQueueDefaultLimit:
    def test_default_returns_full_budget_over_20(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _setup_mistakes(c, 25)
            _plan_settings(c, focus="mistakes", review_per_day=150, daily_minutes=60)
            plan = c.get("/api/plan/today?wordbook_id=wb").json()
            mq = c.get("/api/mistakes/queue?wordbook_id=wb").json()
            assert plan["plan_review"] == 25
            assert mq["count"] == 25
            # 显式 limit 仍可截断
            assert c.get("/api/mistakes/queue?wordbook_id=wb&limit=10").json()["count"] == 10


class TestReviewQuotaWithNewWordTriple:
    def test_new_word_triple_does_not_consume_review_quota(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 5, "wb")
            _plan_settings(c, new_per_day=5, review_per_day=10, focus="mixed", daily_minutes=60)
            # 走完一个新词三连（认词→拼写→回忆），用同一 word_id
            q = c.get("/api/queue?wordbook_id=wb&mode=mixed").json()
            new_word = next(i for i in q["items"] if i["is_new"] and i["mode"] == "recognize")
            wid = new_word["word_id"]
            assert _answer(c, wid, "recognize", "", wb="wb", self_rating=3).status_code == 200
            assert _answer(c, wid, "spell", new_word["headword"], wb="wb").status_code == 200
            assert _answer(c, wid, "recall", new_word["trans"][0], wb="wb").status_code == 200
            t = c.get("/api/today?wordbook_id=wb").json()
            assert t["new_used"] == 1
            assert t["review_used"] == 0
            # 第 4 次作答才计入复习配额
            assert _answer(c, wid, "spell", new_word["headword"], wb="wb").status_code == 200
            assert c.get("/api/today?wordbook_id=wb").json()["review_used"] == 1

    def test_retry_inside_triple_does_not_consume_review_quota(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 5, "wb")
            _plan_settings(c, new_per_day=5, review_per_day=10, focus="mixed", daily_minutes=60)
            q = c.get("/api/queue?wordbook_id=wb&mode=mixed").json()
            new_word = next(i for i in q["items"] if i["is_new"] and i["mode"] == "recognize")
            wid = new_word["word_id"]
            assert _answer(c, wid, "recognize", "", wb="wb", self_rating=3).status_code == 200
            # 三连内拼写先错后对，再完成回忆：仍不占复习配额
            assert _answer(c, wid, "spell", "zzzz", wb="wb").status_code == 200
            assert _answer(c, wid, "spell", new_word["headword"], wb="wb").status_code == 200
            assert _answer(c, wid, "recall", new_word["trans"][0], wb="wb").status_code == 200
            t = c.get("/api/today?wordbook_id=wb").json()
            assert t["new_used"] == 1 and t["review_used"] == 0
            # 三连完成后的再次作答才计入
            assert _answer(c, wid, "spell", new_word["headword"], wb="wb").status_code == 200
            assert c.get("/api/today?wordbook_id=wb").json()["review_used"] == 1

    def test_triple_answers_capped_to_prevent_unlimited_retry(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 5, "wb")
            _plan_settings(c, new_per_day=5, review_per_day=10, focus="mixed", daily_minutes=60)
            q = c.get("/api/queue?wordbook_id=wb&mode=mixed").json()
            new_word = next(i for i in q["items"] if i["is_new"] and i["mode"] == "recognize")
            wid = new_word["word_id"]
            # 首答 recognize 后一直不做 recall/dictation 收尾，重复拼写 8 次（共 9 次）
            assert _answer(c, wid, "recognize", "", wb="wb", self_rating=3).status_code == 200
            for _ in range(8):
                assert _answer(c, wid, "spell", "zzzz", wb="wb").status_code == 200
            # 超过 MAX_TRIPLE_ANSWERS=6 的部分计入复习配额：9 - 6 = 3
            assert c.get("/api/today?wordbook_id=wb").json()["review_used"] == 3


class TestVocabBatchAndCancel:
    def test_load_wordbook_cancel_rolls_back(self, tmp_path, monkeypatch):
        from app.core import config, db as dbmod, vocab
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        monkeypatch.setattr(dbmod.config, "DB_PATH", tmp_path / "test.db")
        dbmod.init_db()
        import threading
        cancel = threading.Event()
        cancel.set()
        payload = {
            "id": "wbcancel", "name": "c",
            "entries": [{"headword": f"w{i}", "trans": ["n. x"]} for i in range(600)],
        }
        with pytest.raises(vocab.LoadCancelled):
            vocab.load_wordbook(payload, cancel=cancel)
        assert vocab.get_wordbook("wbcancel") is None
        with dbmod.get_db() as conn:
            assert conn.execute("SELECT COUNT(*) AS n FROM words").fetchone()["n"] == 0

    def test_load_wordbook_batches_and_preserves_sense_rank(self, tmp_path, monkeypatch):
        from app.core import config, db as dbmod, vocab
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        monkeypatch.setattr(dbmod.config, "DB_PATH", tmp_path / "test.db")
        dbmod.init_db()
        payload = {
            "id": "wbbatch", "name": "b",
            "entries": [{"headword": f"w{i:04d}", "trans": [f"n. 义{i}"]} for i in range(1200)],
        }
        res = vocab.load_wordbook(payload)
        assert res["inserted"] == 1200 and res["total"] == 1200
        with dbmod.get_db() as conn:
            conn.execute(
                "UPDATE wordbook_entries SET sense_rank = 2 WHERE wordbook_id = 'wbbatch' "
                "AND word_id = (SELECT id FROM words WHERE headword = 'w0001')"
            )
        # 重新导入同一词本：sense_rank 保留，成员不重复
        res2 = vocab.load_wordbook(payload)
        assert res2["total"] == 1200
        with dbmod.get_db() as conn:
            row = conn.execute(
                "SELECT e.sense_rank FROM wordbook_entries e JOIN words w ON w.id = e.word_id "
                "WHERE e.wordbook_id = 'wbbatch' AND w.headword = 'w0001'"
            ).fetchone()
            assert row["sense_rank"] == 2
            assert conn.execute("SELECT COUNT(*) AS n FROM words").fetchone()["n"] == 1200


class TestBuilderProgressGuard:
    def test_set_with_stale_job_id_is_ignored(self):
        import app.core.wordbook_builder as wb
        with wb._state.lock:
            wb._state.job_id = 9
            wb._state.progress = 10.0
            wb._state.message = "new"
        wb._set(50.0, "old", job_id=8)
        with wb._state.lock:
            assert wb._state.progress == 10.0 and wb._state.message == "new"
            wb._state.progress = 0.0
            wb._state.message = ""
            wb._state.job_id = 0

    def test_stop_and_join_returns_quickly_without_worker(self):
        import app.core.wordbook_builder as wb
        with wb._state.lock:
            wb._state.running = False
            wb._state.stopping = False
            wb._state.thread = None
            wb._state.cancel.clear()
        assert wb.stop_and_join(timeout=0.2) is True

    def test_stop_and_join_times_out_on_stuck_worker(self):
        import time
        import app.core.wordbook_builder as wb
        release = threading.Event()
        def stuck():
            release.wait(2.0)
        t = threading.Thread(target=stuck, daemon=True)
        with wb._state.lock:
            wb._state.running = True
            wb._state.stopping = False
            wb._state.thread = t
            wb._state.cancel.clear()
        t.start()
        try:
            assert wb.stop_and_join(timeout=0.1) is False
            assert wb._state.cancel.is_set() is True
        finally:
            release.set()
            t.join(2.0)
            with wb._state.lock:
                wb._state.running = False
                wb._state.stopping = False
                wb._state.thread = None
                wb._state.cancel.clear()

    def test_read_chunk_checks_cancel_and_sets_short_socket_timeout(self):
        import socket
        import types
        import app.core.wordbook_builder as wb
        class FakeSock:
            def __init__(self):
                self.timeout = None
            def settimeout(self, t):
                self.timeout = t
        class FakeResp:
            def __init__(self, result=None):
                self.fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=FakeSock()))
                self.result = result
                self.calls = 0
            def read1(self, n):
                self.calls += 1
                if isinstance(self.result, Exception):
                    raise self.result
                return self.result if self.result is not None else b"ok"
        resp = FakeResp()
        cancel = threading.Event()
        assert wb._read_chunk(resp, 16, cancel) == b"ok"
        assert resp.fp.raw._sock.timeout == 2.0
        # 已取消：直接抛 JobCancelled
        cancel.set()
        with pytest.raises(wb.JobCancelled):
            wb._read_chunk(resp, 16, cancel)
        # 读取超时且未取消：向上抛出，交给下载重试/续传逻辑
        cancel.clear()
        resp2 = FakeResp(socket.timeout("timed out"))
        with pytest.raises((socket.timeout, TimeoutError)):
            wb._read_chunk(resp2, 16, cancel)

    def test_sha256_and_sqlite_checks_honor_cancel(self, tmp_path):
        import app.core.wordbook_builder as wb
        f = tmp_path / "data.bin"
        f.write_bytes(b"x" * 1024)
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(wb.JobCancelled):
            wb._sha256_file(f, cancel)
        db_path = tmp_path / "stardict.db"
        db_path.write_bytes(b"x" * (100_000_001))
        with pytest.raises(wb.JobCancelled):
            wb._sqlite_usable(db_path, deep=False, cancel=cancel)

    def test_start_build_stopping_timeout_branch(self, monkeypatch):
        import app.core.wordbook_builder as wb
        import time as _time
        with wb._state.lock:
            wb._state.running = False
            wb._state.stopping = True
            wb._state.job_id = 0
            wb._state.thread = None
        real_monotonic = _time.monotonic
        calls = {"n": 0}
        def fast_clock():
            calls["n"] += 1
            return real_monotonic() + (5.0 if calls["n"] > 1 else 0.0)
        monkeypatch.setattr(wb.time, "monotonic", fast_clock)
        try:
            with pytest.raises(wb.BuildConflict):
                wb.start_build(raise_if_running=True)
            st = wb.start_build(raise_if_running=False)
            assert st["running"] is False and st["status"] != "running"
        finally:
            with wb._state.lock:
                wb._state.running = False
                wb._state.stopping = False
                wb._state.cancel.clear()
                wb._state.thread = None


class TestRoleModelOverridePreserved:
    def test_role_switch_and_batch_assign_keep_model_override(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            for name, port in (("p1", 1234), ("p2", 5678)):
                assert c.post("/api/providers", json={
                    "name": name, "label": name, "kind": "local",
                    "base_url": f"http://127.0.0.1:{port}/v1", "model": "m",
                    "timeout": 10, "enabled": 1, "max_tokens": 0,
                    "connect_timeout": 2, "read_timeout": 5, "price_json": "{}",
                }).status_code == 200
            assert c.post("/api/providers/role", json={
                "role": "explain", "provider": "p1", "model": "override-x",
            }).status_code == 200
            # 切换角色端点但不传 model：保留覆盖
            assert c.post("/api/providers/role", json={
                "role": "explain", "provider": "p2",
            }).status_code == 200
            assert c.get("/api/providers").json()["role_models"]["explain"] == "override-x"
            # 一键分配（批量）同样保留覆盖
            assert c.post("/api/providers/roles/batch", json={
                "provider": "p1", "roles": ["explain", "grade"],
            }).status_code == 200
            rm = c.get("/api/providers").json()["role_models"]
            assert rm["explain"] == "override-x"
            # 显式传空串才清空覆盖
            assert c.post("/api/providers/role", json={
                "role": "explain", "provider": "p2", "model": "",
            }).status_code == 200
            assert c.get("/api/providers").json()["role_models"]["explain"] == ""

    def test_batch_assign_unknown_role_has_no_partial_write(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            assert c.post("/api/providers", json={
                "name": "p1", "label": "p1", "kind": "local",
                "base_url": "http://127.0.0.1:1234/v1", "model": "m",
                "timeout": 10, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 2, "read_timeout": 5, "price_json": "{}",
            }).status_code == 200
            before = c.get("/api/providers").json()["roles"]
            r = c.post("/api/providers/roles/batch", json={
                "provider": "p1", "roles": ["explain", "not-a-role"],
            })
            assert r.status_code == 400
            assert c.get("/api/providers").json()["roles"] == before


class TestScriptsCp1252Console:
    """英文版 Windows 控制台（cp1252）下脚本不应因中文日志崩溃。"""

    @pytest.mark.parametrize(
        "script", ["scripts/build_desktop.py", "scripts/fetch_ecdict.py", "scripts/build_wordbooks.py"]
    )
    def test_script_reconfigures_stdout(self, script):
        root = Path(__file__).resolve().parents[1]
        text = (root / script).read_text(encoding="utf-8")
        assert "_ensure_utf8_stdout" in text, script
        assert 'reconfigure(encoding="utf-8"' in text, script

    @pytest.mark.parametrize(
        "script", ["scripts/build_desktop.py", "scripts/fetch_ecdict.py", "scripts/build_wordbooks.py"]
    )
    def test_script_help_survives_cp1252(self, script):
        import os
        import subprocess
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        r = subprocess.run(
            [sys.executable, str(root / script), "--help"],
            cwd=str(root), env=env, capture_output=True, timeout=60,
        )
        assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
