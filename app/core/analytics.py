"""统计与复盘数据。

原则：所有图表数据由后端算好，前端只负责画——
避免前端各页面重复实现"什么算到期""什么算掌握"。

口径约定（全系统唯一）：
- 对错以 reviews.correct 为准（0=错，1=对）；rating 只表示 FSRS 难度。
- 作答/正确率/时长/分题型/连续打卡全部按当前词本过滤（JOIN cards）。
- 时长只汇总 0~600000ms 的合法值。
- 掌握度分档互斥：stability 缺失或 <=0 归入 fragile，不再落入 strong。

安全约定：SQL 全部是完整的固定字面量；需要两个变体
（带/不带词本过滤）时写两条语句，绝不做字符串拼接。
备份/恢复在 backup.py。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from . import db, scheduler

# 掌握度分档：FSRS 的 stability 换算成"几天后还记得"
# new 档由"未建卡"的剩余词数单独填充，不在卡片分档中命中。
BANDS = [
    ("new", "未学", 0, 0),
    ("fragile", "刚记住", 0, 1),
    ("weak", "不牢", 1, 7),
    ("ok", "较牢", 7, 30),
    ("strong", "牢固", 30, 10 ** 6),
]

MAX_ELAPSED_MS = 600_000


def _band(stability: float | None) -> str:
    if stability is None or stability <= 0:
        return "fragile"
    for key, _label, lo, hi in BANDS:
        if key == "new":
            continue
        if lo < stability <= hi:
            return key
    return "strong"


def _pct(part: int, whole: int) -> float:
    """百分比。有进度但不足 0.1% 时显示 0.1；上限 100。"""
    if not whole:
        return 0.0
    raw = part / whole * 100
    if part > 0 and raw < 0.1:
        return 0.1
    return round(min(raw, 100.0), 1)


def _elapsed_ms(row) -> int:
    """只汇总合法时长，防止负数/挂机值污染统计。"""
    try:
        value = int(row["elapsed_ms"] or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(value, MAX_ELAPSED_MS))


def _today_row(conn, wordbook_id: str) -> dict:
    today = db.local_date()
    rows = conn.execute(
        """SELECT r.correct, r.elapsed_ms FROM reviews r
           JOIN cards c ON c.id = r.card_id
           JOIN wordbook_entries e
                ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
           WHERE c.wordbook_id = ? AND date(r.reviewed_at, 'localtime') = ?""",
        (wordbook_id, today),
    ).fetchall()
    wrong = sum(1 for r in rows if not r["correct"])
    elapsed = sum(_elapsed_ms(r) for r in rows)
    return {
        "reviews": len(rows),
        "wrong": wrong,
        "minutes": round(elapsed / 60000, 1),
    }


def _streak(conn, wordbook_id: str) -> int:
    """从今天（或昨天）往回数，该词本连续有作答记录的天数。"""
    rows = conn.execute(
        """SELECT DISTINCT date(r.reviewed_at, 'localtime') AS d
           FROM reviews r JOIN cards c ON c.id = r.card_id
           JOIN wordbook_entries e
                ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
           WHERE c.wordbook_id = ?
           ORDER BY d DESC LIMIT 400""",
        (wordbook_id,),
    ).fetchall()
    days = {r["d"] for r in rows}
    if not days:
        return 0
    cur = datetime.now().date()
    if cur.isoformat() not in days:
        cur = cur - timedelta(days=1)
    n = 0
    while cur.isoformat() in days:
        n += 1
        cur -= timedelta(days=1)
    return n


def overview(wordbook_id: str) -> dict:
    with db.get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM wordbook_entries WHERE wordbook_id = ?",
            (wordbook_id,),
        ).fetchone()["n"]

        # 只统计仍在词本里的卡片，避免删除重导后出现孤儿卡（learned > total）
        rows = conn.execute(
            """SELECT c.id, c.stability, c.due FROM cards c
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0""",
            (wordbook_id,),
        ).fetchall()

        today = _today_row(conn, wordbook_id)
        streak = _streak(conn, wordbook_id)
        learned = len(rows)

    bands = {k: 0 for k, *_ in BANDS}
    for r in rows:
        bands[_band(r["stability"])] += 1
    bands["new"] = max(total - learned, 0)

    now = db.utcnow()
    due = sum(1 for r in rows if r["due"] and r["due"] <= now)

    return {
        "wordbook_id": wordbook_id,
        "total": total,
        "learned": learned,
        "unseen": max(total - learned, 0),
        "due": due,
        "bands": [
            {"key": k, "label": label, "count": bands[k]}
            for k, label, _lo, _hi in BANDS
        ],
        "today": today,
        "streak": streak,
        "progress": _pct(learned, total),
    }


def daily_activity(days: int = 14, wordbook_id: str | None = None) -> list[dict]:
    """近 N 天：作答数、错误数、正确率（按词本过滤）。"""
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        if wordbook_id:
            rows = conn.execute(
                """SELECT date(r.reviewed_at, 'localtime') AS d,
                          COUNT(*) AS n,
                          SUM(CASE WHEN r.correct = 0 THEN 1 ELSE 0 END) AS wrong,
                          COUNT(DISTINCT r.card_id) AS cards
                   FROM reviews r JOIN cards c ON c.id = r.card_id
                   JOIN wordbook_entries e
                        ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
                   WHERE c.wordbook_id = ? AND date(r.reviewed_at, 'localtime') >= ?
                   GROUP BY d ORDER BY d""",
                (wordbook_id, start),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT date(reviewed_at, 'localtime') AS d,
                          COUNT(*) AS n,
                          SUM(CASE WHEN correct = 0 THEN 1 ELSE 0 END) AS wrong,
                          COUNT(DISTINCT card_id) AS cards
                   FROM reviews WHERE date(reviewed_at, 'localtime') >= ?
                   GROUP BY d ORDER BY d""",
                (start,),
            ).fetchall()
    by_day = {r["d"]: r for r in rows}
    out = []
    for i in range(days):
        d = (datetime.now().date() - timedelta(days=days - 1 - i)).isoformat()
        r = by_day.get(d)
        n = int(r["n"]) if r else 0
        wrong = int(r["wrong"]) if r else 0
        out.append({
            "date": d,
            "reviews": n,
            "wrong": wrong,
            "cards": int(r["cards"]) if r else 0,
            "accuracy": round((n - wrong) / n * 100, 1) if n else None,
        })
    return out


