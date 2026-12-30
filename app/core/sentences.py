"""句子库：从真题文本切出可练的长难句，管理练习记录。

为什么单独一层：单词和整篇之间缺一块。真题里真正卡住阅读的是长难句，
而长难句的难点往往不在生词，在结构（嵌套从句、后置定语、插入语）。
所以这里的目标是：**把长句单独拎出来反复练，直到结构一眼看穿**。

切句策略刻意保守：宁可漏，不要切错。英语长句里逗号、分号、冒号都可能是
从句分隔，按标点硬切会把一句话切碎，反而更难练。
"""
from __future__ import annotations

import json
import re

from . import db

# 内置自编示例句库：帮助首次使用的人立刻有句子可练（非真题原文，避免版权问题）。
# 用户仍可粘贴真题阅读/翻译原文，或从「翻译」页存入句库。
SAMPLE_SENTENCES: list[dict] = [
    {
        "en": "The assumption that technological progress will automatically improve the quality of education overlooks the fact that teachers, not devices, determine how effectively knowledge is conveyed.",
        "zh": "认为技术进步会自动提升教育质量的假设忽略了一个事实：决定知识传授效果的，是教师而不是设备。",
        "source": "示例句库",
    },
    {
        "en": "Although the report acknowledges the urgency of the problem, it offers few practical solutions that can be implemented within the limited budget available to local governments.",
        "zh": "尽管报告承认问题的紧迫性，但它几乎没有提出能在地方政府有限预算内实施的可行方案。",
        "source": "示例句库",
    },
    {
        "en": "What makes the debate so difficult is that both sides rely on evidence that, while statistically valid, says little about the everyday experiences of ordinary people.",
        "zh": "这场争论之所以如此困难，是因为双方所依赖的证据虽然在统计上成立，却几乎无法说明普通人的日常经历。",
        "source": "示例句库",
    },
    {
        "en": "The more carefully we examine the historical record, the harder it becomes to maintain the view that economic growth alone is sufficient to reduce social inequality.",
        "zh": "我们越仔细地考察历史记录，就越难坚持这样一种观点：仅靠经济增长就足以减少社会不平等。",
        "source": "示例句库",
    },
    {
        "en": "Tourism, which for decades was regarded as a harmless source of revenue, has begun to attract criticism from residents who feel that their communities are being transformed beyond recognition.",
        "zh": "旅游业几十年来一直被视为无害的收入来源，如今却开始受到居民的批评，他们觉得自己的社区正被改造得面目全非。",
        "source": "示例句库",
    },
    {
        "en": "It is not until we compare the two proposals side by side that we realize how fundamentally they differ in their assumptions about human motivation.",
        "zh": "直到我们把两项提案并排比较，才意识到它们在关于人类动机的假设上有多么根本的差异。",
        "source": "示例句库",
    },
    {
        "en": "Faced with a rapidly aging population, many governments are experimenting with policies that would have seemed politically impossible only a generation ago.",
        "zh": "面对迅速老龄化的人口，许多政府正在尝试一些仅在一代人之前看来在政治上不可能的政策。",
        "source": "示例句库",
    },
    {
        "en": "The fact that a solution works in one country does not mean that it can be transplanted to another without adapting it to local conditions and cultural expectations.",
        "zh": "一种方案在一个国家行之有效，并不意味着它可以不经调整地移植到另一个国家，而不顾当地条件和文化期待。",
        "source": "示例句库",
    },
    {
        "en": "While it is tempting to blame social media for the decline in face-to-face communication, such an explanation ignores the deeper changes in the way people work and live.",
        "zh": "虽然把面对面交流的减少归咎于社交媒体很有诱惑力，但这种解释忽略了人们工作和生活方式更深层的变化。",
        "source": "示例句库",
    },
    {
        "en": "Scientists who study the long-term effects of sleep deprivation warn that the consequences are far more serious than most people, especially young professionals, are willing to admit.",
        "zh": "研究长期睡眠不足影响的科学家警告说，其后果远比大多数人——尤其是年轻职场人士——愿意承认的要严重。",
        "source": "示例句库",
    },
]


