"""调度与 API 的集成测试。

用临时数据库，绝不碰 data/english.db——
所以每个测试都能独立跑、并行跑，也不会影响真实学习进度。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """把 DATA_DIR/DB_PATH 指到临时目录，再建一个全新的 app。"""
    db_file = tmp_path / "test.db"
    schema = Path(__file__).resolve().parents[1] / "app" / "core" / "schema.sql"

    from app.core import config, db as dbmod

    monkeypatch.setattr(config, "DB_PATH", db_file)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "WORDBOOK_DIR", tmp_path / "wordbooks")
    monkeypatch.setattr(config, "TTS_DIR", tmp_path / "tts")
    monkeypatch.setattr(config, "RECORD_DIR", tmp_path / "recordings")
    monkeypatch.setattr(config, "MODEL_DIR", tmp_path / "models")
    monkeypatch.setattr(config, "SCHEMA_PATH", schema)
    monkeypatch.setattr(dbmod.config, "DB_PATH", db_file)
    monkeypatch.setattr(dbmod.config, "SCHEMA_PATH", schema)

    dbmod.init_db()

    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as c:
        yield c


def seed(client, n: int = 12, wordbook: str = "kaoyan-5500") -> None:
    """塞一批词进词本，按固定词频排好，让队列可预测。"""
    entries = []
    for i in range(n):
        entries.append({
            "headword": f"word{i:03d}",
            "trans": [f"v. 释义{i}"],
            "pos": ["v"],
            "freq_rank": 2000 + i,
        })
    r = client.post("/api/wordbooks", json={
        "id": wordbook,
        "name": "测试词本",
        "entries": entries,
    })
    assert r.status_code == 200, r.text


class TestQueue:
    def test_empty(self, client):
        r = client.get("/api/queue")
        assert r.status_code == 200
        assert r.json()["count"] == 0

    def test_new_words_produce_three_modes(self, client):
        seed(client, 2)
        q = client.get("/api/queue").json()
        modes = [i["mode"] for i in q["items"]]
        # 每个新词走 认词 -> 拼写 -> 回忆
        assert modes == ["recognize", "spell", "recall"] * 2

    def test_respects_new_per_day(self, client):
        seed(client, 10)
        client.post("/api/settings", json={"values": {"new_per_day": "3"}})
        q = client.get("/api/queue").json()
        assert q["count"] == 9   # 3 个词 × 3 种题型

    def test_skips_basic_words(self, client):
        seed(client, 3)
        client.post("/api/settings", json={"values": {"skip_below_rank": "99999"}})
        q = client.get("/api/queue").json()
        assert q["count"] == 0

    def test_no_duplicate_words_in_queue(self, client):
        seed(client, 2)
        q = client.get("/api/queue").json()
        spell_words = [i["headword"] for i in q["items"] if i["mode"] == "spell"]
        assert len(spell_words) == len(set(spell_words))


class TestAnswer:
    def test_correct_spell_advances(self, client):
        seed(client, 1)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "spell")

        r = client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "spell",
            "answer": item["headword"],
            "elapsed_ms": 3000,
        })
        assert r.status_code == 200
        body = r.json()
        assert body["verdict"] == "exact"
        assert body["correct"] is True
        assert body["rating"] == 3
        assert body["stability"] is not None
        assert body["due"]

    def test_wrong_spell_gets_again(self, client):
        seed(client, 1)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "spell")

        body = client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "spell",
            "answer": "zzzzzzzz",
            "elapsed_ms": 9000,
        }).json()
        assert body["verdict"] == "wrong"
        assert body["rating"] == 1
        assert body["correct"] is False

    def test_typo_is_near_not_wrong(self, client):
        seed(client, 1)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "spell")
        typo = item["headword"][:-1] + "x"

        body = client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "spell",
            "answer": typo,
            "elapsed_ms": 4000,
        }).json()
        assert body["verdict"] == "near"
        assert body["rating"] == 2

    def test_recall_partial(self, client):
        seed(client, 1)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "recall")

        body = client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "recall",
            "answer": "释义0",
            "elapsed_ms": 5000,
        }).json()
        assert body["verdict"] in {"exact", "partial"}
        assert body["correct"] is True

    def test_recognize_uses_self_rating(self, client):
        seed(client, 1)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "recognize")

        low = client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "recognize",
            "answer": "",
            "elapsed_ms": 1000,
            "self_rating": 1,
        }).json()
        assert low["rating"] == 1
        assert low["correct"] is False

    def test_review_persists(self, client):
        seed(client, 1)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "spell")
        client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "spell",
            "answer": item["headword"],
            "elapsed_ms": 2000,
        })

        today = client.get("/api/today").json()
        assert today["today"]["reviews"] == 1
        assert today["learned"] == 1

    def test_unknown_word_404(self, client):
        r = client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": 999999,
            "mode": "spell",
            "answer": "x",
            "elapsed_ms": 1000,
        })
        assert r.status_code == 404


class TestWordbooks:
    def test_import_and_search(self, client):
        seed(client, 5, "my-book")
        r = client.get("/api/words?wordbook_id=my-book&q=word001")
        assert r.status_code == 200
        assert r.json()["total"] >= 1

    def test_import_dedupes_by_sw(self, client):
        # "Word" 和 "word" 归一个词条
        client.post("/api/wordbooks", json={
            "id": "dup", "name": "重复测试",
            "entries": [
                {"headword": "Word", "trans": ["n. 词"]},
                {"headword": "word", "trans": ["n. 单词"]},
            ],
        })
        r = client.get("/api/words?wordbook_id=dup")
        assert r.json()["total"] == 1

    def test_lookup_global(self, client):
        seed(client, 3)
        r = client.get("/api/lookup?q=word001")
        assert len(r.json()["items"]) >= 1

    def test_delete_builtin_refused(self, client, tmp_path):
        # 普通导入不能覆盖内置/在线保留 id；本地内置词本可删除，但磁盘模板保留、在线词本重新出现下载入口
        from app.core import vocab

        wb_dir = tmp_path / "wordbooks"
        wb_dir.mkdir(exist_ok=True)
        template = {"id": "kaoyan-5500", "name": "考研", "kind": "builtin", "entries": [
            {"headword": "word000", "trans": ["v. 释义0"]},
        ]}
        (wb_dir / "kaoyan-5500.json").write_text(json.dumps(template), encoding="utf-8")
        r = client.post("/api/wordbooks", json={
            "id": "kaoyan-5500", "name": "试图覆盖内置",
            "entries": [{"headword": "word000", "trans": ["v. 释义0"]}],
        })
        assert r.status_code == 409
        r = client.post("/api/wordbooks", json={
            "id": "cet4", "name": "试图覆盖在线",
            "entries": [{"headword": "word000", "trans": ["v. 释义0"]}],
        })
        assert r.status_code == 409
        vocab.load_wordbook(template)
        r = client.delete("/api/wordbooks/kaoyan-5500")
        assert r.status_code == 200
        assert r.json()["deleted"] == "kaoyan-5500"
        # 内置模板保留在磁盘上，可重新导入；在线槽位 release 后重新可下载
        assert (wb_dir / "kaoyan-5500.json").exists()
        assert client.get("/api/wordbooks").json()["items"] == []

    def test_delete_active_online_wordbook_restores_download(self, client):
        from app.core import online_wordbooks as ow

        # 模拟在线词本已安装（不经网络，直接写库与本地文件）
        wb = {"id": "cet4", "name": "四级词汇（CET-4）", "kind": "online", "source": "qwerty-learner",
              "entries": [{"headword": "abandon", "trans": ["v. 放弃"]},
                          {"headword": "ability", "trans": ["n. 能力"]}]}
        client.post("/api/wordbooks", json={
            "id": "user-tmp", "name": "临时", "entries": [{"headword": "temp", "trans": ["n. 临时"]}],
        })
        from app.core import vocab
        vocab.load_wordbook(wb)
        vocab.save_payload_file(wb, subdir="online")
        client.post("/api/settings", json={"values": {"active_wordbook": "cet4"}})
        cat = {x["id"]: x for x in client.get("/api/wordbooks/online").json()["items"]}
        assert cat["online-cet4"]["installed"] is True
        assert cat["online-cet4"]["local_id"] == "cet4"
        r = client.delete("/api/wordbooks/cet4")
        assert r.status_code == 200
        assert r.json()["active_wordbook"] == "user-tmp"
        assert not (Path(vocab.config.WORDBOOK_DIR) / "online" / "cet4.json").exists()
        cat = {x["id"]: x for x in client.get("/api/wordbooks/online").json()["items"]}
        assert cat["online-cet4"]["installed"] is False

    def test_builtin_list_hides_imported_and_online_shared(self, client, tmp_path):
        wb_dir = tmp_path / "wordbooks"
        wb_dir.mkdir(exist_ok=True)
        for wid, name, kind in (("cet4", "四级", "builtin"), ("kaoyan-senses", "熟词僻义", "builtin")):
            (wb_dir / f"{wid}.json").write_text(json.dumps({
                "id": wid, "name": name, "kind": kind, "entries": [{"headword": "a", "trans": ["x"]}],
            }), encoding="utf-8")
        items = client.get("/api/wordbooks/builtin").json()["items"]
        # cet4 与在线词本共用槽位，不重复列入内置；kaoyan-senses 可导入
        assert [x["id"] for x in items] == ["kaoyan-senses"]
        r = client.post("/api/wordbooks/builtin/load?only=cet4")
        assert r.json()["loaded"][0]["error"]
        r = client.post("/api/wordbooks/builtin/load?only=kaoyan-senses")
        assert r.json()["loaded"][0]["total"] == 1
        # 导入后不再在内置列表出现
        assert client.get("/api/wordbooks/builtin").json()["items"] == []

    def test_export_roundtrip(self, client):
        seed(client, 2, "export-test")
        payload = client.get("/api/wordbooks/export-test/export").json()
        assert len(payload["entries"]) == 2
        assert payload["entries"][0]["headword"]


class TestSettings:
    def test_defaults_present(self, client):
        s = client.get("/api/settings").json()
        assert s["new_per_day"] == "45"
        assert s["tts_voice"]
        assert "skip_below_rank" in s

    def test_persist(self, client):
        client.post("/api/settings", json={"values": {"new_per_day": "120"}})
        assert client.get("/api/settings").json()["new_per_day"] == "120"

    def test_rejects_unknown_keys(self, client):
        client.post("/api/settings", json={"values": {"evil_key": "x"}})
        assert "evil_key" not in client.get("/api/settings").json()


class TestProviders:
    def test_defaults_seeded(self, client):
        r = client.get("/api/providers").json()
        names = {p["name"] for p in r["items"]}
        # 预置的是"端点"，不是具体模型
        assert "local-lmstudio" in names
        assert "local-llamacpp" in names

    def test_no_model_hardcoded(self, client):
        """默认端点不该内置任何模型名——模型换代很快，必须由用户从列表里选。"""
        r = client.get("/api/providers").json()
        for p in r["items"]:
            assert p["model"] == "", f"{p['name']} 预置了模型名 {p['model']}"

    def test_role_map(self, client):
        r = client.get("/api/providers").json()
        assert r["roles"]["grade"] == "local-lmstudio"

    def test_save_and_delete(self, client):
        client.post("/api/providers", json={
            "name": "test-cloud",
            "label": "云端",
            "base_url": "https://example.com/v1",
            "model": "x",
        })
        names = {p["name"] for p in client.get("/api/providers").json()["items"]}
        assert "test-cloud" in names

        client.delete("/api/providers/test-cloud")
        names = {p["name"] for p in client.get("/api/providers").json()["items"]}
        assert "test-cloud" not in names

    def test_switch_model(self, client):
        r = client.post("/api/providers/local-lmstudio/model",
                        json={"model": "some-moe-model"})
        assert r.status_code == 200
        body = r.json()
        assert body["model"] == "some-moe-model"
        assert body["max_tokens"] > 0

        found = {p["name"]: p for p in client.get("/api/providers").json()["items"]}
        assert found["local-lmstudio"]["model"] == "some-moe-model"

    def test_health_reports_missing_model(self, client):
        """没选模型时，健康检查要给出可操作的提示而不是笼统的 offline。"""
        r = client.post("/api/providers/test").json()
        lmstudio = next(i for i in r["items"] if i["name"] == "local-lmstudio")
        assert lmstudio["ok"] is False
        assert "模型" in lmstudio["detail"]


class TestMaxTokensGuess:
    def test_reasoning_models_get_bigger_budget(self):
        from app.core.ai.client import guess_max_tokens

        assert guess_max_tokens("qwen3.5-9b") >= 4000
        assert guess_max_tokens("deepseek-r1:7b") >= 4000

    def test_plain_models_get_default(self):
        from app.core.ai.client import guess_max_tokens

        assert 1000 <= guess_max_tokens("ling3.0-tiny") <= 2000
        assert guess_max_tokens("") <= 2000


class TestStats:
    def test_overview_counts(self, client):
        seed(client, 3)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "spell")
        client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "spell",
            "answer": item["headword"],
            "elapsed_ms": 1500,
        })

        s = client.get("/api/stats").json()
        assert s["overview"]["learned"] == 1
        assert s["overview"]["total"] == 3
        assert s["overview"]["progress"] > 0
        assert len(s["daily"]) >= 1
        assert any(m["mode"] == "spell" for m in s["modes"])

    def test_report_markdown(self, client):
        seed(client, 2)
        r = client.get("/api/report")
        assert r.status_code == 200
        assert "英语学习周报" in r.json()["markdown"]

    def test_report_ai_degrades_gracefully(self, client):
        seed(client, 2)
        # 关键契约：不管 AI 端点是否可用，都必须返回可用的周报。
        # 有端点时 ai 是文本；没端点时 ai 为 null 但 markdown 仍要有内容。
        from app.core import db as dbmod

        with dbmod.get_db() as conn:
            conn.execute("UPDATE providers SET enabled = 0")
        r = client.get("/api/report?with_ai=true")
        assert r.status_code == 200
        body = r.json()
        assert body["ai"] is None
        assert "英语学习周报" in body["markdown"]


class TestBackup:
    def test_roundtrip(self, client):
        seed(client, 3)
        q = client.get("/api/queue").json()["items"]
        item = next(i for i in q if i["mode"] == "spell")
        client.post("/api/answer", json={
            "wordbook_id": "kaoyan-5500",
            "word_id": item["word_id"],
            "mode": "spell",
            "answer": item["headword"],
            "elapsed_ms": 1000,
        })

        snap = client.get("/api/backup").json()
        assert len(snap["tables"]["words"]) >= 3
        assert len(snap["tables"]["cards"]) == 1
        # providers 只保留非密钥配置，API key 字段绝不出现在备份里
        assert "providers" in snap["tables"]
        for p in snap["tables"]["providers"]:
            assert "api_key" not in p and "api_key_enc" not in p
        assert "role_map" in snap["tables"]

        client.post("/api/backup/restore", json=snap)
        assert client.get("/api/today").json()["learned"] == 1

    def test_bad_payload_rejected(self, client):
        r = client.post("/api/backup/restore", json={"nope": 1})
        assert r.status_code == 400


class TestTranslate:
    def test_rule_fallback_works(self, client):
        # 停用所有端点，确保走的是规则兜底而不是真实模型
        from app.core import db as dbmod

        with dbmod.get_db() as conn:
            conn.execute("UPDATE providers SET enabled = 0")
        r = client.post("/api/translate/grade", json={
            "source": "The environment is fragile.",
            "answer": "环境很脆弱。",
            "direction": "en2zh",
            "key_terms": ["环境", "脆弱"],
        })
        assert r.status_code == 200
        body = r.json()
        assert body["engine"] == "rule"
        assert 0 <= body["score"] <= 100

    def test_ai_grade_shape_when_available(self, client):
        """有端点时，返回结构必须带四维分和 errors 列表。"""
        from app.core.ai import router

        if not any(p.enabled for p in router.list_providers()):
            pytest.skip("没有启用的 AI 端点")

        r = client.post("/api/translate/grade", json={
            "source": "The environment is fragile.",
            "answer": "环境很脆弱。",
            "direction": "en2zh",
            "persist": False,
        })
        if r.status_code != 200:
            pytest.skip("端点不可达")
        body = r.json()
        assert "score" in body
        assert isinstance(body["errors"], list)
        if body["engine"] == "ai":
            assert set(body["dimensions"]) >= {"faithfulness", "fluency"}

    def test_ai_unavailable_degrades_to_local_hint(self, client):
        # 端点全部停用时，讲句降级为本地结构提示而不是报错卡住
        from app.core import db as dbmod

        with dbmod.get_db() as conn:
            conn.execute("UPDATE providers SET enabled = 0")
        r = client.post("/api/ai/explain", json={
            "sentence": "Although it rained, which surprised nobody, the match went on.",
        })
        assert r.status_code == 200
        body = r.json()
        assert body["engine"] == "rule"
        assert body["degraded"] is True
        assert "although" in body["text"].lower()


class TestHealth:
    def test_health(self, client):
        assert client.get("/api/health").json()["ok"] is True

    def test_tts_voices(self, client):
        r = client.get("/api/tts/voices").json()
        assert len(r["presets"]) >= 2
        assert any(v["accent"] == "uk" for v in r["presets"])
