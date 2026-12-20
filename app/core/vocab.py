"""词库：导入词本、搜索、查词、覆盖释义。

词本统一落成 JSON（data/wordbooks/<id>.json）：
    {"id","name","description","source","entries":[{"headword","trans":[...],"pos":[...],
      "ipa_uk","ipa_us","exchange","freq_rank","tag"}]}
构建脚本和用户导入都产出这个格式，再由 load_wordbook 灌进 SQLite。
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from . import config, db, grading

WORD_RE = re.compile(r"^[a-zA-Z][a-zA-Z'\- ]*$")


def sw(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def list_wordbooks() -> list[dict]:
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT w.*, (SELECT COUNT(*) FROM wordbook_entries e
                            WHERE e.wordbook_id = w.id) AS real_count
               FROM wordbooks w ORDER BY w.kind DESC, w.name"""
        ).fetchall()
    return [dict(r) for r in rows]


def get_wordbook(wordbook_id: str) -> dict | None:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM wordbooks WHERE id = ?", (wordbook_id,)).fetchone()
    return dict(row) if row else None


def delete_wordbook(wordbook_id: str) -> dict:
    """删除本地词本（内置/在线/导入均可）。

    删除后该词本不再出现在本地列表；如果它对应在线目录中的词本，
    在线词本区会重新出现下载入口。词条本身保留在 words 表，重复导入不丢历史卡片。
    """
    wb = get_wordbook(wordbook_id)
    if not wb:
        raise KeyError("词本不存在")
    with db.get_db() as conn:
        conn.execute("DELETE FROM wordbooks WHERE id = ?", (wordbook_id,))
    # ECDICT 构建模板保留在磁盘上，方便用户以后重新构建/导入；在线与用户导入的副本删除
    if wb.get("kind") != "builtin":
        p = _safe_wordbook_path(wordbook_id)
        if p is not None and p.exists():
            p.unlink()
    if valid_wordbook_id(wordbook_id):
        online_file = config.WORDBOOK_DIR / "online" / f"{wordbook_id}.json"
        try:
            online_file.resolve().relative_to((config.WORDBOOK_DIR / "online").resolve())
            if online_file.exists():
                online_file.unlink()
        except OSError:
            pass
    active = db.get_setting("active_wordbook", "")
    if active == wordbook_id:
        remaining = list_wordbooks()
        db.set_setting("active_wordbook", remaining[0]["id"] if remaining else "")
    return {"deleted": wordbook_id, "active_wordbook": db.get_setting("active_wordbook", "")}