# 句末：句号/问号/叹号 + 可选引号右括号，后面接空白和大写或结尾
SENT_END = re.compile(r'(?<=[.!?])["\')\]]?\s+(?=[A-Z"\'(\[])')
# 缩写里的句点不当句末（Mr. / e.g. / U.S. / et al.）
ABBREV = re.compile(
    r"\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|cf|al|Fig|No|Vol|pp|Inc|Ltd|Co)\.\s*$",
    re.I,
)
# 句号后面这些词开头，说明前一句还没完（"Dr. Smith"、"U.S. Government"）
CONTINUATION = re.compile(
    r"^(?:[a-z]|[A-Z][a-z]{0,3}\b)"  # 小写开头，或很短的专名片段
)


def split_sentences(text: str) -> list[str]:
    """把一段英文切成句子。

    先按行拆，再按句末正则切，然后把"看起来断了但其实没断"的片段拼回去：
    - 以缩写结尾（Dr. / et al. / U.S.）
    - 下一片段以小写开头（说明前面是逗号误判或从句中断）
    """
    text = (text or "").strip()
    if not text:
        return []

    out: list[str] = []
    for line in re.split(r"\n+", text):
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        buf = ""
        for part in SENT_END.split(line):
            part = part.strip()
            if not part:
                continue
            if not buf:
                buf = part
                continue

            # 上一段以缩写结尾 -> 一定没断
            if ABBREV.search(buf):
                buf = f"{buf} {part}"
                continue
            # 新片段以小写开头 -> 上句没说完
            if part[0].islower():
                buf = f"{buf} {part}"
                continue
            # 上一段太短（<4 词）说明可能被误切，拼回去
            if len(buf.split()) < 4:
                buf = f"{buf} {part}"
                continue

            out.append(buf)
            buf = part

        if buf:
            out.append(buf)

    return [s for s in (_clean(s) for s in out) if s and len(s) >= 8]


def _clean(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^[\-\u2022\d]+[.)]\s*", "", s)   # 去掉行首编号 "1." "• "
    return s


def word_count(s: str) -> int:
    return len(re.findall(r"[A-Za-z][A-Za-z'\-]*", s or ""))


# 长难句的结构信号：出现越多越可能难
HARD_MARKERS = (
    " which ", " that ", " who ", " whom ", " whose ", " where ", " when ",
    " while ", " whereas ", " although ", " though ", " unless ", " whether ",
    " because ", " since ", " as if ", " in that ", " so that ", " such that ",
    " not only ", " rather than ", " as well as ", " in spite of ",
    " by which ", " to which ", " of which ", " for which ",
    " it is ", " there is ", " there are ", " what ", " whatever ",
)


def estimate_level(en: str) -> str:
    """按词数和从句信号估难度。只是排序用的粗分，不追求准确。"""
    wc = word_count(en)
    sig = sum(1 for m in HARD_MARKERS if m in f" {en.lower()} ")
    commas = en.count(",") + en.count(";") + en.count("—")

    score = 0
    if wc >= 20:
        score += 1
    if wc >= 30:
        score += 1
    if wc >= 45:
        score += 1
    score += min(sig, 3)
    if commas >= 3:
        score += 1

    if score >= 5:
        return "hard"
    if score >= 2:
        return "mid"
    return "easy"


