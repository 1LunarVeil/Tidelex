"""错题本：聚合拼写错词、漏义项、反复 lapse 词、低分句子，并提供专项重练。

口径：wrong_times 与 lapses 都以 reviews.correct=0 为准；
最近连续答对 MASTERED_STREAK 次的词视为已消错，不再留在错题本。
所有查询按当前词本过滤，漏义项记录也按所属卡片过滤。
"""
from __future__ import annotations

import json

from . import db, scheduler

# 消错规则：最近连续答对 MASTERED_STREAK 次后离开错题本（与 scheduler 同源）
MASTERED_STREAK = scheduler.MASTERED_STREAK

_MISTAKE_WHERE = """c.wordbook_id = ? AND c.suspended = 0 AND e.word_id IS NOT NULL
    AND EXISTS (SELECT 1 FROM reviews r WHERE r.card_id = c.id AND r.correct = 0)
    AND NOT (
        COALESCE((SELECT r2.correct FROM reviews r2 WHERE r2.card_id = c.id
                  ORDER BY r2.id DESC LIMIT 1), 0) = 1
        AND COALESCE((SELECT r2.correct FROM reviews r2 WHERE r2.card_id = c.id
                      ORDER BY r2.id DESC LIMIT 1 OFFSET 1), 0) = 1
        AND COALESCE((SELECT r2.correct FROM reviews r2 WHERE r2.card_id = c.id
                      ORDER BY r2.id DESC LIMIT 1 OFFSET 2), 0) = 1
    )"""


# 当日已完成错题重练的判定（与 scheduler.MISTAKE_DONE_TODAY 完全一致）。
_MISTAKE_DONE_TODAY = scheduler.MISTAKE_DONE_TODAY


def _wordbook() -> str:
    return db.get_setting("active_wordbook", "kaoyan-5500")


def today_stats(wordbook_id: str | None = None) -> dict:
    """错题本当日配额统计：总数、今日已重练数、剩余可练数。"""
    wb = wordbook_id or _wordbook()
    day = db.local_date()
    with db.get_db() as conn:
        total = conn.execute(
            """SELECT COUNT(*) AS n FROM cards c
               JOIN words w ON w.id = c.word_id
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE """ + _MISTAKE_WHERE,
            (wb,),
        ).fetchone()["n"]
        done = conn.execute(
            """SELECT COUNT(*) AS n FROM cards c
               JOIN words w ON w.id = c.word_id
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE """ + _MISTAKE_WHERE + " AND " + _MISTAKE_DONE_TODAY,
            (wb, day, day, day),
        ).fetchone()["n"]
    total_i = int(total or 0)
    done_i = int(done or 0)
    return {"total": total_i, "done_today": done_i, "remaining": max(0, total_i - done_i)}