def load_wordbook(payload: dict, overwrite: bool = True) -> dict:
    """把一份词本 JSON 灌进数据库。

    已存在的词会更新释义（用户自己的词表优先），不删除学习进度。
    """
    wb_id = payload["id"]
    entries = payload.get("entries") or []
    if not entries:
        raise ValueError("词本里没有词条")

    now = db.utcnow()
    inserted = updated = 0
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO wordbooks(id, name, description, kind, word_count, created_at, source)
               VALUES (?, ?, ?, ?, 0, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 name = excluded.name,
                 description = excluded.description,
                 kind = excluded.kind,
                 source = excluded.source""",
            (
                wb_id,
                payload.get("name") or wb_id,
                payload.get("description", ""),
                payload.get("kind", "imported"),
                now,
                payload.get("source", "user"),
            ),
        )

        for idx, e in enumerate(entries):
            head = (e.get("headword") or "").strip()
            if not head:
                continue
            trans = e.get("trans") or []
            pos = e.get("pos") or grading.detect_pos_from_trans(trans)
            key = sw(head)
            row = conn.execute("SELECT id FROM words WHERE sw = ?", (key,)).fetchone()
            if row:
                word_id = row["id"]
                if overwrite:
                    conn.execute(
                        """UPDATE words SET trans_json = ?, pos_json = ?,
                               ipa_uk = COALESCE(NULLIF(?, ''), ipa_uk),
                               ipa_us = COALESCE(NULLIF(?, ''), ipa_us),
                               exchange = COALESCE(NULLIF(?, ''), exchange),
                               freq_rank = COALESCE(?, freq_rank),
                               tags = CASE WHEN ? != '' THEN ? ELSE tags END
                           WHERE id = ?""",
                        (
                            json.dumps(trans, ensure_ascii=False),
                            json.dumps(pos, ensure_ascii=False),
                            e.get("ipa_uk") or "",
                            e.get("ipa_us") or "",
                            e.get("exchange") or "",
                            e.get("freq_rank"),
                            e.get("tag") or "",
                            e.get("tag") or "",
                            word_id,
                        ),
                    )
                    updated += 1
            else:
                cur = conn.execute(
                    """INSERT INTO words(headword, sw, ipa_uk, ipa_us, trans_json, pos_json,
                                         exchange, freq_rank, tags, is_phrase)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        head, key,
                        e.get("ipa_uk"), e.get("ipa_us"),
                        json.dumps(trans, ensure_ascii=False),
                        json.dumps(pos, ensure_ascii=False),
                        e.get("exchange"),
                        e.get("freq_rank"),
                        e.get("tag", ""),
                        1 if " " in head.strip() else 0,
                    ),
                )
                word_id = int(cur.lastrowid)
                inserted += 1

            conn.execute(
                """INSERT INTO wordbook_entries(wordbook_id, word_id, seq)
                   VALUES (?, ?, ?) ON CONFLICT DO NOTHING""",
                (wb_id, word_id, idx),
            )

        count = conn.execute(
            "SELECT COUNT(*) AS n FROM wordbook_entries WHERE wordbook_id = ?", (wb_id,)
        ).fetchone()["n"]
        conn.execute("UPDATE wordbooks SET word_count = ? WHERE id = ?", (count, wb_id))

    return {"id": wb_id, "inserted": inserted, "updated": updated, "total": count}


# ---------- 导入：文本 / CSV / JSON ----------

def parse_text(text: str) -> list[dict]:
    """解析粘贴的多行文本。

    每行 `word|释义` 或 `word<TAB>释义`；也接受 `word 释义`（首个空格切分）。
    """
    out: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            head, _, rest = line.partition("|")
        elif "\t" in line:
            head, _, rest = line.partition("\t")
        else:
            m = re.match(r"^(\S+)\s+(.+)$", line)
            if not m:
                continue
            head, rest = m.group(1), m.group(2)
        head, rest = head.strip(), rest.strip()
        if not head or not rest:
            continue
        trans = [t.strip() for t in re.split(r"[;；]", rest) if t.strip()]
        out.append({"headword": head, "trans": trans})
    return out


def parse_csv_bytes(data: bytes) -> list[dict]:
    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return []
    header = [h.strip().lower() for h in rows[0]]
    has_header = any(h in {"word", "headword", "单词"} for h in header)
    body = rows[1:] if has_header else rows
    if has_header:
        wi = next(i for i, h in enumerate(header) if h in {"word", "headword", "单词"})
        ti = next((i for i, h in enumerate(header)
                   if h in {"trans", "translation", "meaning", "释义", "中文"}), None)
        pi = next((i for i, h in enumerate(header)
                   if h in {"pos", "phonetic", "phonetics", "音标"}), None)
    else:
        wi, ti, pi = 0, 1, None
    out = []
    for r in body:
        if len(r) <= wi:
            continue
        head = r[wi].strip()
        if not head or not WORD_RE.match(head):
            continue
        trans = []
        if ti is not None and len(r) > ti:
            trans = [t.strip() for t in re.split(r"[;；]", r[ti]) if t.strip()]
        entry = {"headword": head, "trans": trans}
        if pi is not None and len(r) > pi:
            entry["ipa_uk"] = r[pi].strip()
        out.append(entry)
    return out


def parse_xlsx_bytes(data: bytes) -> list[dict]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows:
        return []
    header = [str(c).strip().lower() if c is not None else "" for c in rows[0]]
    has_header = any(h in {"word", "headword", "单词"} for h in header)
    body = rows[1:] if has_header else rows
    out = []
    for r in body:
        if not r or r[0] is None:
            continue
        head = str(r[0]).strip()
        if not head or not WORD_RE.match(head):
            continue
        trans: list[str] = []
        if len(r) > 1 and r[1] is not None:
            trans = [t.strip() for t in re.split(r"[;；]", str(r[1])) if t.strip()]
        out.append({"headword": head, "trans": trans})
    return out