def add_sentences(
    items: list[dict],
    source: str = "",
    min_words: int = 0,
    max_words: int = 0,
) -> dict:
    """批量入库。按英文原文去重，已存在的只补齐缺失的译文/来源。

    返回统计，方便导入后立刻告诉用户"收了多少句、跳过多少句"。
    """
    inserted = skipped = updated = 0
    with db.get_db() as conn:
        for item in items:
            en = _clean(item.get("en") or "")
            if not en or len(en) < 12:
                continue
            wc = word_count(en)
            if min_words and wc < min_words:
                skipped += 1
                continue
            if max_words and wc > max_words:
                skipped += 1
                continue

            row = conn.execute(
                "SELECT id, zh FROM sentences WHERE en = ? LIMIT 1", (en,)
            ).fetchone()
            if row:
                # 已有这句：只补空字段，不覆盖你手工改过的译文
                if item.get("zh") and not row["zh"]:
                    conn.execute(
                        "UPDATE sentences SET zh = ?, zh_engine = ? WHERE id = ?",
                        (item["zh"].strip(), item.get("zh_engine", "manual"), row["id"]),
                    )
                    updated += 1
                else:
                    skipped += 1
                continue

            conn.execute(
                """INSERT INTO sentences(en, zh, source, level, notes, created_at,
                                          word_count, zh_engine)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    en,
                    (item.get("zh") or "").strip() or None,
                    (item.get("source") or source or "")[:120],
                    item.get("level") or estimate_level(en),
                    item.get("notes"),
                    db.utcnow(),
                    wc,
                    item.get("zh_engine", "manual" if item.get("zh") else ""),
                ),
            )
            inserted += 1

    return {"inserted": inserted, "updated": updated, "skipped": skipped}


def list_sentences(
    source: str = "",
    level: str = "",
    state: str = "all",
    limit: int = 50,
    offset: int = 0,
    order: str = "new",
) -> dict:
    """list 语句按 branch 写死，不做 SQL 拼接。"""
    limit = max(1, min(int(limit), 200))
    with db.get_db() as conn:
        if source and level:
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM sentences WHERE source = ? AND level = ?",
                (source, level),
            ).fetchone()["n"]
            rows = conn.execute(
                """SELECT * FROM sentences WHERE source = ? AND level = ?
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                (source, level, limit, offset),
            ).fetchall()
        elif source:
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM sentences WHERE source = ?", (source,)
            ).fetchone()["n"]
            rows = conn.execute(
                "SELECT * FROM sentences WHERE source = ? ORDER BY id DESC LIMIT ? OFFSET ?",
                (source, limit, offset),
            ).fetchall()
        elif level:
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM sentences WHERE level = ?", (level,)
            ).fetchone()["n"]
            rows = conn.execute(
                "SELECT * FROM sentences WHERE level = ? ORDER BY id DESC LIMIT ? OFFSET ?",
                (level, limit, offset),
            ).fetchall()
        elif state == "untranslated":
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM sentences WHERE zh IS NULL OR zh = ''"
            ).fetchone()["n"]
            rows = conn.execute(
                """SELECT * FROM sentences WHERE zh IS NULL OR zh = ''
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
        elif state == "unpracticed":
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM sentences WHERE practice_count = 0"
            ).fetchone()["n"]
            rows = conn.execute(
                """SELECT * FROM sentences WHERE practice_count = 0
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
        elif state == "favorite":
            total = conn.execute(
                "SELECT COUNT(*) AS n FROM sentences WHERE favorite = 1"
            ).fetchone()["n"]
            rows = conn.execute(
                """SELECT * FROM sentences WHERE favorite = 1
                   ORDER BY id DESC LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
        else:
            total = conn.execute("SELECT COUNT(*) AS n FROM sentences").fetchone()["n"]
            if order == "weak":
                rows = conn.execute(
                    """SELECT * FROM sentences
                       ORDER BY (best_score IS NULL) DESC, best_score ASC, practice_count DESC
                       LIMIT ? OFFSET ?""",
                    (limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM sentences ORDER BY id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()

    return {"total": total, "items": [_row(r) for r in rows]}


def _row(r) -> dict:
    return {
        "id": r["id"],
        "en": r["en"],
        "zh": r["zh"],
        "source": r["source"],
        "level": r["level"],
        "notes": r["notes"],
        "word_count": r["word_count"],
        "practice_count": r["practice_count"],
        "best_score": r["best_score"],
        "last_practiced": r["last_practiced"],
        "zh_engine": r["zh_engine"],
        "favorite": r["favorite"] if "favorite" in r.keys() else 0,
    }


def get_sentence(sentence_id: int) -> dict | None:
    with db.get_db() as conn:
        r = conn.execute("SELECT * FROM sentences WHERE id = ?", (sentence_id,)).fetchone()
    return _row(r) if r else None


def delete_sentences(ids: list[int]) -> int:
    """逐条按主键删除（固定 SQL，不拼接 IN 占位符）。"""
    if not ids:
        return 0
    removed = 0
    with db.get_db() as conn:
        for sid in ids:
            try:
                key = int(sid)
            except (TypeError, ValueError):
                continue
            cur = conn.execute("DELETE FROM sentences WHERE id = ?", (key,))
            removed += cur.rowcount
    return removed


def sources() -> list[dict]:
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT source, COUNT(*) AS n,
                      SUM(CASE WHEN zh IS NULL OR zh = '' THEN 1 ELSE 0 END) AS no_zh
               FROM sentences GROUP BY source ORDER BY n DESC"""
        ).fetchall()
    return [
        {"source": r["source"] or "(未标注)", "count": r["n"], "untranslated": r["no_zh"]}
        for r in rows
    ]


def record_practice(
    sentence_id: int,
    direction: str,
    answer: str,
    score: float,
    engine: str,
    feedback: dict | None = None,
) -> dict:
    """记一次练习，并更新句子的最好成绩。"""
    now = db.utcnow()
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO sentence_practice(sentence_id, direction, answer, score,
                                             engine, feedback_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                sentence_id, direction, answer, score, engine,
                json.dumps(feedback or {}, ensure_ascii=False), now,
            ),
        )
        row = conn.execute(
            "SELECT practice_count, best_score FROM sentences WHERE id = ?",
            (sentence_id,),
        ).fetchone()
        practice_count = 0
        if row:
            best = row["best_score"]
            new_best = score if best is None else max(best, score)
            practice_count = int(row["practice_count"] or 0) + 1
            conn.execute(
                """UPDATE sentences SET practice_count = ?, best_score = ?,
                                        last_practiced = ?
                   WHERE id = ?""",
                (practice_count, new_best, now, sentence_id),
            )
        history = conn.execute(
            """SELECT score, created_at FROM sentence_practice
               WHERE sentence_id = ? ORDER BY id DESC LIMIT 10""",
            (sentence_id,),
        ).fetchall()
    return {
        "history": [{"score": h["score"], "at": h["created_at"]} for h in history],
        "practice_count": practice_count,
    }