def weighted_accuracy(days: int = 7, wordbook_id: str | None = None) -> float | None:
    """近 N 天总体正确率 = 总正确次数 / 总作答次数；无作答返回 None。"""
    act = daily_activity(days, wordbook_id)
    total = sum(d["reviews"] for d in act)
    if not total:
        return None
    wrong = sum(d["wrong"] for d in act)
    return round((total - wrong) / total * 100, 1)


def mode_breakdown(days: int = 30, wordbook_id: str | None = None) -> list[dict]:
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        if wordbook_id:
            rows = conn.execute(
                """SELECT r.mode, COUNT(*) AS n,
                          SUM(CASE WHEN r.correct = 1 THEN 1 ELSE 0 END) AS ok,
                          SUM(CASE WHEN r.elapsed_ms < 0 THEN 0
                                   WHEN r.elapsed_ms > ? THEN ? ELSE r.elapsed_ms END) AS total_ms
                   FROM reviews r JOIN cards c ON c.id = r.card_id
                   JOIN wordbook_entries e
                        ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
                   WHERE c.wordbook_id = ? AND date(r.reviewed_at, 'localtime') >= ?
                   GROUP BY r.mode""",
                (MAX_ELAPSED_MS, MAX_ELAPSED_MS, wordbook_id, start),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT mode, COUNT(*) AS n,
                          SUM(CASE WHEN correct = 1 THEN 1 ELSE 0 END) AS ok,
                          SUM(CASE WHEN elapsed_ms < 0 THEN 0
                                   WHEN elapsed_ms > ? THEN ? ELSE elapsed_ms END) AS total_ms
                   FROM reviews WHERE date(reviewed_at, 'localtime') >= ?
                   GROUP BY mode""",
                (MAX_ELAPSED_MS, MAX_ELAPSED_MS, start),
            ).fetchall()
    label = {"recognize": "认词", "spell": "拼写", "recall": "释义回忆", "dictation": "听写"}
    return [
        {
            "mode": r["mode"],
            "label": label.get(r["mode"], r["mode"]),
            "count": int(r["n"]),
            "accuracy": round(int(r["ok"] or 0) / int(r["n"]) * 100, 1) if r["n"] else 0,
            "avg_seconds": round((r["total_ms"] or 0) / max(int(r["n"]), 1) / 1000, 1),
        }
        for r in rows
    ]


def hardest_words(limit: int = 20, wordbook_id: str | None = None) -> list[dict]:
    """错得最多、且还没稳的词（lapses 统一按 correct=0 统计）。"""
    limit = max(1, min(int(limit), 200))
    with db.get_db() as conn:
        if wordbook_id:
            rows = conn.execute(
                """SELECT w.id, w.headword,
                          COALESCE(e.trans_json, w.trans_json) AS trans_json,
                          COUNT(r.id) AS attempts,
                          SUM(CASE WHEN r.correct = 0 THEN 1 ELSE 0 END) AS lapses,
                          c.stability
                   FROM reviews r
                   JOIN cards c ON c.id = r.card_id
                   JOIN words w ON w.id = c.word_id
                   JOIN wordbook_entries e
                          ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
                   WHERE c.wordbook_id = ?
                   GROUP BY w.id
                   HAVING SUM(CASE WHEN r.correct = 0 THEN 1 ELSE 0 END) > 0
                   ORDER BY lapses DESC, attempts DESC LIMIT ?""",
                (wordbook_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT w.id, w.headword,
                          COALESCE(e.trans_json, w.trans_json) AS trans_json,
                          COUNT(r.id) AS attempts,
                          SUM(CASE WHEN r.correct = 0 THEN 1 ELSE 0 END) AS lapses,
                          c.stability
                   FROM reviews r
                   JOIN cards c ON c.id = r.card_id
                   JOIN words w ON w.id = c.word_id
                   JOIN wordbook_entries e
                          ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
                   GROUP BY w.id
                   HAVING SUM(CASE WHEN r.correct = 0 THEN 1 ELSE 0 END) > 0
                   ORDER BY lapses DESC, attempts DESC LIMIT ?""",
                (limit,),
            ).fetchall()
    return [
        {
            "id": r["id"],
            "headword": r["headword"],
            "trans": json.loads(r["trans_json"] or "[]")[:2],
            "attempts": int(r["attempts"]),
            "lapses": int(r["lapses"]),
            "stability": r["stability"],
        }
        for r in rows
    ]


