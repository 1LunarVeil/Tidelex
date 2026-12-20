"""错题本：聚合拼写错词、漏义项、反复 lapse 词、低分句子，并提供专项重练。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from . import db, scheduler


def _wordbook() -> str:
    return db.get_setting("active_wordbook", "kaoyan-5500")


def summary(wordbook_id: str | None = None) -> dict:
    wb = wordbook_id or _wordbook()
    with db.get_db() as conn:
        # 反复出错的词：lapses > 0 且按 lapses 降序
        rows = conn.execute(
            """SELECT w.id, w.headword, w.trans_json, w.ipa_uk, w.exchange,
                      c.lapses, c.reps, c.stability, c.difficulty, c.due,
                      c.id AS card_id,
                      (SELECT COUNT(*) FROM reviews r WHERE r.card_id = c.id AND r.correct = 0) AS wrong_times,
                      (SELECT answer FROM reviews r WHERE r.card_id = c.id AND r.correct = 0
                       ORDER BY r.id DESC LIMIT 1) AS last_wrong_answer,
                      (SELECT mode FROM reviews r WHERE r.card_id = c.id AND r.correct = 0
                       ORDER BY r.id DESC LIMIT 1) AS last_wrong_mode
               FROM cards c JOIN words w ON w.id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0
                 AND (c.lapses > 0 OR EXISTS (
                      SELECT 1 FROM reviews r WHERE r.card_id = c.id AND r.correct = 0))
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

        # 漏义项：释义回忆题部分正确（verdict=partial/near）的最近记录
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

        # 不熟词（低频回忆/低稳定度，尚未进入 lapse 的）
        weak_rows = conn.execute(
            """SELECT w.id, w.headword, w.trans_json, c.stability, c.lapses, c.reps
               FROM cards c JOIN words w ON w.id = c.word_id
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

        # 漏义项词：最近 recall 题 verdict 在 (partial, near) 的
        attempt_rows = conn.execute(
            """SELECT prompt, answer, verdict, created_at FROM attempts
               WHERE kind = 'recall' AND verdict IN ('partial', 'near')
               ORDER BY id DESC LIMIT 80"""
        ).fetchall()
        missed = [{
            "word_id": int(r["prompt"]) if str(r["prompt"]).isdigit() else None,
            "answer": r["answer"], "verdict": r["verdict"], "at": r["created_at"],
        } for r in attempt_rows]

    return {
        "wordbook_id": wb,
        "words": words,
        "weak": weak,
        "sentences": sentences,
        "missed_senses": missed,
        "counts": {
            "words": len(words),
            "weak": len(weak),
            "sentences": len(sentences),
            "missed_senses": len(missed),
        },
    }


def practice_queue(wordbook_id: str | None = None, limit: int = 20) -> dict:
    """错题专项练习队列：把错词按卡片重练（拼写/回忆），按错误次数排序。"""
    wb = wordbook_id or _wordbook()
    limit = max(1, min(int(limit), 60))
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT c.*, w.headword, w.trans_json, w.pos_json, w.ipa_uk, w.ipa_us,
                      c.lapses, c.stability
               FROM cards c JOIN words w ON w.id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0
                 AND (c.lapses > 0 OR EXISTS (
                      SELECT 1 FROM reviews r WHERE r.card_id = c.id AND r.correct = 0))
               ORDER BY c.lapses DESC, c.difficulty DESC, c.id ASC
               LIMIT ?""",
            (wb, limit),
        ).fetchall()
    items = []
    for r in rows:
        mode = scheduler.MODE_SPELL if (r["lapses"] or 0) >= 2 else (
            scheduler.MODE_RECALL if (r["stability"] or 0) >= scheduler.WEAK_STABILITY
            else scheduler.MODE_SPELL
        )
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
        "wrong_words": len(s["words"]),
        "weak_words": len(s["weak"]),
        "low_sentences": len(s["sentences"]),
        "top": [{"word_id": w["word_id"], "headword": w["headword"], "lapses": w["lapses"]} for w in top],
    }