def pick_for_practice(
    n: int = 5,
    level: str = "",
    source: str = "",
    prefer_weak: bool = True,
) -> list[dict]:
    """挑今天的练习句：优先"练过但分数低"和"还没练过"的。"""
    n = max(1, min(int(n), 30))
    with db.get_db() as conn:
        if level and source:
            rows = conn.execute(
                """SELECT * FROM sentences WHERE level = ? AND source = ?
                   ORDER BY (best_score IS NULL AND practice_count > 0) DESC,
                            practice_count ASC, best_score ASC, id DESC LIMIT ?""",
                (level, source, n),
            ).fetchall()
        elif level:
            rows = conn.execute(
                """SELECT * FROM sentences WHERE level = ?
                   ORDER BY practice_count ASC, best_score ASC, id DESC LIMIT ?""",
                (level, n),
            ).fetchall()
        elif source:
            rows = conn.execute(
                """SELECT * FROM sentences WHERE source = ?
                   ORDER BY practice_count ASC, best_score ASC, id DESC LIMIT ?""",
                (source, n),
            ).fetchall()
        elif prefer_weak:
            rows = conn.execute(
                """SELECT * FROM sentences
                   WHERE practice_count > 0 AND (best_score IS NULL OR best_score < 75)
                   ORDER BY best_score ASC, practice_count ASC LIMIT ?""",
                (n,),
            ).fetchall()
            if len(rows) < n:
                extra = conn.execute(
                    """SELECT * FROM sentences
                       WHERE practice_count = 0 OR best_score >= 75
                       ORDER BY practice_count ASC, id DESC LIMIT ?""",
                    (n - len(rows),),
                ).fetchall()
                rows = list(rows) + list(extra)
        else:
            rows = conn.execute(
                "SELECT * FROM sentences ORDER BY practice_count ASC, id DESC LIMIT ?",
                (n,),
            ).fetchall()
    return [_row(r) for r in rows]