def error_tags(days: int = 30) -> list[dict]:
    """真题错因分布：按"套卷-标签"计数，并给出占该窗口套卷数的比例。"""
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT causes, total, correct FROM exams WHERE exam_date >= ?", (start,)
        ).fetchall()
    counts: dict[str, int] = {}
    wrong_by_tag: dict[str, int] = {}
    total_wrong = 0
    for r in rows:
        wrong = max(0, int(r["total"] or 0) - int(r["correct"] or 0))
        total_wrong += wrong
        tags = [t.strip() for t in (r["causes"] or "").split(",") if t.strip()]
        for tag in tags:
            counts[tag] = counts.get(tag, 0) + 1
        # 一套卷的错题数只归给第一个错因，保证各标签 wrong_share 之和不超过 100%
        if tags and wrong:
            wrong_by_tag[tags[0]] = wrong_by_tag.get(tags[0], 0) + wrong
    sessions = len(rows)
    return [
        {
            "tag": k,
            "count": v,
            "wrong_questions": wrong_by_tag.get(k, 0),
            "sessions": sessions,
            "share": round(v / sessions * 100, 1) if sessions else 0.0,
            "wrong_share": round(wrong_by_tag.get(k, 0) / total_wrong * 100, 1)
            if total_wrong else 0.0,
        }
        for k, v in sorted(counts.items(), key=lambda kv: (-wrong_by_tag.get(kv[0], 0), -kv[1]))
    ]


def exam_stats(days: int = 90) -> dict:
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM exams WHERE exam_date >= ? ORDER BY exam_date DESC, id DESC", (start,)
        ).fetchall()
    by_type: dict[str, dict] = {}
    for r in rows:
        t = by_type.setdefault(r["qtype"], {"total": 0, "correct": 0, "sessions": 0})
        t["total"] += r["total"]
        t["correct"] += r["correct"]
        t["sessions"] += 1
    items = [
        {
            "qtype": k,
            "sessions": v["sessions"],
            "total": v["total"],
            "correct": v["correct"],
            "accuracy": round(v["correct"] / v["total"] * 100, 1) if v["total"] else 0,
        }
        for k, v in by_type.items()
    ]
    items.sort(key=lambda x: x["accuracy"])
    recent = [
        {
            "id": r["id"],
            "exam_date": r["exam_date"],
            "paper": r["paper"],
            "qtype": r["qtype"],
            "total": r["total"],
            "correct": r["correct"],
            "accuracy": round(r["correct"] / r["total"] * 100, 1) if r["total"] else 0,
            "causes": r["causes"] or "",
            "note": r["note"] or "",
        }
        for r in rows[:20]
    ]
    return {"by_type": items, "sessions": len(rows), "recent": recent}