def detect_and_parse(filename: str, data: bytes) -> list[dict]:
    low = filename.lower()
    if low.endswith((".json",)):
        payload = json.loads(data.decode("utf-8-sig", errors="replace"))
        if isinstance(payload, dict) and "entries" in payload:
            return payload["entries"]
        if isinstance(payload, list):
            out = []
            for item in payload:
                if isinstance(item, str):
                    out.extend(parse_text(item))
                elif isinstance(item, dict):
                    head = item.get("headword") or item.get("name") or item.get("word")
                    if not head:
                        continue
                    trans = item.get("trans") or item.get("translations") or []
                    if isinstance(trans, str):
                        trans = [trans]
                    out.append({
                        "headword": head,
                        "trans": trans,
                        "ipa_uk": item.get("ipa_uk") or item.get("ukphone"),
                        "ipa_us": item.get("ipa_us") or item.get("usphone"),
                    })
            return out
        raise ValueError("JSON 结构无法识别")
    if low.endswith(".xlsx") or low.endswith(".xlsm"):
        return parse_xlsx_bytes(data)
    if low.endswith(".csv"):
        return parse_csv_bytes(data)
    return parse_text(data.decode("utf-8-sig", errors="replace"))


# ---------- 查询 ----------

def search_words(
    query: str = "",
    wordbook_id: str | None = None,
    state: str = "all",
    limit: int = 120,
    offset: int = 0,
) -> dict:
    """查词。state: all | new | learning | due | wrong。"""
    params: list = []
    where = ["1=1"]
    if wordbook_id:
        where.append("e.wordbook_id = ?")
        params.append(wordbook_id)
    if query:
        where.append("(w.headword LIKE ? OR w.trans_json LIKE ?)")
        like = f"%{query}%"
        params.extend([like, like])
    if state == "new":
        where.append("c.id IS NULL")
    elif state == "due":
        where.append("c.id IS NOT NULL AND c.due <= ?")
        params.append(db.utcnow())
    elif state == "learning":
        where.append("c.id IS NOT NULL")
    elif state == "wrong":
        where.append("""(SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.rating = 1) > 0""")

    base = f"""
        FROM words w
        { 'JOIN wordbook_entries e ON e.word_id = w.id' if wordbook_id else '' }
        LEFT JOIN cards c ON c.word_id = w.id
             { 'AND c.wordbook_id = e.wordbook_id' if wordbook_id else '' }
        WHERE {' AND '.join(where)}
    """
    with db.get_db() as conn:
        total = conn.execute(f"SELECT COUNT(DISTINCT w.id) AS n {base}", params).fetchone()["n"]
        rows = conn.execute(
            f"""SELECT DISTINCT w.*, c.id AS card_id, c.due, c.stability, c.reps,
                       (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.rating = 1) AS wrong_n
                {base}
                ORDER BY w.freq_rank IS NULL, w.freq_rank, w.headword
                LIMIT ? OFFSET ?""",
            params + [limit, offset],
        ).fetchall()
    return {"total": total, "items": [_word_row_to_dict(r) for r in rows]}


def _word_row_to_dict(r) -> dict:
    keys = r.keys()
    return {
        "id": r["id"],
        "headword": r["headword"],
        "trans": json.loads(r["trans_json"] or "[]"),
        "pos": json.loads(r["pos_json"] or "[]"),
        "ipa_uk": r["ipa_uk"],
        "ipa_us": r["ipa_us"],
        "exchange": r["exchange"],
        "freq_rank": r["freq_rank"],
        "card_id": r["card_id"] if "card_id" in keys else None,
        "due": r["due"] if "due" in keys else None,
        "stability": r["stability"] if "stability" in keys else None,
        "reps": r["reps"] if "reps" in keys else None,
        "wrong_n": r["wrong_n"] if "wrong_n" in keys else 0,
    }