def stats() -> dict:
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN zh IS NULL OR zh = '' THEN 1 ELSE 0 END) AS no_zh,
                      SUM(CASE WHEN practice_count > 0 THEN 1 ELSE 0 END) AS practiced,
                      AVG(best_score) AS avg_best
               FROM sentences"""
        ).fetchone()
        by_level = conn.execute(
            "SELECT level, COUNT(*) AS n FROM sentences GROUP BY level"
        ).fetchall()
    return {
        "total": int(row["total"] or 0),
        "untranslated": int(row["no_zh"] or 0),
        "practiced": int(row["practiced"] or 0),
        "avg_best": round(row["avg_best"], 1) if row["avg_best"] is not None else None,
        "by_level": {r["level"]: r["n"] for r in by_level},
    }


def attach_vocab_hits(sentences: list[dict], limit_words: int = 8) -> list[dict]:
    """给每句标出"里面有多少你词本里的词"，用于判断是生词问题还是结构问题。"""
    if not sentences:
        return sentences

    with db.get_db() as conn:
        # 不区分 builtin/imported：只要在任一启用词本里就算"该认识的词"
        rows = conn.execute(
            """SELECT DISTINCT w.headword, w.sw FROM words w
               JOIN wordbook_entries e ON e.word_id = w.id"""
        ).fetchall()
    vocab = {r["sw"] for r in rows}

    for s in sentences:
        tokens = re.findall(r"[A-Za-z][A-Za-z'\-]*", s["en"])
        hits = []
        for t in tokens:
            key = re.sub(r"[^a-z0-9]", "", t.lower())
            if key in vocab and len(key) >= 4 and t not in hits:
                hits.append(t)
        s["vocab_hits"] = hits[:limit_words]
        s["vocab_hit_count"] = len(hits)
    return sentences


def set_favorite(sentence_id: int, favorite: bool) -> bool:
    with db.get_db() as conn:
        cur = conn.execute(
            "UPDATE sentences SET favorite = ? WHERE id = ?",
            (1 if favorite else 0, sentence_id),
        )
        return cur.rowcount > 0


def save_notes(sentence_id: int, notes: str) -> None:
    with db.get_db() as conn:
        conn.execute(
            "UPDATE sentences SET notes = ? WHERE id = ?", ((notes or "")[:4000], sentence_id)
        )


# 从句/连接词信号（与 HARD_MARKERS 同源，用于无 AI 时的本地结构提示）
CONNECTOR_HINTS = (
    ("which", "which 引导定语从句，找它前面的先行词"),
    ("that", "that 可能引导定语从句或宾语从句，看它前面是不是名词"),
    ("who", "who 引导定语从句，修饰前面的人"),
    ("whose", "whose 表示所属关系"),
    ("although", "although 引导让步状语从句"),
    ("though", "though 引导让步状语从句"),
    ("whereas", "whereas 表对比"),
    ("while", "while 可表对比或时间"),
    ("unless", "unless 引导条件状语从句"),
    ("whether", "whether 引导主语/宾语/表语从句"),
    ("because", "because 引导原因状语从句"),
    ("since", "since 可表原因或时间"),
    ("not only", "not only…but also 并列结构"),
    ("rather than", "rather than 表取舍对比"),
    ("as well as", "as well as 表并列"),
    ("in spite of", "in spite of 表让步"),
    ("it is", "it is…that 可能是强调句或形式主语"),
    ("there is", "there is/are 存在句"),
    ("what", "what 可能引导名词性从句"),
    ("whatever", "whatever 引导让步或名词性从句"),
)


def local_structure_hint(en: str) -> str:
    """无 AI 时的结构提示：只做信号标注，不伪造答案。"""
    low = f" {en.lower()} "
    hits = []
    for key, tip in CONNECTOR_HINTS:
        if f" {key} " in low or f" {key}," in low:
            hits.append(f"• {key}：{tip}")
    wc = word_count(en)
    lines = [f"词数约 {wc}，逗号/分号/破折号共 {en.count(',') + en.count(';') + en.count('—')} 处。"]
    if hits:
        lines.append("检测到的结构信号：")
        lines.extend(hits[:8])
    else:
        lines.append("未检测到明显从属连词，先找主干「主语 + 谓语」。")
    lines.append("建议：先划出主谓，再把从句、介词短语、插入语用括号括起来，逐层翻译。")
    return "\n".join(lines)


def attach_local_hint(sentence: dict) -> dict:
    sentence["local_hint"] = local_structure_hint(sentence.get("en", ""))
    return sentence