def summary(wordbook_id: str | None = None) -> dict:
    wb = wordbook_id or _wordbook()
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT w.id, w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                      COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange,
                      c.lapses, c.reps, c.stability, c.difficulty, c.due,
                      c.id AS card_id,
                      (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) AS wrong_times,
                      (SELECT answer FROM reviews r WHERE r.card_id = c.id AND r.correct = 0
                       ORDER BY r.id DESC LIMIT 1) AS last_wrong_answer,
                      (SELECT mode FROM reviews r WHERE r.card_id = c.id AND r.correct = 0
                       ORDER BY r.id DESC LIMIT 1) AS last_wrong_mode
               FROM cards c
               JOIN words w ON w.id = c.word_id
               LEFT JOIN wordbook_entries e
                      ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE """ + _MISTAKE_WHERE + """
               ORDER BY c.lapses DESC, wrong_times DESC, w.freq_rank IS NULL, w.freq_rank
               LIMIT 200""",
            (wb,),
        ).fetchall()
        words = []
        for r in rows:
            words.append({
                "word_id": r["id"], "headword": r["headword"],
                "trans": json.loads(r["trans_json"] or "[]"),
                "ipa": r["ipa_uk"], "exchange": r["exchange"],
                "lapses": int(r["lapses"] or 0), "reps": int(r["reps"] or 0),
                "wrong_times": int(r["wrong_times"] or 0),
                "stability": r["stability"], "difficulty": r["difficulty"],
                "last_wrong_answer": r["last_wrong_answer"] or "",
                "last_wrong_mode": r["last_wrong_mode"] or "",
            })
        total_words = conn.execute(
            """SELECT COUNT(*) AS n FROM cards c
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE """ + _MISTAKE_WHERE,
            (wb,),
        ).fetchone()["n"]

        # 低分句子（句库为全局共享资源）
        sent_rows = conn.execute(
            """SELECT s.id, s.en, s.zh, s.source, s.level, s.practice_count,
                      s.best_score, s.last_practiced
               FROM sentences s
               WHERE s.practice_count > 0 AND (s.best_score IS NULL OR s.best_score < 75)
               ORDER BY s.best_score IS NULL DESC, s.best_score ASC, s.practice_count ASC
               LIMIT 50"""
        ).fetchall()
        sentences = [{
            "id": r["id"], "en": r["en"], "zh": r["zh"], "source": r["source"],
            "level": r["level"], "practice_count": r["practice_count"],
            "best_score": r["best_score"], "last_practiced": r["last_practiced"],
        } for r in sent_rows]

        # 不熟词（低稳定度，尚未进入 lapse 的）
        weak_rows = conn.execute(
            """SELECT w.id, w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      c.stability, c.lapses, c.reps
               FROM cards c
               JOIN words w ON w.id = c.word_id
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0
                 AND c.stability IS NOT NULL AND c.stability < 5
               ORDER BY c.stability ASC LIMIT 30""",
            (wb,),
        ).fetchall()
        weak = [{
            "word_id": r["id"], "headword": r["headword"],
            "trans": json.loads(r["trans_json"] or "[]"),
            "stability": r["stability"], "lapses": int(r["lapses"] or 0),
            "reps": int(r["reps"] or 0),
        } for r in weak_rows]

        # 漏义项词：最近 recall 题 verdict 在 (partial, near)，按当前词本过滤
        attempt_rows = conn.execute(
            """SELECT a.prompt, a.answer, a.verdict, a.created_at, w.headword
               FROM attempts a
               JOIN reviews r ON r.id = a.review_id
               JOIN cards c ON c.id = r.card_id
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               LEFT JOIN words w ON w.id = c.word_id
               WHERE c.wordbook_id = ? AND a.kind = 'recall'
                 AND a.verdict IN ('partial', 'near')
               ORDER BY a.id DESC LIMIT 80""",
            (wb,),
        ).fetchall()
        missed = [{
            "word_id": int(r["prompt"]) if str(r["prompt"]).isdigit() else None,
            "headword": r["headword"] or "",
            "answer": r["answer"], "verdict": r["verdict"], "at": r["created_at"],
        } for r in attempt_rows]

    return {
        "wordbook_id": wb,
        "words": words,
        "weak": weak,
        "sentences": sentences,
        "missed_senses": missed,
        "counts": {
            "words": int(total_words),
            "weak": len(weak),
            "sentences": len(sentences),
            "missed_senses": len(missed),
        },
    }


def practice_queue(wordbook_id: str | None = None, limit: int = 0) -> dict:
    """错题专项练习队列：与 /api/queue?mode=mistakes 使用同一预算、同一消错与当日去重规则。"""
    wb = wordbook_id or _wordbook()
    day = db.local_date()
    from . import plan_adjust

    plan = plan_adjust.build_daily_plan(wb)
    budget = int(plan.get("mistakes_budget", 0))
    if limit and int(limit) > 0:
        budget = min(budget, int(limit))
    if budget <= 0:
        return {"wordbook_id": wb, "count": 0, "items": []}
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT c.*, w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      COALESCE(e.pos_json, w.pos_json) AS pos_json,
                      COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                      COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us
               FROM cards c
               JOIN words w ON w.id = c.word_id
               LEFT JOIN wordbook_entries e
                      ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE """ + _MISTAKE_WHERE + " AND NOT " + _MISTAKE_DONE_TODAY + """
               ORDER BY c.lapses DESC, c.difficulty DESC, c.id ASC
               LIMIT ?""",
            (wb, day, day, day, budget),
        ).fetchall()
    items = []
    for r in rows:
        mode = scheduler.pick_mistake_mode(r["lapses"], r["stability"])
        item = scheduler.QueueItem(
            card_id=r["id"], word_id=r["word_id"], mode=mode,
            headword=r["headword"], trans=json.loads(r["trans_json"] or "[]"),
            pos=json.loads(r["pos_json"] or "[]"),
            ipa_uk=r["ipa_uk"], ipa_us=r["ipa_us"],
            is_new=False, stability=r["stability"],
        )
        items.append(item.__dict__)
    return {"wordbook_id": wb, "count": len(items), "items": items}


def daily_plan_section(wordbook_id: str | None = None) -> dict:
    """给「每日计划」用的错题概况。"""
    s = summary(wordbook_id)
    top = s["words"][:5]
    return {
        "wrong_words": s["counts"]["words"],
        "weak_words": s["counts"]["weak"],
        "low_sentences": s["counts"]["sentences"],
        "top": [{"word_id": w["word_id"], "headword": w["headword"], "lapses": w["lapses"]} for w in top],
    }
