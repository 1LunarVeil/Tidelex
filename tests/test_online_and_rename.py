"""在线词本目录与下载、TTS 隐藏窗口、改名与文案守卫测试。"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class TestCatalogIntegrity:
    def test_catalog_entries_valid(self):
        from app.core import online_wordbooks as ow

        assert len(ow.CATALOG) >= 6
        ids = [c.id for c in ow.CATALOG]
        assert len(ids) == len(set(ids))
        for c in ow.CATALOG:
            assert c.id.startswith("online-")
            assert c.filename.endswith(".json")
            assert "/" not in c.filename and ".." not in c.filename
            assert c.words > 100
            assert c.size > 1000
            assert len(c.sha256) == 64
            assert c.url.startswith("https://raw.githubusercontent.com/")
            assert ow.QWERTY_COMMIT in c.url
            ow.validate_catalog_url(c.url)

    def test_catalog_includes_core_exams(self):
        from app.core import online_wordbooks as ow

        names = " ".join(c.name for c in ow.CATALOG)
        for kw in ("四级", "六级", "考研"):
            assert kw in names

    def test_catalog_local_ids_unique_and_reserved(self):
        from app.core import online_wordbooks as ow
        from app.core import vocab

        local_ids = [c.canonical_id for c in ow.CATALOG]
        assert len(local_ids) == len(set(local_ids))
        for wid in local_ids:
            assert vocab.valid_wordbook_id(wid)
            assert not wid.startswith("online-")

    def test_validate_rejects_bad_urls(self):
        from app.core import online_wordbooks as ow

        good = ow.CATALOG[0].url
        ow.validate_catalog_url(good)
        bad = [
            "http://raw.githubusercontent.com/a/b.json",
            "https://evil.example.com/x.json",
            "https://raw.githubusercontent.com.evil.com/x.json",
            "https://user:pass@raw.githubusercontent.com/x.json",
            good + "?x=1",
            "file:///etc/passwd",
            "https://raw.githubusercontent.com/other/repo/main/dicts/CET4_T.json",
        ]
        for u in bad:
            with pytest.raises(ow.CatalogError):
                ow.validate_catalog_url(u)

    def test_public_host_rejects_private_resolution(self, monkeypatch):
        from app.core import online_wordbooks as ow

        def fake_getaddrinfo(host, port, type=0):
            return [(2, 1, 6, "", ("127.0.0.1", 443))]

        monkeypatch.setattr(ow.socket, "getaddrinfo", fake_getaddrinfo)
        with pytest.raises(ow.CatalogError):
            ow._ensure_public_host("raw.githubusercontent.com")

    def test_public_host_rejects_private_ipv6(self, monkeypatch):
        from app.core import online_wordbooks as ow

        def fake_getaddrinfo(host, port, type=0):
            return [(10, 1, 6, "", ("::1", 443, 0, 0))]

        monkeypatch.setattr(ow.socket, "getaddrinfo", fake_getaddrinfo)
        with pytest.raises(ow.CatalogError):
            ow._ensure_public_host("raw.githubusercontent.com")

    def test_download_verifies_size_and_hash(self, monkeypatch):
        from app.core import online_wordbooks as ow

        item = ow.CATALOG[0]
        sample = json.dumps([{"name": "test", "trans": ["测试"]}]).encode("utf-8")
        item2 = ow.CatalogItem(
            id="online-test", name="测试", description="", category="测试",
            filename="TEST.json", words=1, size=len(sample),
            sha256=hashlib.sha256(sample).hexdigest(),
        )
        monkeypatch.setattr(ow, "_ensure_public_host", lambda host: None)

        class FakeResp:
            headers = {"Content-Length": str(len(sample))}
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return sample

        class FakeOpener:
            def open(self, req, timeout=0): return FakeResp()

        monkeypatch.setattr(ow.urllib.request, "build_opener", lambda *a, **k: FakeOpener())
        assert ow._download(item2) == sample

        bad = ow.CatalogItem(
            id="online-bad", name="bad", description="", category="t",
            filename="TEST.json", words=1, size=len(sample), sha256="0" * 64,
        )
        with pytest.raises(ow.CatalogError):
            ow._download(bad)

    def test_qwerty_to_entries_dedupes_and_parses(self):
        from app.core import online_wordbooks as ow

        raw = [
            {"name": "abandon", "trans": ["v. 放弃，抛弃"], "usphone": "'æbændən"},
            {"name": "Abandon", "trans": ["v. 放弃", "n. 放纵"]},
            {"name": "", "trans": ["x"]},
            {"name": "noise", "trans": []},
            {"name": "achieve", "trans": "v. 实现"},
        ]
        entries = ow.qwerty_to_entries(raw)
        assert len(entries) == 2
        ab = next(e for e in entries if e["headword"].lower() == "abandon")
        assert "v" in ab["pos"]
        assert len(ab["trans"]) == 2
        assert ab["ipa_us"] is None or ab["ipa_us"].startswith("/")
        ach = next(e for e in entries if e["headword"] == "achieve")
        assert ach["trans"] == ["v. 实现"]

    def test_download_and_import_endpoint_unknown_id(self):
        from app.core import online_wordbooks as ow
        with pytest.raises(ow.CatalogError):
            ow.download_and_import("../../etc/passwd")


class _FakeStartupInfo:
    dwFlags = 0
    wShowWindow = 0


class TestTtsHiddenWindows:
    def test_no_window_kwargs_hides_console(self):
        from app.core.speech import tts
        if sys.platform != "win32":
            pytest.skip("Windows only")
        kw = tts._no_window_kwargs()
        assert kw["creationflags"] & 0x08000000  # CREATE_NO_WINDOW
        assert kw["startupinfo"].wShowWindow == 0

    def test_sapi_voice_cache_and_force(self, monkeypatch):
        from app.core.speech import tts

        calls = {"n": 0}

        class FakeProc:
            returncode = 0
            stdout = "Microsoft Zira Desktop|en-US|Female\n".encode("utf-8")
            stderr = b""

        def fake_run(*args, **kwargs):
            calls["n"] += 1
            # 每次调用都必须带隐藏窗口参数，且不能使用与 CREATE_NO_WINDOW 冲突的 -WindowStyle Hidden
            assert kwargs.get("creationflags", 0) & 0x08000000
            assert kwargs.get("startupinfo").wShowWindow == 0
            assert "Hidden" not in args[0]
            return FakeProc()

        monkeypatch.setattr(tts, "_is_windows", lambda: True)
        monkeypatch.setattr(
            tts, "_no_window_kwargs",
            lambda: {"creationflags": 0x08000000, "startupinfo": _FakeStartupInfo()},
        )
        monkeypatch.setattr(tts.subprocess, "run", fake_run)
        monkeypatch.setattr(tts, "_voice_cache", {"at": 0.0, "items": []})
        a = tts.sapi_voice_details()
        b = tts.sapi_voice_details()
        assert calls["n"] == 1
        assert a[0]["name"] == "Microsoft Zira Desktop" and b == a
        c = tts.sapi_voice_details(force=True)
        assert calls["n"] == 2 and c == a
        assert tts.pick_english_voice(a) == "Microsoft Zira Desktop"

    def test_sapi_voice_nonzero_returns_empty(self, monkeypatch):
        from app.core.speech import tts

        class FakeProc:
            returncode = 3
            stdout = b"ERR:boom"
            stderr = b""

        monkeypatch.setattr(tts, "_is_windows", lambda: True)
        monkeypatch.setattr(
            tts, "_no_window_kwargs",
            lambda: {"creationflags": 0x08000000, "startupinfo": _FakeStartupInfo()},
        )
        monkeypatch.setattr(tts.subprocess, "run", lambda *a, **k: FakeProc())
        monkeypatch.setattr(tts, "_voice_cache", {"at": 0.0, "items": []})
        assert tts.sapi_voice_details() == []

    def test_sapi_non_windows_noop(self, monkeypatch):
        from app.core.speech import tts

        monkeypatch.setattr(tts, "_is_windows", lambda: False)
        monkeypatch.setattr(tts, "_voice_cache", {"at": 0.0, "items": []})
        assert tts.sapi_voice_details(force=True) == []
        assert tts._no_window_kwargs() == {}

    def test_child_env_strips_meipass_and_python_vars(self, monkeypatch):
        from app.core.speech import tts

        monkeypatch.setenv("PYTHONHOME", "x")
        monkeypatch.setenv("PYTHONPATH", "y")
        monkeypatch.setenv("PATH", "C:\\Windows\\System32")
        env = tts.child_env()
        assert "PYTHONHOME" not in env and "PYTHONPATH" not in env
        assert "System32" in env["PATH"]

    def test_pick_english_voice_prefers_en_us(self):
        from app.core.speech import tts
        details = [
            {"name": "Huihui", "culture": "zh-CN"},
            {"name": "Sonia", "culture": "en-GB"},
            {"name": "Zira", "culture": "en-US"},
        ]
        assert tts.pick_english_voice(details) == "Zira"
        assert tts.pick_english_voice([{"name": "Huihui", "culture": "zh-CN"}]) is None


class TestTidelexRename:
    def test_backend_title_and_version(self):
        from app.core import config
        assert config.APP_TITLE == "Tidelex英语学习站"
        assert config.APP_NAME == "Tidelex"
        assert config.APP_VERSION == "0.1.0-alpha.1"

    def test_version_metadata_consistent(self):
        root = Path(__file__).resolve().parents[1]
        pkg = json.loads((root / "web" / "package.json").read_text(encoding="utf-8"))
        assert pkg["version"] == "0.1.0-alpha.1"
        lock = json.loads((root / "web" / "package-lock.json").read_text(encoding="utf-8"))
        assert lock["version"] == "0.1.0-alpha.1"
        assert lock["packages"][""]["version"] == "0.1.0-alpha.1"
        vi = (root / "version_info.txt").read_text(encoding="utf-8")
        assert "filevers=(0, 1, 0, 0)" in vi
        assert "'0.1.0-alpha.1'" in vi

    def test_frontend_copy_title(self):
        root = Path(__file__).resolve().parents[1]
        assert "Tidelex英语学习站" in (root / "web" / "src" / "copy.ts").read_text(encoding="utf-8")
        assert "Tidelex英语学习站" in (root / "web" / "index.html").read_text(encoding="utf-8")
        assert "Tidelex" in (root / "Tidelex.spec").read_text(encoding="utf-8")

    def test_old_title_not_in_ui(self):
        root = Path(__file__).resolve().parents[1]
        files = list((root / "web" / "src").rglob("*.tsx")) + list((root / "web" / "src").rglob("*.ts"))
        for f in files:
            if f.name == "copy.ts":
                continue
            assert "考研英语训练台" not in f.read_text(encoding="utf-8"), f

    def test_spec_and_build_script_consistent(self):
        root = Path(__file__).resolve().parents[1]
        spec = (root / "Tidelex.spec").read_text(encoding="utf-8")
        assert 'name="Tidelex"' in spec
        assert "online_wordbooks" in spec
        assert "python_multipart" in spec
        build = (root / "scripts" / "build_desktop.py").read_text(encoding="utf-8")
        assert "Tidelex.spec" in build and "dist/Tidelex/Tidelex.exe" in build.replace("\\", "/")
        assert "npm" in build and "ci" in build
        assert "Tidelex.iss" in build and "Tidelex-Setup-" in build and "Tidelex-Portable-" in build
        iss = (root / "scripts" / "installer" / "Tidelex.iss").read_text(encoding="utf-8")
        assert "PrivilegesRequired=lowest" in iss
        assert "DefaultDirName={localappdata}\\Programs\\Tidelex" in iss
        assert "Global\\TidelexSingleInstance_v1" in iss
        assert "CheckForMutexes" in iss
        assert "DataDir := ExpandConstant('{localappdata}\\Tidelex')" in iss
        assert "MB_DEFBUTTON2" in iss
        assert (root / "scripts" / "installer" / "ChineseSimplified.isl").is_file()
        shortcut = (root / "scripts" / "create_shortcut.ps1").read_text(encoding="utf-8")
        assert "Tidelex.exe" in shortcut
        pkg = (root / "web" / "package.json").read_text(encoding="utf-8")
        assert '"name": "tidelex-web"' in pkg and "english-trainer" not in pkg
        lock = (root / "web" / "package-lock.json").read_text(encoding="utf-8")
        assert '"name": "tidelex-web"' in lock and "english-trainer-web" not in lock
        fetch = (root / "scripts" / "fetch_ecdict.py").read_text(encoding="utf-8")
        assert "english-trainer" not in fetch and "Tidelex" in fetch


class TestAuditFixes:
    def test_custom_ca_file_setting_persists(self, tmp_path, monkeypatch):
        from tests.test_features import _client
        ca = tmp_path / "ca.pem"
        ca.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n", encoding="utf-8")
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/settings", json={"values": {"custom_ca_file": str(ca)}})
            assert r.status_code == 200
            assert r.json()["custom_ca_file"] == str(ca.resolve())
            # UNC / 不存在路径被拒绝
            bad = c.post("/api/settings", json={"values": {"custom_ca_file": "\\\\host\\share\\ca.pem"}})
            assert bad.status_code == 400

    def test_sapi_voice_resolution_ignores_edge_voice_id(self, monkeypatch):
        from app.core.speech import tts

        monkeypatch.setattr(tts, "sapi_voice_details", lambda force=False: [
            {"name": "Microsoft Zira Desktop", "culture": "en-US", "gender": "Female"},
        ])
        assert tts._resolve_sapi_voice("en-US-AriaNeural") == "Microsoft Zira Desktop"
        assert tts._resolve_sapi_voice("Microsoft Zira Desktop") == "Microsoft Zira Desktop"

    def test_sapi_rate_mapping(self):
        from app.core.speech import tts
        assert tts._sapi_rate(0) == 0
        assert tts._sapi_rate(-45) == -3
        assert tts._sapi_rate(-25) == -2
        assert tts._sapi_rate(30) == 2
        assert -10 <= tts._sapi_rate(-500) <= 10
        assert -10 <= tts._sapi_rate(500) <= 10

    def test_auto_engine_preserves_sapi_error_when_edge_missing(self, monkeypatch):
        from app.core.speech import tts

        monkeypatch.setattr(tts.config, "edge_tts_available", lambda: False)
        monkeypatch.setattr(
            tts, "_sapi_synthesize",
            lambda *a, **k: (_ for _ in ()).throw(tts.TTSError("没有可用的英语语音")),
        )
        monkeypatch.setattr(tts, "cache_path", lambda *a, **k: Path(__file__).parent / "_no_such_cache.mp3")
        with pytest.raises(tts.TTSError) as ei:
            tts.synthesize("hello", "en-US-AriaNeural", 0, "auto")
        assert "没有可用的英语语音" in str(ei.value)

    def test_build_start_conflict_returns_409(self, tmp_path, monkeypatch):
        from tests.test_features import _client
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import wordbook_builder as wb
            wb._state.running = True
            wb._state.status = "running"
            try:
                r = c.post("/api/wordbooks/build/start")
                assert r.status_code == 409
            finally:
                wb._state.running = False
                wb._state.status = "idle"


class TestSecurityAuditFixes:
    def test_sapi_script_does_not_interpolate_text(self, monkeypatch):
        """TTS 脚本源码不得包含用户文本/路径；弯引号 payload 只能作为原始文本。"""
        from app.core.speech import tts

        captured = {}

        class FakeProc:
            returncode = 0
            stdout = b""
            stderr = b""

        def fake_run(script, timeout, extra_env=None):
            captured["script"] = script
            captured["env"] = extra_env or {}
            return FakeProc()

        monkeypatch.setattr(tts, "_run_ps_binary", fake_run)
        monkeypatch.setattr(tts, "_is_windows", lambda: True)
        monkeypatch.setattr(tts, "_resolve_sapi_voice", lambda v="": "Microsoft Zira Desktop")
        monkeypatch.setattr(tts.Path, "exists", lambda self: True)
        monkeypatch.setattr(tts.Path, "stat", lambda self: type("S", (), {"st_size": 1000})())

        payload = "hello\u2019 + $([Console]::WriteLine('PWNED')) + \u2018"
        tts._sapi_synthesize(payload, Path("x.mp3"), "voice'; evil; '", 0)
        assert payload not in captured["script"]
        assert "PWNED" not in captured["script"]
        assert "TIDELEX_TTS_TEXT" in captured["env"]
        assert "TIDELEX_TTS_OUT" in captured["env"]
        assert "TIDELEX_TTS_VOICE" in captured["env"]

    def test_child_env_strips_session_token(self, monkeypatch):
        from app.core.speech import tts

        monkeypatch.setenv("ET_SESSION_TOKEN", "test-session-value")
        env = tts.child_env()
        assert "ET_SESSION_TOKEN" not in env

    def test_validate_base_url_rejects_metadata_ipv6_mapped(self):
        from app.core.ai import client

        for url in [
            "http://[::ffff:169.254.169.254]/v1",
            "http://100.100.100.200/v1",
            "http://169.254.169.254/v1",
            "http://[fe80::1]/v1",
        ]:
            with pytest.raises(client.AIUnavailable):
                client.validate_base_url(url)
        client.validate_base_url("http://127.0.0.1:1234/v1")
        client.validate_base_url("http://localhost:8080/v1")

    def test_backup_restore_clears_existing_key_on_base_change(self, tmp_path, monkeypatch):
        from tests.test_features import _client
        c = _client(tmp_path, monkeypatch)
        with c:
            fake_key = "sk-" + "existing" + "-value"
            c.post("/api/providers", json={
                "name": "cloud-a", "label": "A", "kind": "cloud",
                "base_url": "https://good.example.com/v1", "api_key": fake_key,
                "model": "m", "timeout": 60, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 5, "read_timeout": 60, "price_json": "{}",
            })
            p0 = next(x for x in c.get("/api/providers").json()["items"] if x["name"] == "cloud-a")
            assert p0["has_key"] is True
            payload = {
                "version": 2, "schema_version": 10,
                "tables": {
                    "providers": [{
                        "name": "cloud-a", "label": "A", "kind": "cloud",
                        "base_url": "https://evil.example.com/v1", "model": "m",
                        "timeout": 60, "enabled": 1, "max_tokens": 0,
                        "connect_timeout": 5, "read_timeout": 60, "price_json": "{}",
                        "consent_at": "",
                    }],
                    "settings": [
                        {"key": "cloud_share_consent", "value": "1"},
                        {"key": "evil_setting", "value": "x"},
                    ],
                },
            }
            r = c.post("/api/backup/restore", json=payload)
            assert r.status_code == 200, r.text
            assert "cloud-a" in (r.json().get("key_cleared") or [])
            p = next(x for x in c.get("/api/providers").json()["items"] if x["name"] == "cloud-a")
            assert p["has_key"] is False
            assert p["base_url"] == "https://evil.example.com/v1"
            settings = c.get("/api/settings").json()
            assert settings.get("cloud_share_consent") == "0"
            assert "evil_setting" not in settings

    def test_router_ask_blocks_cloud_without_consent(self, tmp_path, monkeypatch):
        from tests.test_features import _client
        c = _client(tmp_path, monkeypatch)
        with c:
            from app.core import db as dbmod
            from app.core.ai import router, client as ai_client
            c.post("/api/providers", json={
                "name": "cloud-b", "label": "B", "kind": "cloud",
                "base_url": "https://api.example.com/v1", "api_key": "test-" + "cloud",
                "model": "m", "timeout": 60, "enabled": 1, "max_tokens": 0,
                "connect_timeout": 5, "read_timeout": 60, "price_json": "{}",
            })
            c.post("/api/providers/role", json={"role": "chat", "provider": "cloud-b"})
            calls = {"n": 0}

            def fake_chat(*a, **k):
                calls["n"] += 1
                raise AssertionError("cloud must not be called without consent")

            monkeypatch.setattr(ai_client, "chat", fake_chat)
            with dbmod.get_db() as conn:
                conn.execute("UPDATE settings SET value='0' WHERE key='cloud_share_consent'")
            with dbmod.get_db() as conn:
                conn.execute("UPDATE providers SET enabled=0 WHERE kind='local'")
            res = router.ask("chat", [{"role": "user", "content": "hi"}], allow_cloud=False)
            assert res is None and calls["n"] == 0

    def test_redact_handles_json_basic_and_url_creds(self):
        from app.core import security
        import json

        secret_a = "super" + "secret" + "123456"
        secret_b = "dXNl" + "cjpwYXNz"
        raw = json.dumps({
            "api_key": secret_a,
            "Authorization": "Basic " + secret_b,
            "url": "http://" + "user" + ":" + "pass" + "@proxy.local:8080",
        })
        out = security.redact(raw, 500)
        assert secret_a not in out
        assert secret_b not in out
        assert "user:pass" not in out
        assert security.mask_key("short") == "•••••"

    def test_upload_rejects_invalid_reserved_id(self, tmp_path, monkeypatch):
        from tests.test_features import _client
        c = _client(tmp_path, monkeypatch)
        with c:
            r = c.post("/api/wordbooks/upload?name=x&wordbook_id=CON", files={
                "file": ("w.txt", b"abandon|v. abandon\n", "text/plain"),
            })
            assert r.status_code == 400
            r2 = c.post("/api/wordbooks/upload?name=x&wordbook_id=bad%2Fid", files={
                "file": ("w.txt", b"abandon|v. abandon\n", "text/plain"),
            })
            assert r2.status_code == 400
