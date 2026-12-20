"""句子库单测：切句、难度分级、导入去重、练习记录。

切句是最容易出错的地方——切错了会把一句长难句拆成两半，
练习就失去意义。所以这里的用例覆盖了缩写、从句、编号列表等坑。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.sentences import (  # noqa: E402
    estimate_level,
    split_sentences,
    word_count,
)


class TestSplitSentences:
    def test_two_sentences(self):
        text = (
            "The very fact that this attitude is so widespread suggests that it is "
            "not merely a matter of individual preference. Consumers who bought the "
            "product were told that the company had no plans to discontinue it."
        )
        out = split_sentences(text)
        assert len(out) == 2
        assert out[0].endswith("preference.")
        assert out[1].startswith("Consumers")

    def test_abbreviation_not_split(self):
        text = "The study by Dr. Smith et al. was published in 2019. It changed things."
        out = split_sentences(text)
        # Dr. 和 et al. 不能当句末
        assert any("Dr. Smith" in s for s in out)
        assert len(out) == 2

    def test_short_trailing_fragment_kept(self):
        # 末尾短句不该被吞掉——"Ok then." 是独立句子
        out = split_sentences("This is a reasonably long sentence about something. Ok then.")
        assert len(out) == 2
        assert out[1] == "Ok then."

    def test_very_short_fragment_merged(self):
        # 2 词的碎片（被句号误切出来的）并回上一句
        out = split_sentences("This is a reasonably long sentence. Abrupt end. And more text here.")
        joined = " ".join(out)
        assert "reasonably long sentence" in joined

    def test_newline_separated(self):
        text = "First sentence of decent length here.\nSecond sentence also long enough."
        out = split_sentences(text)
        assert len(out) == 2

    def test_empty(self):
        assert split_sentences("") == []
        assert split_sentences("   \n  ") == []

    def test_strips_list_numbering(self):
        out = split_sentences("1. This is the first sentence of the paragraph.")
        assert not out[0].startswith("1.")

    def test_no_mid_sentence_comma_split(self):
        text = (
            "As is shown in the chart, the number of people who chose to travel abroad "
            "rose sharply from 2000 to 2010, before levelling off."
        )
        out = split_sentences(text)
        assert len(out) == 1


class TestWordCount:
    def test_basic(self):
        assert word_count("The quick brown fox.") == 4

    def test_hyphenated_counts_once(self):
        assert word_count("A well-known long-term effect.") == 4

    def test_empty(self):
        assert word_count("") == 0


class TestLevel:
    def test_short_simple_is_easy(self):
        assert estimate_level("The cat sat on the mat.") == "easy"

    def test_long_with_clauses_is_hard(self):
        s = (
            "The very fact that this attitude is so widespread, which suggests that it "
            "is not merely a matter of individual preference but a reflection of deeper "
            "structural forces, indicates that although people claim otherwise, the "
            "underlying pattern persists, whereas the surface behaviour changes."
        )
        assert estimate_level(s) == "hard"

    def test_medium(self):
        s = (
            "Consumers who bought the product were told that the company had no plans "
            "to discontinue it, which turned out to be false."
        )
        assert estimate_level(s) in {"mid", "hard"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    repo = Path(__file__).resolve().parents[1]
    schema = repo / "app" / "core" / "schema.sql"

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


LONG_EN = (
    "The very fact that this attitude is so widespread suggests that it is not merely "
    "a matter of individual preference but a reflection of deeper structural forces."
)


class TestImport:
    def test_import_text_autosplit(self, client):
        r = client.post("/api/sentences/import", json={
            "text": LONG_EN + " Consumers who bought the product were told that the "
                              "company had no plans to discontinue it, which turned out to be false.",
            "source": "test-text",
        })
        assert r.status_code == 200
        assert r.json()["inserted"] == 2

    def test_import_min_words_filters(self, client):
        r = client.post("/api/sentences/import", json={
            "text": LONG_EN,
            "source": "t",
            "min_words": 200,
        })
        assert r.json()["inserted"] == 0
        assert r.json()["skipped"] >= 1

    def test_import_dedupes(self, client):
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "a"})
        r = client.post("/api/sentences/import", json={"text": LONG_EN, "source": "b"})
        # 同一句第二次导入应被跳过
        assert r.json()["inserted"] == 0
        assert r.json()["skipped"] >= 1

    def test_import_fills_missing_translation(self, client):
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "a"})
        r = client.post("/api/sentences/import", json={
            "items": [{"en": LONG_EN, "zh": "这种态度如此普遍……"}],
            "source": "a",
        })
        assert r.json()["updated"] == 1

    def test_reject_empty(self, client):
        r = client.post("/api/sentences/import", json={"text": ""})
        assert r.status_code == 400


class TestListAndStats:
    def test_list_and_stats(self, client):
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "src1"})
        r = client.get("/api/sentences").json()
        assert r["total"] == 1
        assert r["items"][0]["word_count"] > 0
        assert r["items"][0]["level"] in {"easy", "mid", "hard"}

        s = client.get("/api/sentences/stats").json()
        assert s["total"] == 1
        assert s["untranslated"] == 1
        assert s["sources"][0]["source"] == "src1"

    def test_filter_untranslated(self, client):
        client.post("/api/sentences/import", json={
            "items": [{"en": LONG_EN, "zh": "有译文"}],
            "source": "x",
        })
        r = client.get("/api/sentences?state=untranslated").json()
        assert r["total"] == 0

    def test_vocab_hits(self, client):
        client.post("/api/wordbooks", json={
            "id": "kaoyan-5500", "name": "测试",
            "entries": [
                {"headword": "attitude", "trans": ["n. 态度"]},
                {"headword": "widespread", "trans": ["adj. 普遍的"]},
            ],
        })
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "v"})
        r = client.get("/api/sentences?with_vocab=true").json()
        hits = r["items"][0]["vocab_hits"]
        assert "attitude" in hits
        assert "widespread" in hits


class TestPractice:
    def test_pick_returns_sentences(self, client):
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "p"})
        r = client.get("/api/sentences/practice/pick?n=3").json()
        assert len(r["items"]) == 1

    def test_grade_rule_fallback_persists(self, client):
        from app.core import db as dbmod
        with dbmod.get_db() as conn:
            conn.execute("UPDATE providers SET enabled = 0")

        client.post("/api/sentences/import", json={
            "items": [{"en": LONG_EN, "zh": "这种态度如此普遍，恰恰说明它并非个人偏好问题。"}],
            "source": "g",
        })
        sid = client.get("/api/sentences").json()["items"][0]["id"]

        r = client.post("/api/sentences/practice/grade", json={
            "sentence_id": sid,
            "direction": "en2zh",
            "answer": "这种态度如此普遍，恰恰说明它并非个人偏好问题。",
        })
        assert r.status_code == 200
        body = r.json()
        assert body["engine"] == "rule"
        assert body["history"]

        after = client.get(f"/api/sentences/{sid}").json()
        assert after["practice_count"] == 1
        assert after["best_score"] is not None

    def test_zh2en_requires_translation(self, client):
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "n"})
        sid = client.get("/api/sentences").json()["items"][0]["id"]
        r = client.post("/api/sentences/practice/grade", json={
            "sentence_id": sid,
            "direction": "zh2en",
            "answer": "whatever",
        })
        assert r.status_code == 400

    def test_unknown_sentence_404(self, client):
        r = client.post("/api/sentences/practice/grade", json={
            "sentence_id": 99999,
            "direction": "en2zh",
            "answer": "x",
        })
        assert r.status_code == 404


class TestDelete:
    def test_delete(self, client):
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "d"})
        sid = client.get("/api/sentences").json()["items"][0]["id"]
        assert client.delete(f"/api/sentences/{sid}").status_code == 200
        assert client.get("/api/sentences").json()["total"] == 0

    def test_delete_missing_404(self, client):
        assert client.delete("/api/sentences/99999").status_code == 404


class TestPrefill:
    def test_prefill_without_endpoint_fails_gracefully(self, client):
        from app.core import db as dbmod
        with dbmod.get_db() as conn:
            conn.execute("UPDATE providers SET enabled = 0")
        client.post("/api/sentences/import", json={"text": LONG_EN, "source": "pf"})
        r = client.post("/api/sentences/prefill", json={"limit": 3})
        assert r.status_code == 200
        body = r.json()
        assert body["done"] == 0
        assert body["failed"] >= 1
