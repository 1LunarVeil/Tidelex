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


class LoadCancelled(RuntimeError):
    """词本入库过程中收到取消请求。"""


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
        # 删除该词本的卡片与作答记录，避免孤儿卡污染统计或重导后进度错乱
        conn.execute(
            """DELETE FROM reviews WHERE card_id IN (
                   SELECT id FROM cards WHERE wordbook_id = ?)""",
            (wordbook_id,),
        )
        conn.execute("DELETE FROM cards WHERE wordbook_id = ?", (wordbook_id,))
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


def _normalize_trans(value) -> list[str]:
    """释义归一化为字符串列表：接受字符串/列表/None，拒绝其它类型。"""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            if isinstance(item, (str, int, float)):
                text = str(item).strip()
                if text:
                    out.append(text[:500])
        return out[:8]
    raise ValueError("释义格式不正确：trans 必须是字符串或字符串数组")


def _normalize_pos(value, trans: list[str]) -> list[str]:
    if value is None:
        return grading.detect_pos_from_trans(trans)
    if isinstance(value, str):
        return [value.strip()[:20]] if value.strip() else grading.detect_pos_from_trans(trans)
    if isinstance(value, (list, tuple)):
        return [str(x).strip()[:20] for x in value if str(x).strip()][:12]
    return grading.detect_pos_from_trans(trans)


def _normalize_entry(e: dict, idx: int) -> dict | None:
    """逐字段校验词条；缺 headword 或 headword 不含 a-z 时返回 None（跳过）。"""
    if not isinstance(e, dict):
        raise ValueError(f"第 {idx + 1} 个词条格式不正确")
    head = e.get("headword")
    if not isinstance(head, str):
        raise ValueError(f"第 {idx + 1} 个词条缺少字符串 headword")
    head = head.strip()[:80]
    if not head:
        return None
    if not re.search(r"[a-zA-Z]", head):
        return None
    trans = _normalize_trans(e.get("trans"))
    pos = _normalize_pos(e.get("pos"), trans)
    freq = e.get("freq_rank")
    if freq is not None:
        try:
            freq = int(freq)
        except (TypeError, ValueError):
            freq = None
    ipa_uk = e.get("ipa_uk")
    ipa_us = e.get("ipa_us")
    exchange = e.get("exchange")
    tag = e.get("tag")
    return {
        "headword": head,
        "trans": trans,
        "pos": pos,
        "ipa_uk": str(ipa_uk)[:80] if isinstance(ipa_uk, str) and ipa_uk else None,
        "ipa_us": str(ipa_us)[:80] if isinstance(ipa_us, str) and ipa_us else None,
        "exchange": str(exchange)[:300] if isinstance(exchange, str) and exchange else None,
        "freq_rank": freq,
        "tag": str(tag)[:80] if isinstance(tag, str) else "",
    }


