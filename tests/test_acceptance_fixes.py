"""修复验收报告（第二轮）回归测试。

覆盖：ECDICT 构建 worker 成功路径、词本先校验后写盘、覆盖重导孤儿卡、
错题消错与队列一致、登录码 TTL/cookie 回跳、Referer/chunked/Origin 边界、
CA 符号链接与备份校验、qtype 转义、错因加权、today_new 与队列一致、
规则建议边界、构建取消状态、desktop_entry 基础函数。
"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _client(tmp_path, monkeypatch, desktop: bool = False, token: str = ""):
    schema = Path(__file__).resolve().parents[1] / "app" / "core" / "schema.sql"
    from app.core import config, db as dbmod, security

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "WORDBOOK_DIR", tmp_path / "wordbooks")
    monkeypatch.setattr(config, "ECDICT_DIR", tmp_path / "ecdict")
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


def _seed(client, n=10, wb="kaoyan-5500", rank_base=2000):
    entries = [{
        "headword": f"word{i:03d}", "trans": [f"v. 释义{i}"], "pos": ["v"],
        "freq_rank": rank_base + i,
    } for i in range(n)]
    r = client.post("/api/wordbooks", json={"id": wb, "name": "测试", "entries": entries})
    assert r.status_code == 200, r.text


def _answer(client, wid, mode, answer, wb="kaoyan-5500", **extra):
    return client.post("/api/answer", json={
        "wordbook_id": wb, "word_id": wid, "mode": mode,
        "answer": answer, "elapsed_ms": 500, **extra,
    })


class TestBuilderWorker:
    def test_module_imports_db(self):
        from app.core import wordbook_builder as wb
        assert hasattr(wb, "db")

    def test_worker_success_sets_active_and_done(self, tmp_path, monkeypatch):
        from app.core import config, db as dbmod, wordbook_builder as wb
        # 隔离数据目录
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
        monkeypatch.setattr(config, "DATA_DIR", tmp_path)
        monkeypatch.setattr(config, "WORDBOOK_DIR", tmp_path / "wordbooks")
        monkeypatch.setattr(config, "ECDICT_DIR", tmp_path / "ecdict")
        monkeypatch.setattr(config, "TTS_DIR", tmp_path / "tts")
        monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
        monkeypatch.setattr(config, "WEBVIEW_DIR", tmp_path / "webview")
        monkeypatch.setattr(dbmod.config, "DB_PATH", tmp_path / "test.db")
        dbmod.init_db()
        # 模拟已就绪的词典与构建产物，跳过下载/解压
        db_path = tmp_path / "ecdict" / "stardict.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        db_path.write_bytes(b"x" * 1024)
        monkeypatch.setattr(wb, "ecdict_ready", lambda: True)
        fake_book = {
            "id": "kaoyan-5500", "name": "考研", "kind": "builtin",
            "entries": [{"headword": "abandon", "trans": ["v. 放弃"]}],
        }
        monkeypatch.setattr(wb, "build_books_from_ecdict", lambda *a, **k: [fake_book])
        # 重置任务状态
        wb._state.running = True
        wb._state.cancel.clear()
        wb._state.status = "running"
        wb._state.books = []
        wb._worker()
        st = wb.status()
        assert st["status"] == "done", st
        assert st["running"] is False
        assert st["books"][0]["id"] == "kaoyan-5500"
        assert dbmod.get_setting("active_wordbook") == "kaoyan-5500"

    def test_worker_cancel_does_not_overwrite_cancelled(self, tmp_path, monkeypatch):
        from app.core import config, db as dbmod, wordbook_builder as wb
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
        def fake_build(*a, **k):
            raise wb.JobCancelled()
        monkeypatch.setattr(wb, "build_books_from_ecdict", fake_build)
        wb._state.running = True
        wb._state.cancel.clear()
        wb._state.status = "running"
        wb._worker()
        assert wb.status()["status"] == "cancelled"
        assert wb.status()["running"] is False

    def test_cancel_then_restart_build(self, tmp_path, monkeypatch):
        """取消后必须能再次启动构建（P1 回归）。"""
        import time
        from app.core import config, db as dbmod, wordbook_builder as wb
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
        started = {"n": 0}
        def fake_build(*a, **k):
            started["n"] += 1
            if started["n"] == 1:
                # 模拟耗时构建，等待取消
                for _ in range(200):
                    if wb._state.cancel.is_set():
                        raise wb.JobCancelled()
                    time.sleep(0.01)
            return [{"id": "kaoyan-5500", "name": "考研", "kind": "builtin",
                     "entries": [{"headword": "abandon", "trans": ["v. 放弃"]}]}]
        monkeypatch.setattr(wb, "build_books_from_ecdict", fake_build)
        wb._state.running = False
        wb._state.stopping = False
        wb._state.cancel.clear()
        st = wb.start_build(raise_if_running=True)
        assert st["running"] is True
        time.sleep(0.05)
        assert wb.cancel() is True
        # 等待 worker 退出并清位
        for _ in range(100):
            if not wb.status()["running"] and not wb._state.stopping:
                break
            time.sleep(0.02)
        assert wb.status()["status"] == "cancelled"
        # 取消后再次启动必须成功
        st2 = wb.start_build(raise_if_running=True)
        assert st2["running"] is True, st2
        for _ in range(200):
            if wb.status()["status"] == "done":
                break
            time.sleep(0.02)
        assert wb.status()["status"] == "done", wb.status()

    def test_start_build_default_args_while_running_no_deadlock(self, tmp_path, monkeypatch):
        """start_build(默认参数) 在构建运行中调用不得死锁（P2 回归）。"""
        import threading
        import time
        from app.core import wordbook_builder as wb
        # 模拟正在运行的任务
        wb._state.running = True
        wb._state.stopping = False
        result = {}
        def call():
            result["st"] = wb.start_build(raise_if_running=False)
        th = threading.Thread(target=call, daemon=True)
        th.start()
        th.join(2.0)
        assert not th.is_alive(), "start_build 死锁"
        assert result["st"]["running"] is True
        # 清理
        with wb._state.lock:
            wb._state.running = False
            wb._state.stopping = False
            wb._state.cancel.clear()

    def test_ecdict_ready_cached_and_light(self, tmp_path, monkeypatch):
        from app.core import config, wordbook_builder as wb
        monkeypatch.setattr(config, "ECDICT_DIR", tmp_path)
        calls = {"n": 0}
        def fake_usable(path, deep=True):
            calls["n"] += 1
            assert deep is False  # 轮询接口不得做全库 quick_check
            return True
        monkeypatch.setattr(wb, "_sqlite_usable", fake_usable)
        dbp = tmp_path / "stardict.db"
        dbp.write_bytes(b"x" * (100_000_001))
        assert wb.ecdict_ready() is True
        assert wb.ecdict_ready() is True
        assert calls["n"] == 1  # 第二次命中 stat 指纹缓存


class TestWordbookWriteOrder:
    def test_invalid_create_leaves_no_file(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/wordbooks", json={
                "id": "badtrans", "name": "x",
                "entries": [{"headword": "apple", "trans": {"a": 1}}],
            })
            assert r.status_code == 400
            wb_dir = tmp_path / "wordbooks"
            assert not (wb_dir / "badtrans.json").exists()
            # 不应被当成内置模板列出
            items = c.get("/api/wordbooks/builtin").json()["items"]
            assert all(x["id"] != "badtrans" for x in items)

    def test_invalid_upload_leaves_no_file(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/wordbooks/upload", files={
                "file": ("bad.json", b'{"entries":[{"headword":123}]}', "application/json"),
            })
            assert r.status_code == 400
            assert list((tmp_path / "wordbooks").glob("*.json")) == []

    def test_json_and_csv_entry_cap(self, tmp_path, monkeypatch):
        from app.core import vocab
        big = [{"headword": f"w{i}", "trans": ["n. x"]} for i in range(20_001)]
        with pytest.raises(ValueError):
            vocab.detect_and_parse("big.json", json.dumps({"entries": big}).encode())
        csv_text = ("word,n. x\n" * 20_002).encode()
        with pytest.raises(ValueError):
            vocab.detect_and_parse("big.csv", csv_text)


class TestOrphanCardsAfterReimport:
    def test_reimport_fewer_words_removes_old_cards_from_queue_and_stats(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/wordbooks", json={
                "id": "wbTmp", "name": "临时",
                "entries": [{"headword": "cat", "trans": ["n. 猫"]},
                            {"headword": "dog", "trans": ["n. 狗"]}],
            })
            words = c.get("/api/words?wordbook_id=wbTmp").json()["items"]
            for w in words:
                assert _answer(c, w["id"], "spell", "wrong", wb="wbTmp").status_code == 200
            # 覆盖重导为仅含 bird
            r = c.post("/api/wordbooks", json={
                "id": "wbTmp", "name": "临时",
                "entries": [{"headword": "bird", "trans": ["n. 鸟"]}],
            })
            assert r.status_code == 200
            today = c.get("/api/today?wordbook_id=wbTmp").json()
            assert today["total"] == 1 and today["learned"] == 0
            assert today["today_review"] == 0
            q = c.get("/api/queue?wordbook_id=wbTmp&mode=mixed").json()
            heads = {i["headword"] for i in q["items"]}
            assert "dog" not in heads and "cat" not in heads
            qm = c.get("/api/queue?wordbook_id=wbTmp&mode=mistakes").json()
            assert qm["count"] == 0
            m = c.get("/api/mistakes?wordbook_id=wbTmp").json()
            assert m["counts"]["words"] == 0
            # 被移除的 dog 作答返回 404（不产生孤立卡）
            dog_id = next(w["id"] for w in words if w["headword"] == "dog")
            assert _answer(c, dog_id, "spell", "dog", wb="wbTmp").status_code == 404


class TestMistakeMastery:
    def test_mastered_word_leaves_both_summary_and_queue(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            c.post("/api/wordbooks", json={
                "id": "wb", "name": "x",
                "entries": [{"headword": "abandon", "trans": ["v. 放弃"]}],
            })
            wid = c.get("/api/words?wordbook_id=wb").json()["items"][0]["id"]
            assert _answer(c, wid, "spell", "wrong", wb="wb").status_code == 200
            # 初始应进入错题本与错题队列
            assert c.get("/api/mistakes?wordbook_id=wb").json()["counts"]["words"] == 1
            assert c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()["count"] == 1
            # 连续三次答对（消错规则为连续答对 3 次），应消错
            for _ in range(3):
                assert _answer(c, wid, "spell", "abandon", wb="wb").status_code == 200
            assert c.get("/api/mistakes?wordbook_id=wb").json()["counts"]["words"] == 0
            assert c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()["count"] == 0
            assert c.get("/api/mistakes/queue?wordbook_id=wb").json()["count"] == 0


class TestMistakesBudget:
    def test_mistakes_queue_respects_remaining_quota(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            entries = [{"headword": f"word{i:03d}", "trans": [f"v. 释义{i}"]} for i in range(5)]
            c.post("/api/wordbooks", json={"id": "wb", "name": "x", "entries": entries})
            ids = [w["id"] for w in c.get("/api/words?wordbook_id=wb").json()["items"]]
            for wid in ids:
                assert _answer(c, wid, "spell", "wrong", wb="wb").status_code == 200
            # 把这些卡视为昨天创建（今天之前学过），这样今天的作答计入复习配额
            from app.core import db as dbmod
            with dbmod.get_db() as conn:
                conn.execute("UPDATE cards SET created_at = '2026-01-01T00:00:00+00:00' WHERE wordbook_id = 'wb'")
                conn.execute("UPDATE reviews SET reviewed_at = '2026-01-01T00:00:00+00:00' WHERE card_id IN (SELECT id FROM cards WHERE wordbook_id='wb')")
            c.put("/api/plan/settings", json={
                "new_per_day": 5, "review_per_day": 3, "daily_minutes": 60,
                "focus": "mixed", "pause_new": False,
            })
            q = c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()
            assert q["count"] == 3
            # 答掉一张错题后（今日已复习 +1），队列应只剩 2 张且不含已答的那张
            first = q["items"][0]
            assert _answer(c, first["word_id"], "spell", "wrong", wb="wb").status_code == 200
            q2 = c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()
            assert q2["count"] == 2  # 当日复习配额 3 - 已用 1 = 2
            # review_per_day=0 时队列为空，与 /api/mistakes/queue 一致
            c.put("/api/plan/settings", json={
                "new_per_day": 5, "review_per_day": 0, "daily_minutes": 60,
                "focus": "mixed", "pause_new": False,
            })
            assert c.get("/api/queue?wordbook_id=wb&mode=mistakes").json()["count"] == 0
            assert c.get("/api/mistakes/queue?wordbook_id=wb").json()["count"] == 0
            # focus=mistakes 下计划 review 任务数与错题队列同源
            c.put("/api/plan/settings", json={
                "new_per_day": 5, "review_per_day": 3, "daily_minutes": 60,
                "focus": "mistakes", "pause_new": False,
            })
            plan = c.get("/api/plan/today?wordbook_id=wb").json()
            qm = c.get("/api/queue?wordbook_id=wb&mode=mixed").json()
            assert plan["plan_review"] == qm["count"]


class TestAuthAndHttpBoundaries:
    def test_login_code_ttl_is_longer(self):
        from app.core import security
        assert security.LOGIN_CODE_TTL >= 60

    def test_expired_or_used_code_with_cookie_redirects_home(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch, desktop=True, token="sess")
        with c:
            from app.core import security
            code = security.issue_login_code()
            assert c.get(f"/auth/session?code={code}", follow_redirects=False).status_code == 302
            # 已持 cookie 再次访问同一码（窗口重载/会话恢复）应 302 回首页而非 401 JSON
            r = c.get(f"/auth/session?code={code}", follow_redirects=False)
            assert r.status_code == 302
            # 未持 cookie 的客户端仍 401
            c.cookies.clear()
            assert c.get(f"/auth/session?code={code}", follow_redirects=False).status_code == 401

    def test_malformed_referer_returns_403_not_500(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/settings", json={"values": {"new_per_day": "10"}},
                       headers={"referer": "null"})
            assert r.status_code == 403
            r2 = c.post("/api/settings", json={"values": {"new_per_day": "10"}},
                        headers={"referer": "garbage"})
            assert r2.status_code == 403

    def test_origin_other_local_port_rejected_in_dev(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/settings", json={"values": {"new_per_day": "10"}},
                       headers={"origin": "http://127.0.0.1:9999"})
            assert r.status_code == 403
            # 与 Host 同源（testserver）放行
            r2 = c.post("/api/settings", json={"values": {"new_per_day": "10"}},
                        headers={"origin": "http://testserver"})
            assert r2.status_code == 200

    def test_chunked_small_body_parsed(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            payload = b'{"values":{"new_per_day":"10"}}'
            def gen():
                for i in range(0, len(payload), 4):
                    yield payload[i:i + 4]
            r = c.post("/api/settings", content=gen(),
                       headers={"content-type": "application/json", "transfer-encoding": "chunked"})
            assert r.status_code == 200, r.text
            assert r.json()["new_per_day"] == "10"

    def test_chunked_oversize_body_rejected(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            payload = b'{"values":{"price_currency":"' + b"x" * (26 * 1024 * 1024) + b'"}}'
            def gen():
                step = 1024 * 1024
                for i in range(0, len(payload), step):
                    yield payload[i:i + step]
            r = c.post("/api/settings", content=gen(),
                       headers={"content-type": "application/json", "transfer-encoding": "chunked"})
            assert r.status_code == 413

    def test_dev_error_responses_have_security_headers(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.get("/api/settings", headers={"host": "attacker.example"})
            assert r.status_code == 400
            assert r.headers.get("x-content-type-options") == "nosniff"
            assert r.headers.get("referrer-policy") == "no-referrer"
            assert r.headers.get("x-frame-options") == "DENY"

    def test_dev_error_cors_headers_only_for_known_origin(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            # 已知 dev 来源的 413 带一份 ACAO/ACAC/Vary + 三安全头
            big = b'{"values":{"new_per_day":"' + b"x" * (26 * 1024 * 1024) + b'"}}'
            r = c.post("/api/settings", content=big,
                       headers={"content-type": "application/json",
                                "origin": "http://127.0.0.1:5173"})
            assert r.status_code == 413
            assert r.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
            assert r.headers.get("access-control-allow-credentials") == "true"
            assert r.headers.get("vary") == "Origin"
            assert r.headers.get("x-content-type-options") == "nosniff"
            # 恶意来源的 403 不反射 ACAO，但仍带三安全头
            r2 = c.post("/api/settings", json={"values": {"new_per_day": "10"}},
                        headers={"origin": "https://evil.example"})
            assert r2.status_code == 403
            assert r2.headers.get("access-control-allow-origin") is None
            assert r2.headers.get("x-content-type-options") == "nosniff"

    def test_desktop_error_responses_have_no_cors_and_security_headers(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch, desktop=True, token="tok")
        with c:
            r = c.get("/api/settings", headers={"origin": "http://127.0.0.1:5173"})
            assert r.status_code == 401
            assert r.headers.get("access-control-allow-origin") is None
            assert r.headers.get("x-content-type-options") == "nosniff"
            assert r.headers.get("x-frame-options") == "DENY"

    def test_health_public_but_other_api_requires_token(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch, desktop=True, token="tok")
        with c:
            assert c.get("/api/health").status_code == 200
            assert c.get("/api/settings").status_code == 401


class TestCaAndBackup:
    def test_symlink_ca_rejected(self, tmp_path, monkeypatch):
        from app.core import config
        real = tmp_path / "ca.pem"
        real.write_text("-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n")
        link = tmp_path / "link.pem"
        try:
            link.symlink_to(real)
        except OSError:
            pytest.skip("当前环境无法创建符号链接")
        with pytest.raises(ValueError):
            config.validate_ca_file(str(link))

    def test_backup_restore_invalid_ca_returns_400(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            payload = {
                "version": 2, "schema_version": 14,
                "tables": {"settings": [{"key": "custom_ca_file", "value": "\\\\host\\share\\ca.pem"}]},
            }
            r = c.post("/api/backup/restore", json=payload)
            assert r.status_code == 400


class TestStatsAndPlanConsistency:
    def test_today_new_matches_plan_and_queue(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 50)
            for focus, minutes in (("mixed", 60), ("mixed", 30), ("mistakes", 60), ("review", 60)):
                c.put("/api/plan/settings", json={
                    "new_per_day": 45, "review_per_day": 150, "daily_minutes": minutes,
                    "focus": focus, "pause_new": False,
                })
                today = c.get("/api/today").json()
                plan = c.get("/api/plan/today").json()
                q = c.get("/api/queue?mode=mixed").json()
                new_ids = {i["word_id"] for i in q["items"] if i["is_new"]}
                assert today["today_new"] == plan["plan_new"]
                assert len(new_ids) <= plan["plan_new"]
                if focus in ("mistakes", "review"):
                    assert plan["plan_new"] == 0 and len(new_ids) == 0

    def test_focus_review_plan_has_no_new_task(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 20)
            c.put("/api/plan/settings", json={
                "new_per_day": 20, "review_per_day": 100, "daily_minutes": 60,
                "focus": "review", "pause_new": False,
            })
            plan = c.get("/api/plan/today").json()
            assert plan["plan_new"] == 0
            assert all(t["key"] != "new" or t["count"] == 0 for t in plan["tasks"])

    def test_rule_suggestion_never_turns_one_into_zero(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 3)
            c.put("/api/plan/settings", json={
                "new_per_day": 1, "review_per_day": 50, "daily_minutes": 60,
                "focus": "mixed", "pause_new": False,
            })
            adj = c.post("/api/plan/feedback", json={
                "content": "有点累", "mood": 2, "source": "checkin", "use_ai": False,
            }).json()
            assert adj["after"]["new_per_day"] >= 1

    def test_qtype_markdown_escaped(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            _seed(c, 2, "wb")
            r = c.post("/api/exams", json={
                "qtype": "阅读\n## INJECT", "total": 10, "correct": 5,
                "causes": ["粗心"], "note": "", "paper": "",
            })
            assert r.status_code == 200
            md = c.get("/api/report?wordbook_id=wb").json()["markdown"]
            exp = c.get("/api/report/export?wordbook_id=wb").json()["markdown"]
            assert "\n## INJECT" not in md and "\n## INJECT" not in exp
            assert "\\#\\# INJECT" in exp or "## INJECT" not in exp

    def test_error_tags_weighted_by_wrong_questions(self, tmp_path, monkeypatch):
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import db as dbmod
            today = dbmod.local_date()
            c.post("/api/exams", json={
                "qtype": "阅读", "total": 20, "correct": 19, "causes": ["粗心"],
                "note": "", "paper": "", "exam_date": today,
            })
            c.post("/api/exams", json={
                "qtype": "完形", "total": 20, "correct": 1, "causes": ["粗心"],
                "note": "", "paper": "", "exam_date": today,
            })
            # 多错因：一套卷错题只归第一个错因，各标签合计不超过 100%
            c.post("/api/exams", json={
                "qtype": "阅读", "total": 10, "correct": 5,
                "causes": ["粗心", "词汇"], "note": "", "paper": "",
                "exam_date": today,
            })
            tags = c.get("/api/stats").json()["error_tags"]
            tag = next(t for t in tags if t["tag"] == "粗心")
            assert tag["count"] == 3  # 套数（含多错因卷）
            assert sum(t["wrong_share"] for t in tags) <= 100.0
            assert tag["wrong_questions"] == 25  # 1 + 19 + 5（多错因卷错题只归首个标签）

    def test_elapsed_clamp_consistent(self, tmp_path, monkeypatch):
        from app.core import analytics
        assert analytics._elapsed_ms({"elapsed_ms": 999_999}) == 600_000
        assert analytics._elapsed_ms({"elapsed_ms": -5}) == 0


class TestDesktopEntry:
    def test_parse_port_fallback(self, monkeypatch):
        import desktop_entry as de
        monkeypatch.delenv("ET_PORT", raising=False)
        assert de._parse_port() == 0
        monkeypatch.setenv("ET_PORT", "abc")
        assert de._parse_port() == 0
        monkeypatch.setenv("ET_PORT", "99999")
        assert de._parse_port() == 0
        monkeypatch.setenv("ET_PORT", "8800")
        assert de._parse_port() == 8800

    def test_prepare_data_dir_reports_unwritable(self, tmp_path, monkeypatch):
        import desktop_entry as de
        from app.core import config
        bad = tmp_path / "file.txt"
        bad.write_text("x")
        monkeypatch.setattr(config, "DATA_DIR", bad)
        monkeypatch.setattr(config, "WORDBOOK_DIR", bad / "wordbooks")
        monkeypatch.setattr(config, "ECDICT_DIR", bad / "ecdict")
        monkeypatch.setattr(config, "TTS_DIR", bad / "tts")
        monkeypatch.setattr(config, "LOG_DIR", bad / "logs")
        monkeypatch.setattr(config, "WEBVIEW_DIR", bad / "webview")
        ok, msg = de._prepare_data_dir()
        assert ok is False and "数据目录不可写" in msg

    def test_focus_reopen_terminates_old_before_new(self, monkeypatch):
        """focus 重开 Edge 必须先终止旧进程再启动新进程，且重开期间 fallback_running 保持 True。"""
        import desktop_entry as de
        calls = []
        class FakeProc:
            def __init__(self, name):
                self.name = name
                self.alive = True
            def poll(self):
                return None if self.alive else 0
            def terminate(self):
                self.alive = False
                calls.append(("terminate", self.name))
            def wait(self, timeout=None):
                return 0
            def kill(self):
                self.alive = False
                calls.append(("kill", self.name))
        old_proc = FakeProc("old")
        new_proc = FakeProc("new")
        h = de.WindowHandle()
        h.set_fallback(old_proc, "http://127.0.0.1:1")
        monkeypatch.setattr(de, "_focus_edge_window", lambda p: False)
        def fake_open(url):
            calls.append(("open", "new"))
            return new_proc
        monkeypatch.setattr(de, "_open_edge_app", fake_open)
        seen_running = {}
        orig_terminate = de._terminate_proc
        def wrapped_terminate(proc, timeout=3.0):
            orig_terminate(proc, timeout)
            seen_running["during"] = h.fallback_running()
        monkeypatch.setattr(de, "_terminate_proc", wrapped_terminate)
        h.focus()
        assert calls == [("terminate", "old"), ("open", "new")], calls
        assert seen_running["during"] is True
        assert h.fallback_proc is new_proc
        assert h.fallback_running() is True

    def test_focus_reopen_visible_from_other_thread(self, monkeypatch):
        """主循环线程在 focus() 持锁期间也必须立即看到 fallback_running() == True（跨线程）。"""
        import threading
        import desktop_entry as de
        entered = threading.Event()
        release = threading.Event()
        class FakeProc:
            def poll(self): return None
            def terminate(self): pass
            def wait(self, timeout=None): return 0
            def kill(self): pass
        h = de.WindowHandle()
        h.set_fallback(FakeProc(), "http://127.0.0.1:1")
        monkeypatch.setattr(de, "_focus_edge_window", lambda p: False)
        def slow_open(url):
            entered.set()
            assert release.wait(2.0)
            return FakeProc()
        monkeypatch.setattr(de, "_open_edge_app", slow_open)
        t = threading.Thread(target=h.focus, daemon=True)
        t.start()
        assert entered.wait(2.0), "focus 未进入重开流程"
        seen = {}
        def probe():
            seen["running"] = h.fallback_running()
        p = threading.Thread(target=probe, daemon=True)
        p.start()
        p.join(1.0)
        assert not p.is_alive(), "fallback_running 被 focus 持锁阻塞"
        assert seen.get("running") is True
        release.set()
        t.join(2.0)
        assert h.fallback_running() is True

    def test_focus_edge_failure_falls_back_to_browser(self, monkeypatch):
        """重开时 Edge 启动失败：退回默认浏览器，不让主循环误判窗口关闭而退出服务。"""
        import desktop_entry as de
        calls = []
        class FakeProc:
            def poll(self): return None
            def terminate(self): calls.append("terminate")
            def wait(self, timeout=None): return 0
            def kill(self): pass
        h = de.WindowHandle()
        h.set_fallback(FakeProc(), "http://127.0.0.1:1")
        monkeypatch.setattr(de, "_focus_edge_window", lambda p: False)
        monkeypatch.setattr(de, "_open_edge_app", lambda url: None)
        monkeypatch.setattr(de.webbrowser, "open", lambda url: calls.append("browser") or True)
        h.focus()
        assert "terminate" in calls and "browser" in calls
        assert h.fallback_proc is None
        assert h.used_webbrowser is True
        assert h.fallback_running() is True

    def test_focus_before_ready_is_ignored(self, monkeypatch):
        """控制端口可能先于回退窗口就绪：此前到达的聚焦请求不得自行开窗。"""
        import desktop_entry as de
        calls = []
        monkeypatch.setattr(de, "_open_edge_app", lambda url: calls.append(url) or None)
        h = de.WindowHandle()
        h.focus()
        assert calls == []

    def test_focus_does_not_hold_lock_during_browser_open(self, monkeypatch):
        """默认浏览器调用挂起时不得阻塞 fallback_running/current_fallback。"""
        import threading
        import desktop_entry as de
        entered = threading.Event()
        release = threading.Event()
        def slow_open(url):
            entered.set()
            release.wait(2.0)
            return True
        h = de.WindowHandle()
        h.set_webbrowser("http://127.0.0.1:1")
        monkeypatch.setattr(h, "_open_default_browser", slow_open)
        t = threading.Thread(target=h.focus, daemon=True)
        t.start()
        assert entered.wait(2.0)
        seen = {}
        def probe():
            seen["running"] = h.fallback_running()
            seen["proc"] = h.current_fallback()
        p = threading.Thread(target=probe, daemon=True)
        p.start()
        p.join(1.0)
        assert not p.is_alive(), "fallback_running 被 focus 持锁阻塞"
        assert seen["running"] is True and seen["proc"] is None
        release.set()
        t.join(2.0)

    def test_job_id_guard_prevents_old_worker_clearing_new_task(self, tmp_path, monkeypatch):
        """旧 worker 的 finally 不得清掉新任务的 cancel/running（直接调用真实 _worker）。"""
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
        monkeypatch.setattr(wb, "build_books_from_ecdict", lambda *a, **k: [])
        # 当前任务是 job_id=5；旧 worker job_id=4 退出时不得清状态
        with wb._state.lock:
            wb._state.job_id = 5
            wb._state.running = True
            wb._state.stopping = False
            wb._state.cancel.clear()
        wb._worker(4)
        with wb._state.lock:
            assert wb._state.running is True
            assert wb._state.job_id == 5
            wb._state.running = False
            wb._state.job_id = 0
            wb._state.cancel.clear()
            wb._state.stopping = False

    def test_window_handle_focus_no_window_safe(self):
        import desktop_entry as de
        h = de.WindowHandle()
        h.focus()  # 不应抛异常
        assert h.fallback_proc is None

    def test_server_thread_graceful_shutdown(self):
        import desktop_entry as de
        class FakeServer:
            should_exit = False
        t = de.ServerThread(0)
        t.server = FakeServer()
        t.shutdown(timeout=0.1)
        assert t.server.should_exit is True