def get_word(word_id: int) -> dict | None:
    with db.get_db() as conn:
        r = conn.execute("SELECT * FROM words WHERE id = ?", (word_id,)).fetchone()
        if not r:
            return None
        rel = conn.execute(
            """SELECT w2.headword, w2.sw FROM words w2
               WHERE w2.id != ? AND (w2.headword LIKE ? OR w2.trans_json LIKE ?)
               ORDER BY w2.freq_rank IS NULL, w2.freq_rank LIMIT 6""",
            (word_id, f"{r['headword'][:4]}%", f"%{r['headword']}%"),
        ).fetchall()
    d = _word_row_to_dict(r)
    d["related"] = [dict(x) for x in rel]
    return d


def lookup(query: str, limit: int = 20) -> list[dict]:
    """全局查词（不限词本），用于侧边查词框。"""
    q = (query or "").strip()
    if not q:
        return []
    key = sw(q)
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT * FROM words
               WHERE sw = ? OR headword LIKE ? OR sw LIKE ?
               ORDER BY (sw = ?) DESC, freq_rank IS NULL, freq_rank LIMIT ?""",
            (key, f"{q}%", f"{key}%", key, limit),
        ).fetchall()
    return [_word_row_to_dict(r) for r in rows]


def export_wordbook_payload(wordbook_id: str) -> dict:
    wb = get_wordbook(wordbook_id)
    if not wb:
        raise KeyError("词本不存在")
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT w.* FROM wordbook_entries e JOIN words w ON w.id = e.word_id
               WHERE e.wordbook_id = ? ORDER BY e.seq""",
            (wordbook_id,),
        ).fetchall()
    return {
        "id": wb["id"],
        "name": wb["name"],
        "description": wb["description"],
        "source": wb["source"],
        "kind": wb["kind"],
        "entries": [
            {
                "headword": r["headword"],
                "trans": json.loads(r["trans_json"] or "[]"),
                "pos": json.loads(r["pos_json"] or "[]"),
                "ipa_uk": r["ipa_uk"],
                "ipa_us": r["ipa_us"],
                "exchange": r["exchange"],
                "freq_rank": r["freq_rank"],
                "tag": r["tags"],
            }
            for r in rows
        ],
    }


_WORD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5",
                 "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4",
                 "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"}


def valid_wordbook_id(wordbook_id: str) -> bool:
    """词本 id 只允许字母数字下划线连字符，拒绝空、保留设备名与过长值。"""
    wid = (wordbook_id or "").strip()
    if not wid or not _WORD_ID_RE.match(wid):
        return False
    return wid.upper() not in _WIN_RESERVED


def _safe_wordbook_path(wordbook_id: str) -> Path | None:
    """把词本 id 映射到 WORDBOOK_DIR 内的路径；非法或越界返回 None。"""
    if not valid_wordbook_id(wordbook_id):
        return None
    base = config.WORDBOOK_DIR.resolve()
    candidate = (config.WORDBOOK_DIR / f"{wordbook_id}.json").resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate


def save_payload_file(payload: dict, subdir: str = "") -> Path:
    """原子写入词本 JSON（先写临时文件再替换），失败不留半截文件。"""
    wb_dir = config.WORDBOOK_DIR
    if subdir:
        if subdir != "online":
            raise ValueError("非法词本目录")
        wb_dir = wb_dir / subdir
    wb_dir.mkdir(parents=True, exist_ok=True)
    raw_id = str(payload.get("id") or "wordbook")
    if not valid_wordbook_id(raw_id):
        raise ValueError("词本 id 只能包含字母、数字、下划线与连字符（1-64 字符）")
    p = wb_dir / f"{raw_id}.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return p


def reserved_builtin_ids() -> set[str]:
    """WORDBOOK_DIR 中 ECDICT 构建的内置词本 id（不允许普通导入覆盖）。"""
    out: set[str] = set()
    wb_dir = config.WORDBOOK_DIR
    if not wb_dir.exists():
        return out
    for p in wb_dir.glob("*.json"):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            out.add(p.stem)
            continue
        if payload.get("kind") != "online":
            out.add(str(payload.get("id") or p.stem))
    return out
