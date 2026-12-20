"""统计与复盘数据。

原则：所有图表数据由后端算好，前端只负责画——
避免前端各页面重复实现"什么算到期""什么算掌握"。

安全约定：SQL 全部是完整的固定字面量；需要两个变体
（带/不带词本过滤）时写两条语句，绝不做字符串拼接。
备份/恢复在 backup.py。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from . import db, scheduler

# 掌握度分档：FSRS 的 stability 换算成"几天后还记得"
BANDS = [
    ("new", "未学", 0, 0),
    ("fragile", "刚记住", 0, 1),
    ("weak", "不牢", 1, 7),
    ("ok", "较牢", 7, 30),
    ("strong", "牢固", 30, 10 ** 6),
]


def _band(stability: float | None) -> str:
    if stability is None:
        return "new"
    for key, _label, lo, hi in BANDS:
        if lo < stability <= hi:
            return key
    return "strong"


def overview(wordbook_id: str) -> dict:
    today = db.local_date()
    with db.get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM wordbook_entries WHERE wordbook_id = ?",
            (wordbook_id,),
        ).fetchone()["n"]

        rows = conn.execute(
            """SELECT c.id, c.stability, c.due FROM cards c
               WHERE c.wordbook_id = ? AND c.suspended = 0""",
            (wordbook_id,),
        ).fetchall()

        today_row = conn.execute(
            """SELECT COUNT(*) AS n,
                      SUM(CASE WHEN r.rating = 1 THEN 1 ELSE 0 END) AS wrong,
                      SUM(r.elapsed_ms) AS elapsed_ms
               FROM reviews r WHERE date(r.reviewed_at, 'localtime') = ?""",
            (today,),
        ).fetchone()

        streak = _streak(conn)

        # 学过的词 = 词本里已经有卡片记录的词（含新词刚建卡但还在 learning 状态）
        learned = conn.execute(
            """SELECT COUNT(*) AS n FROM cards
               WHERE wordbook_id = ? AND suspended = 0""",
            (wordbook_id,),
        ).fetchone()["n"]

    bands = {k: 0 for k, *_ in BANDS}
    for r in rows:
        bands[_band(r["stability"])] += 1
    bands["new"] = max(total - learned, 0)

    due = sum(1 for r in rows if r["due"] and r["due"] <= db.utcnow())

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
        "today": {
            "reviews": int(today_row["n"] or 0),
            "wrong": int(today_row["wrong"] or 0),
            "minutes": round(int(today_row["elapsed_ms"] or 0) / 60000, 1),
        },
        "streak": streak,
        "progress": _pct(learned, total),
    }


def _pct(part: int, whole: int) -> float:
    """百分比。有进度但不足 0.1% 时显示 0.1，避免首日看着像没动。"""
    if not whole:
        return 0.0
    raw = part / whole * 100
    if part > 0 and raw < 0.1:
        return 0.1
    return round(raw, 1)


def _streak(conn) -> int:
    """从今天（或昨天）往回数，连续有作答记录的天数。"""
    rows = conn.execute(
        """SELECT DISTINCT date(reviewed_at, 'localtime') AS d FROM reviews
           ORDER BY d DESC LIMIT 400"""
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


def daily_activity(days: int = 14) -> list[dict]:
    """近 N 天：作答数、错误数、正确率。"""
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT date(reviewed_at, 'localtime') AS d,
                      COUNT(*) AS n,
                      SUM(CASE WHEN rating = 1 THEN 1 ELSE 0 END) AS wrong,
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


def mode_breakdown(days: int = 30) -> list[dict]:
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT mode, COUNT(*) AS n,
                      SUM(CASE WHEN correct = 1 THEN 1 ELSE 0 END) AS ok,
                      AVG(elapsed_ms) AS avg_ms
               FROM reviews WHERE date(reviewed_at, 'localtime') >= ?
               GROUP BY mode""",
            (start,),
        ).fetchall()
    label = {"recognize": "认词", "spell": "拼写", "recall": "释义回忆", "dictation": "听写"}
    return [
        {
            "mode": r["mode"],
            "label": label.get(r["mode"], r["mode"]),
            "count": int(r["n"]),
            "accuracy": round(int(r["ok"] or 0) / int(r["n"]) * 100, 1) if r["n"] else 0,
            "avg_seconds": round((r["avg_ms"] or 0) / 1000, 1),
        }
        for r in rows
    ]


