"""词库下载与构建：首启空词库时由用户在客户端内主动触发。

流程：
1. 下载 ECDICT 压缩包（MIT，GitHub Release，支持断点续传与 SHA-256 校验）
2. 安全解压 stardict.db
3. 用 ECDICT 的 cet4/cet6/ky 标签构建词本 JSON
4. 导入数据库

设计为「后台任务 + 轮询进度」：下载约 200MB、解压约 850MB，
可以取消、失败可重试；进度写入进程内任务状态与 SQLite `jobs` 表。
"""
from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from . import config, db, grading, vocab

ECDICT_VERSION = "1.0.28"
ECDICT_URL = (
    f"https://github.com/skywind3000/ECDICT/releases/download/{ECDICT_VERSION}/"
    "ecdict-sqlite-28.zip"
)
ECDICT_SHA256 = "ea01f76a3b3351021ce47077e89234465cc9441c8793054495320d06c0c3f3f6"
ECDICT_EXPECTED_SIZE = 216_765_132
ALLOWED_HOSTS = {
    "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com",
}


class JobCancelled(RuntimeError):
    pass


class JobFailed(RuntimeError):
    pass


class BuildConflict(RuntimeError):
    """已有 ECDICT 构建任务在运行。"""


def _sha256_file(path: Path, cancel: threading.Event | None = None) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            if cancel is not None and cancel.is_set():
                raise JobCancelled()
            h.update(chunk)
    return h.hexdigest()


def _assert_safe_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise JobFailed(f"拒绝非 https 地址：{url}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise JobFailed(f"拒绝不在白名单里的主机：{host}")


def _read_chunk(resp, size: int, cancel: threading.Event, timeout: float = 2.0) -> bytes:
    """读取一块响应数据，同时把底层 socket 超时压到 timeout 秒。

    注意：Python 的 SocketIO 在一次 socket.timeout 后会拒绝继续读取，
    所以这里不做“超时后重试读”；超时由调用方的重试/续传逻辑处理，
    取消请求最迟在一个 socket 超时（2 秒）内被检查到。
    """
    if cancel.is_set():
        raise JobCancelled()
    try:
        resp.fp.raw._sock.settimeout(timeout)
    except Exception:
        pass
    try:
        if hasattr(resp, "read1"):
            return resp.read1(size)
        return resp.read(size)
    except (socket.timeout, TimeoutError):
        if cancel.is_set():
            raise JobCancelled()
        raise


def download_ecdict(dest: Path, cancel: threading.Event, progress) -> None:
    _assert_safe_url(ECDICT_URL)
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 6):
        if cancel.is_set():
            raise JobCancelled()
        have = dest.stat().st_size if dest.exists() else 0
        if have >= ECDICT_EXPECTED_SIZE:
            break
        headers = {"User-Agent": "Tidelex/1.1 (ECDICT fetch)"}
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(ECDICT_URL, headers=headers)
        try:
            # 连接/首包超时 2 秒；分块读取在 _read_chunk 中同样压到 2 秒，
            # 因此连接阶段卡住时取消最迟约 2 秒生效；失败后按断点续传重试
            with urllib.request.urlopen(req, timeout=2) as resp:
                mode = "ab" if have and getattr(resp, "status", 200) == 206 else "wb"
                if mode == "wb":
                    have = 0
                with dest.open(mode) as fh:
                    while True:
                        if cancel.is_set():
                            raise JobCancelled()
                        chunk = _read_chunk(resp, 1 << 16, cancel)
                        if not chunk:
                            break
                        fh.write(chunk)
                        have += len(chunk)
                        progress(min(have / ECDICT_EXPECTED_SIZE * 100, 99.0),
                                 f"下载 ECDICT {have / 1e6:.1f} / {ECDICT_EXPECTED_SIZE / 1e6:.0f} MB")
                        time.sleep(0.005)
        except JobCancelled:
            raise
        except Exception as exc:
            progress(0, f"下载失败第 {attempt} 次，重试中：{str(exc)[:80]}")
            if cancel.wait(min(3 * attempt, 8)):
                raise JobCancelled()
    if not dest.exists() or dest.stat().st_size < ECDICT_EXPECTED_SIZE:
        raise JobFailed("ECDICT 下载不完整，请检查网络后重试")
    progress(99, "校验文件完整性…")
    digest = _sha256_file(dest, cancel)
    if digest.lower() != ECDICT_SHA256.lower():
        dest.unlink(missing_ok=True)
        raise JobFailed("ECDICT 文件校验失败（SHA-256 不匹配），请重试下载")


