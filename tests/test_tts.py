"""朗读相关测试。

重点覆盖两个真实踩过的坑：
1. 接口把文本截断到 200 字符 —— 长难句会被切掉三分之一
2. edge-tts 的 proxy="" 会被 aiohttp 当成"未设置"，回落到 HTTP_PROXY
   导致请求走代理拿 502
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.speech import tts  # noqa: E402


class TestCacheKey:
    def test_deterministic(self):
        assert tts._key("hello", "en-US-AriaNeural", 0) == tts._key(
            "hello", "en-US-AriaNeural", 0
        )

    def test_case_insensitive(self):
        # 大小写不同应命中同一份缓存
        assert tts._key("Hello", "v", 0) == tts._key("hello", "v", 0)

    def test_rate_changes_key(self):
        assert tts._key("hello", "v", 0) != tts._key("hello", "v", -25)

    def test_voice_changes_key(self):
        assert tts._key("hello", "a", 0) != tts._key("hello", "b", 0)

    def test_key_is_sha256_prefix(self):
        # 20 个 hex 字符
        k = tts._key("x", "y", 0)
        assert len(k) == 20
        int(k, 16)


class TestTTSError:
    def test_empty_text_rejected(self):
        with pytest.raises(tts.TTSError):
            tts.synthesize("", "en-US-AriaNeural", 0, "edge")

    def test_whitespace_only_rejected(self):
        with pytest.raises(tts.TTSError):
            tts.synthesize("   ", "en-US-AriaNeural", 0, "edge")

    def test_bad_engine_raises(self):
        with pytest.raises(tts.TTSError):
            tts.synthesize("hi", "en-US-AriaNeural", 0, "no-such-engine")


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


LONG_SENTENCE = (
    "The very fact that this attitude is so widespread suggests that it is not merely "
    "a matter of individual preference but a reflection of deeper structural forces, "
    "which in turn indicates that although people claim otherwise, the underlying "
    "pattern persists whereas the surface behaviour changes."
)


class TestTTSEndpoint:
    def test_empty_text_400(self, client):
        r = client.get("/api/tts?text=")
        assert r.status_code == 400

    def test_overlong_text_400(self, client):
        r = client.get("/api/tts", params={"text": "a" * 2000})
        assert r.status_code == 400

    def test_long_sentence_not_truncated(self, client):
        """255 字符的长难句必须能整句合成——这条是回归测试。

        以前接口写死 text[:200]，长句会被悄悄砍掉 55 个字符，
        用户以为在听整句，其实听到的是半句。
        """
        assert len(LONG_SENTENCE) > 200
        r = client.get("/api/tts", params={"text": LONG_SENTENCE})
        if r.status_code == 503:
            pytest.skip("朗读引擎不可用（离线且没有系统语音）")
        assert r.status_code == 200
        # 长句音频应明显大于单词
        assert len(r.content) > 20_000

    def test_voices_endpoint(self, client):
        r = client.get("/api/tts/voices").json()
        assert len(r["presets"]) >= 4
        accents = {v["accent"] for v in r["presets"]}
        assert "us" in accents and "uk" in accents


class TestProxyBypass:
    def test_proxy_env_removed_during_edge_call(self, monkeypatch):
        """edge-tts 调用期间，代理相关的环境变量必须被摘掉。

        aiohttp 会把 proxy="" 当成"未设置"，回落到 HTTP_PROXY，
        于是本地代理转发微软语音服务时拿 502。
        """
        import os

        captured = {}

        class FakeCommunicate:
            def __init__(self, text, voice, rate=None, **kw):
                captured["proxy_env"] = {
                    k: os.environ.get(k)
                    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
                }

            async def save(self, path):
                Path(path).write_bytes(b"x" * 2048)

        class FakeEdgeTTS:
            Communicate = FakeCommunicate

        monkeypatch.setitem(sys.modules, "edge_tts", FakeEdgeTTS())
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7890")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
        monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:7890")

        tts._run_async(
            tts._edge_synthesize("hello", "en-US-AriaNeural", 0, tts.cache_path("_proxytest", "v", 0))
        )

        for k, v in captured["proxy_env"].items():
            assert v is None, f"{k} 没被摘掉，请求会走代理"

        # 调用结束后环境要恢复，不能影响到别的东西
        assert os.environ.get("HTTP_PROXY") == "http://127.0.0.1:7890"

        tts.cache_path("_proxytest", "v", 0).unlink(missing_ok=True)