def translation_stats(days: int = 30) -> dict:
    """翻译批改统计（真实 attempts 记录；AI 与规则分别给均分，不混算）。"""
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS n,
                      AVG(CASE WHEN verdict = 'ai' THEN score END) AS avg_ai,
                      AVG(CASE WHEN verdict = 'rule' THEN score END) AS avg_rule,
                      SUM(CASE WHEN verdict = 'ai' THEN 1 ELSE 0 END) AS ai_count,
                      SUM(CASE WHEN verdict = 'rule' THEN 1 ELSE 0 END) AS rule_count,
                      MAX(created_at) AS last_at
               FROM attempts
               WHERE kind = 'translate' AND date(created_at, 'localtime') >= ?""",
            (start,),
        ).fetchone()
    ai_count = int(row["ai_count"] or 0)
    rule_count = int(row["rule_count"] or 0)
    return {
        "total": int(row["n"] or 0),
        "avg_score": round(float(row["avg_ai"]), 1) if row["avg_ai"] is not None else None,
        "avg_score_ai": round(float(row["avg_ai"]), 1) if row["avg_ai"] is not None else None,
        "avg_score_rule": round(float(row["avg_rule"]), 1) if row["avg_rule"] is not None else None,
        "ai_count": ai_count,
        "rule_count": rule_count,
        "last_at": row["last_at"] or "",
    }


def weekly_report_data(wordbook_id: str) -> dict:
    """给 AI 的结构化周报输入。字段都是短句/数字，方便模型抓重点。"""
    from . import sentences as sentences_mod

    act = daily_activity(7, wordbook_id)
    modes = mode_breakdown(7, wordbook_id)
    hard = hardest_words(12, wordbook_id)
    ov = overview(wordbook_id)
    tags = error_tags(7)
    exams = exam_stats(7)
    sent = sentences_mod.stats()
    translations = translation_stats(7)
    avg_acc = weighted_accuracy(7, wordbook_id)

    return {
        "周期": f"{act[0]['date']} 至 {act[-1]['date']}",
        "词本": wordbook_id,
        "词本进度": {
            "总词数": ov["total"],
            "已学": ov["learned"],
            "未学": ov["unseen"],
            "今日到期": ov["due"],
        },
        "掌握度分布": {b["label"]: b["count"] for b in ov["bands"]},
        "连续打卡天数": ov["streak"],
        "近七天平均正确率": avg_acc,
        "近七天": [
            {
                "日期": d["date"][5:],
                "作答次数": d["reviews"],
                "正确率": d["accuracy"],
                "涉及词数": d["cards"],
            }
            for d in act
        ],
        "分题型表现": modes,
        "反复出错的词": [w["headword"] for w in hard],
        "真题错因": tags,
        "真卷成绩": exams["by_type"],
        "长难句": {
            "总句数": sent["total"],
            "已练": sent["practiced"],
            "缺译文": sent["untranslated"],
            "平均最好成绩": sent["avg_best"],
            "难度分布": sent["by_level"],
        },
        "翻译批改": translations,
        "可投入时间": f"每天约 {db.get_int_setting('daily_minutes', 60)} 分钟",
        "考试时间": db.get_setting("exam_date", ""),
    }


def _md_escape(text: str) -> str:
    """转义用户可控文本中的 Markdown 控制字符，避免破坏导出结构。"""
    s = str(text or "").replace("\r", " ").replace("\n", " ")
    for ch in ("\\", "`", "*", "_", "[", "]", "|", "#", ">", "<"):
        s = s.replace(ch, "\\" + ch)
    return s


def weekly_report_markdown(wordbook_id: str) -> str:
    """无 AI 时的纯数据周报（可复制给任意模型）。"""
    d = weekly_report_data(wordbook_id)
    act = d["近七天"]
    total = sum(a["作答次数"] for a in act)
    avg_acc = d["近七天平均正确率"]

    lines = [
        f"## 英语学习周报（{d['周期']}）",
        "",
        f"- 词本进度：{d['词本进度']['已学']} / {d['词本进度']['总词数']}，未学 {d['词本进度']['未学']}",
        f"- 连续打卡：{d['连续打卡天数']} 天",
        f"- 近七天作答：{total} 次，平均正确率 "
        + (f"{avg_acc}%" if avg_acc is not None else "暂无作答"),
        f"- 掌握度：{', '.join(f'{k} {v}' for k, v in d['掌握度分布'].items())}",
        "",
        "### 分题型",
    ]
    for m in d["分题型表现"]:
        lines.append(
            f"- {m['label']}：{m['count']} 次，正确率 {m['accuracy']}%，平均耗时 {m['avg_seconds']}s"
        )
    if d["反复出错的词"]:
        lines.append("")
        lines.append("### 反复出错的词")
        lines.append("、".join(_md_escape(w) for w in d["反复出错的词"]))
    if d["真题错因"]:
        lines.append("")
        lines.append("### 真题错因")
        lines.append(
            "、".join(
                f"{_md_escape(t['tag'])} {t['count']} 次（{t.get('share', 0)}% 的套卷）"
                for t in d["真题错因"]
            )
        )
    lines.append("")
    lines.append("请判断：词汇量是否构成瓶颈、主要失分在词还是句还是逻辑、下周该加阅读还是加词汇。")
    return "\n".join(lines)


def projected_finish(wordbook_id: str) -> dict:
    per_day = db.get_int_setting("new_per_day", 45)
    return scheduler.project_finish(wordbook_id, per_day)