def _sqlite_usable(db_path: Path, deep: bool = True, cancel: threading.Event | None = None) -> bool:
    """完整性校验：能打开且 stardict 表可查询、行数不为 0。

    deep=True 时额外执行 PRAGMA quick_check（解压后校验用）；
    轮询状态接口用 deep=False，避免对 850MB 库反复全表扫描。
    传入 cancel 时，校验前后各检查一次取消。
    """
    if cancel is not None and cancel.is_set():
        raise JobCancelled()
    if not db_path.exists() or db_path.stat().st_size <= 100_000_000:
        return False
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("SELECT COUNT(*) AS n FROM stardict").fetchone()
            if not row or int(row[0] or 0) <= 0:
                return False
            if not deep:
                return True
            if cancel is not None and cancel.is_set():
                raise JobCancelled()
            quick = conn.execute("PRAGMA quick_check").fetchone()
            return bool(quick and str(quick[0]).lower() == "ok")
        finally:
            conn.close()
    except JobCancelled:
        raise
    except Exception:
        return False


def extract_ecdict(zip_path: Path, target_dir: Path, progress, cancel: threading.Event | None = None) -> Path:
    """解压 stardict.db 到临时文件并原子替换；已有损坏库会自动重解压。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    db_path = target_dir / "stardict.db"
    if _sqlite_usable(db_path, cancel=cancel):
        return db_path
    if db_path.exists():
        # 旧库存在但损坏/不完整：删掉后重新解压
        try:
            db_path.unlink()
        except OSError:
            pass
    progress(0, "解压词典（约 850 MB）…")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = [i for i in zf.infolist() if not i.is_dir()]
            total = sum(i.file_size for i in members) or 1
            done = 0
            for info in members:
                name = info.filename
                if name.startswith(("/", "\\")) or ".." in name or "/" in name or "\\" in name or ":" in name:
                    raise JobFailed(f"压缩包内有可疑路径：{name}")
                dest = (target_dir / name).resolve()
                dest.relative_to(target_dir.resolve())
                tmp = dest.with_name(dest.name + ".part")
                try:
                    with zf.open(info) as src, tmp.open("wb") as out:
                        while True:
                            if cancel is not None and cancel.is_set():
                                raise JobCancelled()
                            chunk = src.read(1 << 20)
                            if not chunk:
                                break
                            out.write(chunk)
                            done += len(chunk)
                            progress(done / total * 100, f"解压词典 {done / 1e6:.0f} MB")
                    tmp.replace(dest)
                finally:
                    tmp.unlink(missing_ok=True)
    except zipfile.BadZipFile as exc:
        raise JobFailed("ECDICT 压缩包损坏，请重试下载") from exc
    if not db_path.exists():
        raise JobFailed("解压后没找到 stardict.db")
    if not _sqlite_usable(db_path, cancel=cancel):
        db_path.unlink(missing_ok=True)
        raise JobFailed("解压后的词典数据库校验失败，请重试构建")
    return db_path


# ---- 词本构建（与已分发的词本 JSON 同结构，全部来自 ECDICT MIT 数据）----

PHON_FIX = str.maketrans({"ә": "ə", "ɑ": "ɑ", "ɔ": "ɔ", "ɡ": "g"})


def _norm_word(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (w or "").lower())


def _clean_phonetic(p: str | None) -> str | None:
    if not p:
        return None
    p = p.translate(PHON_FIX).strip()
    if not p:
        return None
    return p if p.startswith("/") else f"/{p}/"


def _clean_translations(raw: str | None) -> list[str]:
    if not raw:
        return []
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or (line.startswith("[") and "]" in line):
            continue
        line = re.sub(r"\s*,\s*", "，", line)
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) >= 2:
            out.append(line)
    return out[:4]


def _parse_pos(pos: str | None) -> list[str]:
    if not pos:
        return []
    items = []
    for part in pos.split("/"):
        if ":" not in part:
            continue
        tag, _, pct = part.partition(":")
        tag = tag.strip().lower()
        try:
            items.append((tag, int(pct)))
        except ValueError:
            continue
    items.sort(key=lambda x: -x[1])
    seen: list[str] = []
    for tag, _ in items:
        if tag in grading.POS_TAGS and tag not in seen:
            seen.append(tag)
    return seen


def _fetch_ecdict_entries(db_path: Path, tag: str, cancel: threading.Event | None = None) -> list[dict]:
    """按 ECDICT 标签取词：cet4 / cet6 / ky / zk / gk。分支 SQL 全为固定字面量。"""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        if tag == "cet4":
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange FROM stardict "
                "WHERE (' ' || tag || ' ') LIKE '% cet4 %'"
            )
        elif tag == "cet6":
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange FROM stardict "
                "WHERE (' ' || tag || ' ') LIKE '% cet6 %'"
            )
        elif tag == "ky":
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange FROM stardict "
                "WHERE (' ' || tag || ' ') LIKE '% ky %'"
            )
        elif tag == "gk":
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange FROM stardict "
                "WHERE (' ' || tag || ' ') LIKE '% gk %'"
            )
        else:
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange FROM stardict "
                "WHERE (' ' || tag || ' ') LIKE '% zk %'"
            )
        rows = []
        for i, r in enumerate(cur):
            if cancel is not None and (i % 5000 == 0) and cancel.is_set():
                raise JobCancelled()
            rows.append(dict(r))
    finally:
        conn.close()

    out: list[dict] = []
    for idx, row in enumerate(rows):
        if cancel is not None and (idx % 5000 == 0) and cancel.is_set():
            raise JobCancelled()
        head = (row["word"] or "").strip()
        if not head or len(head) < 2 or len(head) > 30:
            continue
        if not re.match(r"^[a-zA-Z][a-zA-Z'\-]*$", head):
            continue
        trans = _clean_translations(row["translation"])
        if not trans:
            continue
        pos = _parse_pos(row["pos"]) or grading.detect_pos_from_trans(trans)
        out.append({
            "headword": head,
            "trans": trans,
            "pos": pos,
            "ipa_uk": _clean_phonetic(row["phonetic"]),
            "ipa_us": None,
            "exchange": row["exchange"] or None,
            "freq_rank": row["frq"] or row["bnc"] or None,
            "tag": row["tag"] or "",
            "_basic": bool(re.search(r"\b(?:zk|gk)\b", row["tag"] or "")),
            "_derived": any(p.startswith("0:") for p in (row["exchange"] or "").split("/")),
        })
    return out


def _book(book_id: str, name: str, description: str, entries: list[dict],
          source: str, extra_meta: dict | None = None) -> dict:
    clean = []
    for e in entries:
        e = dict(e)
        e.pop("_basic", None)
        e.pop("_derived", None)
        clean.append(e)
    meta = {"from_ecdict": len(clean), "final": len(clean), "source": "ECDICT (MIT)"}
    if extra_meta:
        meta.update(extra_meta)
    return {
        "id": book_id, "name": name, "description": description,
        "source": source, "kind": "builtin", "entries": clean, "_meta": meta,
    }


def build_books_from_ecdict(db_path: Path, out_dir: Path, progress, cancel: threading.Event | None = None) -> list[dict]:
    """从 ECDICT 生成 6 本词本（结构与旧内置词本一致，来源仅 ECDICT）。"""
    out_dir.mkdir(parents=True, exist_ok=True)

    def check() -> None:
        if cancel is not None and cancel.is_set():
            raise JobCancelled()

    progress(5, "读取四级词汇…")
    cet4 = _fetch_ecdict_entries(db_path, "cet4", cancel)
    check()
    progress(20, "读取六级词汇…")
    cet6 = _fetch_ecdict_entries(db_path, "cet6", cancel)
    check()
    progress(40, "读取考研大纲词…")
    ky = _fetch_ecdict_entries(db_path, "ky", cancel)
    check()
    progress(60, "整理考研词本…")
    progress(70, "按大纲生成重点分段与熟词僻义…")

    def sort_entries(items: list[dict]) -> list[dict]:
        return sorted(items, key=lambda e: (
            e["freq_rank"] is None, e["freq_rank"] or 10 ** 9, e["headword"].lower()
        ))

    def dedupe(items: list[dict]) -> list[dict]:
        seen: dict[str, dict] = {}
        for e in items:
            key = _norm_word(e["headword"])
            if key not in seen or len(e["trans"]) > len(seen[key]["trans"]):
                seen[key] = e
        return list(seen.values())

    # 考研大纲：剔除初高中基础词与派生词（ECDICT MIT 自足，无第三方词表）
    ky_kept = [e for e in dedupe(ky) if not e["_basic"] and not e["_derived"]]
    ky_kept = sort_entries(ky_kept)
    for e in ky_kept:
        e["beyond_syllabus"] = bool(
            e["freq_rank"] is not None and e["freq_rank"] > 12000
        )

    eng1 = [e for e in ky_kept if e["freq_rank"] is not None and 1 <= e["freq_rank"] <= 5000]
    eng2 = [e for e in ky_kept if e["freq_rank"] is not None and 1500 <= e["freq_rank"] <= 9000]
    senses = sort_entries([
        e for e in ky_kept if len(e["trans"]) >= 2 and e["freq_rank"] and e["freq_rank"] <= 6000
    ])[:1200]

    books = [
        _book("cet4", "四级词汇", "CET-4 大纲词，按词频排序。", sort_entries(dedupe(cet4)),
              "ecdict", {"tag": "cet4"}),
        _book("cet6", "六级词汇", "CET-6 大纲词，按词频排序。", sort_entries(dedupe(cet6)),
              "ecdict", {"tag": "cet6"}),
        _book("kaoyan-5500", "考研大纲 5500",
              "考研英语大纲词汇（英一英二共用），按词频排序，已剔除基础词与派生词。",
              ky_kept, "ecdict", {"tag": "ky"}),
        _book("kaoyan-eng1", "英一重点（高频）", "大纲内词频前 5000 的高频词。",
              sort_entries(eng1), "ecdict"),
        _book("kaoyan-eng2", "英二重点（中频）", "大纲内中频段词汇。",
              sort_entries(eng2), "ecdict"),
        _book("kaoyan-senses", "考研熟词僻义", "高频多义词，专练第二、三义项。",
              senses, "ecdict"),
    ]
    for idx, book in enumerate(books):
        check()
        path = out_dir / f"{book['id']}.json"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        progress(70 + (idx + 1) * 4, f"已生成 {book['name']}（{len(book['entries'])} 词）")
    return books


# ---- 后台任务管理 ----

class _State:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.job_id = 0
        self.running = False
        # stopping=True 表示已请求取消、worker 线程尚未退出（此时不允许重新启动）
        self.stopping = False
        self.progress = 0.0
        self.message = ""
        self.status = "idle"       # idle | running | done | failed | cancelled
        self.error = ""
        self.books: list[dict] = []
        self.thread: threading.Thread | None = None


_state = _State()


def status() -> dict:
    with _state.lock:
        return {
            "running": _state.running,
            "progress": round(_state.progress, 1),
            "message": _state.message,
            "status": _state.status,
            "error": _state.error,
            "books": _state.books,
        }


def cancel() -> bool:
    """请求取消后台构建；立即把可见状态标为 cancelled（worker 会尽快退出）。"""
    with _state.lock:
        if not _state.running or _state.stopping:
            return False
        _state.cancel.set()
        _state.status = "cancelled"
        _state.message = "正在取消…"
        _state.running = False
        _state.stopping = True
    return True


def _set(progress: float | None = None, message: str | None = None,
         job_id: int | None = None) -> None:
    """更新进度/文案；传入 job_id 时只允许当前任务写入，避免旧 worker 覆盖新任务。"""
    with _state.lock:
        if job_id is not None and _state.job_id != job_id:
            return
        if progress is not None:
            _state.progress = max(0.0, min(100.0, progress))
        if message is not None:
            _state.message = message


def _worker(job_id: int | None = None) -> None:
    """后台线程入口：无论成功/失败/取消，退出时复位取消位与 stopping 标志。

    仅当仍是当前任务（job_id 一致）时才写状态，避免旧 worker 的收尾
    误清新启动任务的 running/cancel/status。
    """
    try:
        _worker_impl(job_id)
    finally:
        with _state.lock:
            if job_id is None:
                # 无 job_id（测试直接调用）：仅当没有活动任务时复位
                if not _state.running:
                    _state.cancel.clear()
                    _state.stopping = False
            elif _state.job_id == job_id:
                _state.cancel.clear()
                _state.stopping = False
                _state.running = False


def _worker_impl(job_id: int | None = None) -> None:
    def is_current() -> bool:
        return job_id is None or _state.job_id == job_id

    def progress(value: float | None = None, message: str | None = None) -> None:
        _set(value, message, job_id)

    def finish(status: str, message: str, error: str = "", books: list | None = None,
               progress: float | None = None) -> None:
        with _state.lock:
            if not is_current():
                return
            _state.status = status
            _state.message = message
            if error:
                _state.error = error
            if books is not None:
                _state.books = books
            if progress is not None:
                _state.progress = progress
            _state.running = False

    try:
        config.ensure_dirs()
        zip_path = config.ECDICT_DIR / "ecdict-sqlite-28.zip"
        db_path = config.ECDICT_DIR / "stardict.db"
        if not ecdict_ready():
            download_ecdict(zip_path, _state.cancel, progress)
            if _state.cancel.is_set():
                raise JobCancelled()
            db_path = extract_ecdict(zip_path, config.ECDICT_DIR, progress, _state.cancel)
        if _state.cancel.is_set():
            raise JobCancelled()
        books = build_books_from_ecdict(db_path, config.WORDBOOK_DIR, progress, _state.cancel)
        if _state.cancel.is_set():
            raise JobCancelled()
        progress(98, "导入词本到数据库…")
        loaded = []
        for book in books:
            if _state.cancel.is_set():
                raise JobCancelled()
            try:
                res = vocab.load_wordbook(book, overwrite=True, cancel=_state.cancel)
            except vocab.LoadCancelled as exc:
                raise JobCancelled() from exc
            loaded.append({"id": res["id"], "name": book["name"], "total": res["total"]})
        if _state.cancel.is_set():
            raise JobCancelled()
        # 成功导入后清理已解压的 zip 包（约 217MB），保留 stardict.db 供后续重建
        try:
            zip_path.unlink(missing_ok=True)
        except OSError:
            pass
        # 首次构建后如果还没有可用词本，自动把考研大纲设为当前词本
        cur = db.get_setting("active_wordbook", "")
        if cur not in {x["id"] for x in loaded} and any(x["id"] == "kaoyan-5500" for x in loaded):
            db.set_setting("active_wordbook", "kaoyan-5500")
        with _state.lock:
            cancelled = _state.cancel.is_set()
        if cancelled:
            finish("cancelled", "已取消")
        else:
            finish("done", f"已生成并导入 {len(loaded)} 本词本", books=loaded, progress=100.0)
    except JobCancelled:
        finish("cancelled", "已取消")
    except Exception as exc:
        with _state.lock:
            cancelled = _state.cancel.is_set()
        if cancelled:
            finish("cancelled", "已取消")
        else:
            finish("failed", "失败", error=str(exc)[:400])
    except BaseException:
        finish("failed", "失败", error="任务被中断")
        raise


def start_build(raise_if_running: bool = False) -> dict:
    """启动构建。若上一次取消的 worker 尚未退出，最多等待 3 秒让其释放后再启动。"""
    deadline = time.monotonic() + 3.0
    while True:
        with _state.lock:
            if _state.running:
                if raise_if_running:
                    raise BuildConflict("构建任务已在进行中")
                return status()
            if not _state.stopping:
                _state.running = True
                _state.stopping = False
                _state.status = "running"
                _state.progress = 0.0
                _state.error = ""
                _state.message = "准备下载 ECDICT…"
                _state.books = []
                _state.cancel.clear()
                _state.job_id += 1
                job_id = _state.job_id
                break
        if time.monotonic() >= deadline:
            if raise_if_running:
                raise BuildConflict("正在取消上一次构建，请稍候再试")
            return status()
        time.sleep(0.05)
    # 非 daemon：关闭应用时 stop_and_join（默认 9 秒）会取消并等待它收尾，避免写入中途被硬杀；
    # 连接与分块读取超时均为 2 秒，正常取消与关闭等待都远小于 9 秒。
    t = threading.Thread(target=_worker, args=(job_id,), name="ecdict-builder", daemon=False)
    with _state.lock:
        _state.thread = t
    t.start()
    return status()


def stop_and_join(timeout: float = 9.0) -> bool:
    """请求取消并等待 worker 退出（应用关闭时调用，避免后台线程被硬杀）。返回是否已退出。

    默认 9 秒与桌面端 uvicorn 关闭等待一致，覆盖下载/校验/解压等阶段的收尾时间。
    """
    cancel()
    t = _state.thread
    if t is None or not t.is_alive():
        return True
    t.join(timeout)
    return not t.is_alive()


_ready_cache: dict = {"path": "", "mtime": 0.0, "size": -1, "ok": False}


def ecdict_ready() -> bool:
    """轻量判断 ECDICT 是否可用：只做 stat 变化检测，完整校验结果按文件指纹缓存。"""
    path = config.ECDICT_DIR / "stardict.db"
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_size <= 100_000_000:
        return False
    key = str(path.resolve())
    if (_ready_cache["path"] == key and _ready_cache["size"] == st.st_size
            and _ready_cache["mtime"] == st.st_mtime):
        return bool(_ready_cache["ok"])
    ok = _sqlite_usable(path, deep=False)
    _ready_cache.update({"path": key, "size": st.st_size, "mtime": st.st_mtime, "ok": ok})
    return ok


def local_ref_available() -> list[str]:
    """开发机上已有的词本 JSON（仅供开发环境导入；打包版不内置）。"""
    out = []
    if config.WORDBOOK_DIR.exists():
        for p in sorted(config.WORDBOOK_DIR.glob("*.json")):
            out.append(p.stem)
    return out