def load_wordbook(payload: dict, overwrite: bool = True, cancel=None) -> dict:
    """把一份词本 JSON 灌进数据库。

    替换语义：词本成员严格等于本次 payload（重新导入/重载/重建不会残留旧词条）。
    释义/音标/词形按词本隔离写入 wordbook_entries 覆盖列，不覆盖其他词本的同名词条。
    已存在的词不删除学习进度（cards 按 wordbook_id+word_id 保留）。
    批量写入使用 executemany；cancel（threading.Event）每批检查一次，取消时抛 LoadCancelled。
    """
    wb_id = payload["id"]
    entries = payload.get("entries") or []
    if not isinstance(entries, list):
        raise ValueError("entries 必须是词条数组")
    if not entries:
        raise ValueError("词本里没有词条")

    normalized: list[dict] = []
    seen_sw: set[str] = set()
    skipped = 0
    for idx, raw in enumerate(entries):
        item = _normalize_entry(raw, idx)
        if item is None:
            skipped += 1
            continue
        key = sw(item["headword"])
        if not key or key in seen_sw:
            skipped += 1
            continue
        seen_sw.add(key)
        normalized.append(item)
    if not normalized:
        raise ValueError("没有有效词条（headword 需包含英文字母）")

    def check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise LoadCancelled()

    now = db.utcnow()
    inserted = updated = 0
    batch_size = 500
    with db.get_db() as conn:
        sw_to_id = {
            r["sw"]: int(r["id"]) for r in conn.execute("SELECT id, sw FROM words").fetchall()
        }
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

        # 1) 新词批量插入；已有词按需补空字段（不覆盖其他词本的释义）
        new_words: list[tuple] = []
        update_words: list[tuple] = []
        for e in normalized:
            key = sw(e["headword"])
            existing_id = sw_to_id.get(key)
            if existing_id is not None:
                if overwrite:
                    update_words.append((
                        e["ipa_uk"] or "", e["ipa_us"] or "", e["exchange"] or "",
                        e["freq_rank"], e["tag"] or "", existing_id,
                    ))
                    updated += 1
            else:
                new_words.append((
                    e["headword"], key, e["ipa_uk"], e["ipa_us"],
                    json.dumps(e["trans"], ensure_ascii=False),
                    json.dumps(e["pos"], ensure_ascii=False),
                    e["exchange"], e["freq_rank"], e["tag"] or "",
                    1 if " " in e["headword"] else 0,
                ))
                inserted += 1

        for start in range(0, len(update_words), batch_size):
            check_cancel()
            conn.executemany(
                """UPDATE words SET
                       ipa_uk = COALESCE(NULLIF(ipa_uk, ''), ?),
                       ipa_us = COALESCE(NULLIF(ipa_us, ''), ?),
                       exchange = COALESCE(NULLIF(exchange, ''), ?),
                       freq_rank = COALESCE(freq_rank, ?),
                       tags = CASE WHEN tags = '' THEN ? ELSE tags END
                   WHERE id = ?""",
                update_words[start:start + batch_size],
            )
        for start in range(0, len(new_words), batch_size):
            check_cancel()
            conn.executemany(
                """INSERT INTO words(headword, sw, ipa_uk, ipa_us, trans_json, pos_json,
                                     exchange, freq_rank, tags, is_phrase)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                new_words[start:start + batch_size],
            )

        # 新插入的词需要拿回自增 id；再扫一次 sw 映射（比逐条 lastrowid 更省事且仍是固定 SQL）
        if new_words:
            sw_to_id = {
                r["sw"]: int(r["id"]) for r in conn.execute("SELECT id, sw FROM words").fetchall()
            }

        keep_ids: set[int] = set()
        entry_rows: list[tuple] = []
        for idx, e in enumerate(normalized):
            word_id = int(sw_to_id[sw(e["headword"])])
            keep_ids.add(word_id)
            entry_rows.append((
                wb_id, word_id, idx,
                json.dumps(e["trans"], ensure_ascii=False),
                json.dumps(e["pos"], ensure_ascii=False),
                e["ipa_uk"], e["ipa_us"], e["exchange"], e["tag"] or "",
            ))

        # 2) 替换语义：用 UPSERT 更新本次成员，再删掉本次不再存在的旧成员
        # （保留旧成员的 sense_rank 等未在 payload 中的列，不整表重建）
        for start in range(0, len(entry_rows), batch_size):
            check_cancel()
            conn.executemany(
                """INSERT INTO wordbook_entries(wordbook_id, word_id, seq,
                                                trans_json, pos_json, ipa_uk, ipa_us,
                                                exchange, tags)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(wordbook_id, word_id) DO UPDATE SET
                     seq = excluded.seq,
                     trans_json = excluded.trans_json,
                     pos_json = excluded.pos_json,
                     ipa_uk = excluded.ipa_uk,
                     ipa_us = excluded.ipa_us,
                     exchange = excluded.exchange,
                     tags = excluded.tags""",
                entry_rows[start:start + batch_size],
            )

        old_ids = [
            int(r["word_id"]) for r in conn.execute(
                "SELECT word_id FROM wordbook_entries WHERE wordbook_id = ?", (wb_id,)
            ).fetchall()
        ]
        removed = [(wb_id, wid) for wid in old_ids if wid not in keep_ids]
        if removed:
            check_cancel()
            conn.executemany(
                "DELETE FROM wordbook_entries WHERE wordbook_id = ? AND word_id = ?", removed
            )
            # 被移除的旧成员同时清理卡片（reviews 由外键级联删除），避免孤儿卡污染统计
            conn.executemany(
                "DELETE FROM cards WHERE wordbook_id = ? AND word_id = ?", removed
            )

        count = len(entry_rows)
        conn.execute("UPDATE wordbooks SET word_count = ? WHERE id = ?", (count, wb_id))

    return {"id": wb_id, "inserted": inserted, "updated": updated,
            "total": count, "skipped": skipped}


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


XLSX_MAX_TOTAL_BYTES = 200 * 1024 * 1024
XLSX_MAX_ROWS = 50_000
XLSX_MAX_ENTRIES = 20_000


def _check_xlsx_zip(data: bytes) -> None:
    """openpyxl 打开前检查压缩包规模，防 zip bomb / 超大工作表。"""
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            total = 0
            for info in zf.infolist():
                if info.is_dir():
                    continue
                total += max(0, int(info.file_size))
                if info.file_size > XLSX_MAX_TOTAL_BYTES or total > XLSX_MAX_TOTAL_BYTES:
                    raise ValueError("表格解压后体积过大，已拒绝导入")
    except zipfile.BadZipFile as exc:
        raise ValueError("表格文件损坏或不是有效的 xlsx") from exc


def parse_xlsx_bytes(data: bytes) -> list[dict]:
    from openpyxl import load_workbook

    _check_xlsx_zip(data)
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb.active
        out: list[dict] = []
        first = True
        has_header = False
        row_count = 0
        for row in ws.iter_rows(values_only=True):
            row_count += 1
            if row_count > XLSX_MAX_ROWS:
                raise ValueError(f"表格超过 {XLSX_MAX_ROWS} 行上限，已拒绝导入")
            if first:
                header = [str(c).strip().lower() if c is not None else "" for c in row]
                has_header = any(h in {"word", "headword", "单词"} for h in header)
                first = False
                if has_header:
                    continue
            if not row or row[0] is None:
                continue
            head = str(row[0]).strip()
            if not head or not WORD_RE.match(head):
                continue
            trans: list[str] = []
            if len(row) > 1 and row[1] is not None:
                trans = [t.strip() for t in re.split(r"[;；]", str(row[1])) if t.strip()]
            out.append({"headword": head, "trans": trans})
            if len(out) > XLSX_MAX_ENTRIES:
                raise ValueError(f"表格超过 {XLSX_MAX_ENTRIES} 个词条上限，已拒绝导入")
        return out
    finally:
        wb.close()


def detect_and_parse(filename: str, data: bytes) -> list[dict]:
    low = filename.lower()
    if low.endswith((".json",)):
        payload = json.loads(data.decode("utf-8-sig", errors="replace"))
        if isinstance(payload, dict) and "entries" in payload:
            entries = payload["entries"]
            if not isinstance(entries, list):
                raise ValueError("entries 必须是词条数组")
            if len(entries) > 20_000:
                raise ValueError("词条数量超过 20000 上限，请拆分后导入")
            out = []
            for idx, item in enumerate(entries):
                if not isinstance(item, dict):
                    raise ValueError(f"第 {idx + 1} 个词条格式不正确")
                head = item.get("headword")
                if not isinstance(head, str) or not head.strip():
                    raise ValueError(f"第 {idx + 1} 个词条缺少 headword")
                trans = item.get("trans")
                if isinstance(trans, str):
                    trans = [trans]
                if trans is not None and not isinstance(trans, list):
                    raise ValueError(f"第 {idx + 1} 个词条的 trans 必须是数组")
                out.append({**item, "headword": head.strip(), "trans": trans or []})
            return out
        if isinstance(payload, list):
            if len(payload) > 20_000:
                raise ValueError("词条数量超过 20000 上限，请拆分后导入")
            out = []
            for idx, item in enumerate(payload):
                if isinstance(item, str):
                    out.extend(parse_text(item))
                elif isinstance(item, dict):
                    head = item.get("headword") or item.get("name") or item.get("word")
                    if head is None:
                        continue
                    if not isinstance(head, str) or not head.strip():
                        raise ValueError(f"第 {idx + 1} 个词条缺少字符串 headword")
                    trans = item.get("trans") or item.get("translations") or []
                    if isinstance(trans, str):
                        trans = [trans]
                    if not isinstance(trans, list) or not all(isinstance(x, (str, int, float)) for x in trans):
                        raise ValueError(f"第 {idx + 1} 个词条的 trans 必须是字符串数组")
                    out.append({
                        "headword": head.strip(),
                        "trans": [str(x).strip() for x in trans if str(x).strip()][:8],
                        "ipa_uk": item.get("ipa_uk") or item.get("ukphone"),
                        "ipa_us": item.get("ipa_us") or item.get("usphone"),
                    })
                elif item is not None:
                    raise ValueError(f"第 {idx + 1} 个词条格式不正确")
            if len(out) > 20_000:
                raise ValueError("词条数量超过 20000 上限，请拆分后导入")
            return out
        raise ValueError("JSON 结构无法识别")
    if low.endswith(".xlsx") or low.endswith(".xlsm"):
        return parse_xlsx_bytes(data)
    if low.endswith(".csv"):
        entries = parse_csv_bytes(data)
    else:
        entries = parse_text(data.decode("utf-8-sig", errors="replace"))
    if len(entries) > 20_000:
        raise ValueError("词条数量超过 20000 上限，请拆分后导入")
    return entries


# ---------- 查询 ----------

def search_words(
    query: str = "",
    wordbook_id: str | None = None,
    state: str = "all",
    limit: int = 120,
    offset: int = 0,
) -> dict:
    """查词。state: all | new | learning | due | wrong。

    全部 SQL 为固定字面量；条件变化通过参数绑定（?）传入，不拼接任何外部输入。
    """
    like = f"%{query}%" if query else ""
    now = db.utcnow()
    state = state if state in {"all", "new", "learning", "due", "wrong"} else "all"
    with db.get_db() as conn:
        if wordbook_id:
            # 词本视图：使用 wordbook_entries 的覆盖列（各词本释义互不干扰）
            if state == "new":
                total = conn.execute(
                    """SELECT COUNT(DISTINCT w.id) AS n FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NULL
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)""",
                    (wordbook_id, query, like, like),
                ).fetchone()["n"]
                rows = conn.execute(
                    """SELECT DISTINCT w.id, w.headword,
                              COALESCE(e.trans_json, w.trans_json) AS trans_json,
                              COALESCE(e.pos_json, w.pos_json) AS pos_json,
                              COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                              COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                              COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                              w.freq_rank, c.id AS card_id, c.due, c.stability, c.reps,
                              (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) AS wrong_n
                       FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NULL
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)
                       ORDER BY w.freq_rank IS NULL, w.freq_rank, w.headword
                       LIMIT ? OFFSET ?""",
                    (wordbook_id, query, like, like, limit, offset),
                ).fetchall()
            elif state == "due":
                total = conn.execute(
                    """SELECT COUNT(DISTINCT w.id) AS n FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NOT NULL AND c.due <= ?
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)""",
                    (wordbook_id, now, query, like, like),
                ).fetchone()["n"]
                rows = conn.execute(
                    """SELECT DISTINCT w.id, w.headword,
                              COALESCE(e.trans_json, w.trans_json) AS trans_json,
                              COALESCE(e.pos_json, w.pos_json) AS pos_json,
                              COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                              COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                              COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                              w.freq_rank, c.id AS card_id, c.due, c.stability, c.reps,
                              (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) AS wrong_n
                       FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NOT NULL AND c.due <= ?
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)
                       ORDER BY w.freq_rank IS NULL, w.freq_rank, w.headword
                       LIMIT ? OFFSET ?""",
                    (wordbook_id, now, query, like, like, limit, offset),
                ).fetchall()
            elif state == "learning":
                total = conn.execute(
                    """SELECT COUNT(DISTINCT w.id) AS n FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NOT NULL
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)""",
                    (wordbook_id, query, like, like),
                ).fetchone()["n"]
                rows = conn.execute(
                    """SELECT DISTINCT w.id, w.headword,
                              COALESCE(e.trans_json, w.trans_json) AS trans_json,
                              COALESCE(e.pos_json, w.pos_json) AS pos_json,
                              COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                              COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                              COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                              w.freq_rank, c.id AS card_id, c.due, c.stability, c.reps,
                              (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) AS wrong_n
                       FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NOT NULL
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)
                       ORDER BY w.freq_rank IS NULL, w.freq_rank, w.headword
                       LIMIT ? OFFSET ?""",
                    (wordbook_id, query, like, like, limit, offset),
                ).fetchall()
            elif state == "wrong":
                total = conn.execute(
                    """SELECT COUNT(DISTINCT w.id) AS n FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NOT NULL
                         AND (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) > 0
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)""",
                    (wordbook_id, query, like, like),
                ).fetchone()["n"]
                rows = conn.execute(
                    """SELECT DISTINCT w.id, w.headword,
                              COALESCE(e.trans_json, w.trans_json) AS trans_json,
                              COALESCE(e.pos_json, w.pos_json) AS pos_json,
                              COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                              COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                              COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                              w.freq_rank, c.id AS card_id, c.due, c.stability, c.reps,
                              (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) AS wrong_n
                       FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ? AND c.id IS NOT NULL
                         AND (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) > 0
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)
                       ORDER BY w.freq_rank IS NULL, w.freq_rank, w.headword
                       LIMIT ? OFFSET ?""",
                    (wordbook_id, query, like, like, limit, offset),
                ).fetchall()
            else:
                total = conn.execute(
                    """SELECT COUNT(DISTINCT w.id) AS n FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       WHERE e.wordbook_id = ?
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)""",
                    (wordbook_id, query, like, like),
                ).fetchone()["n"]
                rows = conn.execute(
                    """SELECT DISTINCT w.id, w.headword,
                              COALESCE(e.trans_json, w.trans_json) AS trans_json,
                              COALESCE(e.pos_json, w.pos_json) AS pos_json,
                              COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                              COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                              COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                              w.freq_rank, c.id AS card_id, c.due, c.stability, c.reps,
                              (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) AS wrong_n
                       FROM words w
                       JOIN wordbook_entries e ON e.word_id = w.id
                       LEFT JOIN cards c ON c.word_id = w.id AND c.wordbook_id = e.wordbook_id
                       WHERE e.wordbook_id = ?
                         AND (? = '' OR w.headword LIKE ? OR COALESCE(e.trans_json, w.trans_json) LIKE ?)
                       ORDER BY w.freq_rank IS NULL, w.freq_rank, w.headword
                       LIMIT ? OFFSET ?""",
                    (wordbook_id, query, like, like, limit, offset),
                ).fetchall()
        else:
            # 全局查词（不限定词本）
            total = conn.execute(
                """SELECT COUNT(DISTINCT w.id) AS n FROM words w
                   WHERE (? = '' OR w.headword LIKE ? OR w.trans_json LIKE ?)""",
                (query, like, like),
            ).fetchone()["n"]
            rows = conn.execute(
                """SELECT DISTINCT w.*, NULL AS card_id, NULL AS due, NULL AS stability,
                          NULL AS reps, 0 AS wrong_n
                   FROM words w
                   WHERE (? = '' OR w.headword LIKE ? OR w.trans_json LIKE ?)
                   ORDER BY w.freq_rank IS NULL, w.freq_rank, w.headword
                   LIMIT ? OFFSET ?""",
                (query, like, like, limit, offset),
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


def get_word(word_id: int, wordbook_id: str | None = None) -> dict | None:
    """查词条详情；传入 wordbook_id 时优先返回该词本的释义/音标覆盖。"""
    with db.get_db() as conn:
        if wordbook_id:
            r = conn.execute(
                """SELECT w.id, w.headword,
                          COALESCE(e.trans_json, w.trans_json) AS trans_json,
                          COALESCE(e.pos_json, w.pos_json) AS pos_json,
                          COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                          COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                          COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                          w.freq_rank, w.def_en, w.tags,
                          (SELECT c.id FROM cards c WHERE c.wordbook_id = e.wordbook_id
                           AND c.word_id = e.word_id) AS card_id,
                          (SELECT c.due FROM cards c WHERE c.wordbook_id = e.wordbook_id
                           AND c.word_id = e.word_id) AS due,
                          (SELECT c.stability FROM cards c WHERE c.wordbook_id = e.wordbook_id
                           AND c.word_id = e.word_id) AS stability,
                          (SELECT c.reps FROM cards c WHERE c.wordbook_id = e.wordbook_id
                           AND c.word_id = e.word_id) AS reps
                   FROM wordbook_entries e
                   JOIN words w ON w.id = e.word_id
                   WHERE e.word_id = ? AND e.wordbook_id = ?""",
                (word_id, wordbook_id),
            ).fetchone()
        else:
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


def lookup(query: str, limit: int = 20, wordbook_id: str | None = None) -> list[dict]:
    """查词；传入 wordbook_id 时优先返回该词本的释义覆盖。"""
    q = (query or "").strip()
    if not q:
        return []
    key = sw(q)
    with db.get_db() as conn:
        if wordbook_id:
            rows = conn.execute(
                """SELECT w.id, w.headword,
                          COALESCE(e.trans_json, w.trans_json) AS trans_json,
                          COALESCE(e.pos_json, w.pos_json) AS pos_json,
                          COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                          COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                          COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                          w.freq_rank, NULL AS card_id, NULL AS due, NULL AS stability,
                          NULL AS reps, 0 AS wrong_n
                   FROM wordbook_entries e JOIN words w ON w.id = e.word_id
                   WHERE e.wordbook_id = ?
                     AND (w.sw = ? OR w.headword LIKE ? OR w.sw LIKE ?)
                   ORDER BY (w.sw = ?) DESC, w.freq_rank IS NULL, w.freq_rank LIMIT ?""",
                (wordbook_id, key, f"{q}%", f"{key}%", key, limit),
            ).fetchall()
        else:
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
            """SELECT w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      COALESCE(e.pos_json, w.pos_json) AS pos_json,
                      COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                      COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                      COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                      w.freq_rank,
                      COALESCE(e.tags, w.tags) AS tags
               FROM wordbook_entries e JOIN words w ON w.id = e.word_id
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
        if payload.get("kind") == "builtin":
            out.add(str(payload.get("id") or p.stem))
    return out