def hardest_words(limit: int = 20, wordbook_id: str | None = None) -> list[dict]:
    """错得最多、且还没稳的词。"""
    limit = max(1, min(int(limit), 200))
    with db.get_db() as conn:
        if wordbook_id:
            rows = conn.execute(
                """SELECT w.id, w.headword, w.trans_json,
                          COUNT(r.id) AS attempts,
                          SUM(CASE WHEN r.rating = 1 THEN 1 ELSE 0 END) AS lapses,
                          c.stability
                   FROM reviews r
                   JOIN cards c ON c.id = r.card_id
                   JOIN words w ON w.id = c.word_id
                   WHERE c.wordbook_id = ?
                   GROUP BY w.id
                   HAVING SUM(CASE WHEN r.rating = 1 THEN 1 ELSE 0 END) > 0
                   ORDER BY lapses DESC, attempts DESC LIMIT ?""",
                (wordbook_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT w.id, w.headword, w.trans_json,
                          COUNT(r.id) AS attempts,
                          SUM(CASE WHEN r.rating = 1 THEN 1 ELSE 0 END) AS lapses,
                          c.stability
                   FROM reviews r
                   JOIN cards c ON c.id = r.card_id
                   JOIN words w ON w.id = c.word_id
                   GROUP BY w.id
                   HAVING SUM(CASE WHEN r.rating = 1 THEN 1 ELSE 0 END) > 0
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
    """真题错因分布。"""
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT causes FROM exams WHERE exam_date >= ?", (start,)
        ).fetchall()
    counts: dict[str, int] = {}
    for r in rows:
        for tag in [t.strip() for t in (r["causes"] or "").split(",") if t.strip()]:
            counts[tag] = counts.get(tag, 0) + 1
    return [
        {"tag": k, "count": v}
        for k, v in sorted(counts.items(), key=lambda kv: -kv[1])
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
    """翻译批改统计（真实 attempts 记录，rule/ai 分开计数）。"""
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS n, AVG(score) AS avg_score,
                      SUM(CASE WHEN verdict = 'ai' THEN 1 ELSE 0 END) AS ai_count,
                      SUM(CASE WHEN verdict = 'rule' THEN 1 ELSE 0 END) AS rule_count,
                      MAX(created_at) AS last_at
               FROM attempts
               WHERE kind = 'translate' AND date(created_at, 'localtime') >= ?""",
            (start,),
        ).fetchone()
    total = int(row["n"] or 0)
    return {
        "total": total,
        "avg_score": round(float(row["avg_score"]), 1) if row["avg_score"] is not None else None,
        "ai_count": int(row["ai_count"] or 0),
        "rule_count": int(row["rule_count"] or 0),
        "last_at": row["last_at"] or "",
    }


def weekly_report_data(wordbook_id: str) -> dict:
    """给 AI 的结构化周报输入。字段都是短句/数字，方便模型抓重点。"""
    from . import sentences as sentences_mod

    act = daily_activity(7)
    modes = mode_breakdown(7)
    hard = hardest_words(12, wordbook_id)
    ov = overview(wordbook_id)
    tags = error_tags(7)
    exams = exam_stats(7)
    sent = sentences_mod.stats()
    translations = translation_stats(7)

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


def weekly_report_markdown(wordbook_id: str) -> str:
    """无 AI 时的纯数据周报（可复制给任意模型）。"""
    d = weekly_report_data(wordbook_id)
    act = d["近七天"]
    total = sum(a["作答次数"] for a in act)
    accs = [a["正确率"] for a in act if a["正确率"] is not None]
    avg_acc = round(sum(accs) / len(accs), 1) if accs else 0

    lines = [
        f"## 英语学习周报（{d['周期']}）",
        "",
        f"- 词本进度：{d['词本进度']['已学']} / {d['词本进度']['总词数']}，未学 {d['词本进度']['未学']}",
        f"- 连续打卡：{d['连续打卡天数']} 天",
        f"- 近七天作答：{total} 次，平均正确率 {avg_acc}%",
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
        lines.append("、".join(d["反复出错的词"]))
    if d["真题错因"]:
        lines.append("")
        lines.append("### 真题错因")
        lines.append("、".join(f"{t['tag']} {t['count']} 次" for t in d["真题错因"]))
    lines.append("")
    lines.append("请判断：词汇量是否构成瓶颈、主要失分在词还是句还是逻辑、下周该加阅读还是加词汇。")
    return "\n".join(lines)


def projected_finish(wordbook_id: str) -> dict:
    per_day = db.get_int_setting("new_per_day", 45)
    return scheduler.project_finish(wordbook_id, per_day)
