"""学习队列编排与 FSRS 调度。

跟常见背词 App 的差别：评级来自答题结果（见 grading.py），
不是用户自评四个按钮，所以这里的 rating 是"已经算好的客观分"。

队列规则：
- 到期卡优先，且新学卡穿插在中间（避免一口气 45 个新词炸掉）
- 每张新词连续走 认词 -> 拼写 -> 回忆 三种题型，才算"学过一遍"
- 复习卡按 stability 决定考拼写还是考释义：记得牢的只考回忆，不牢的强制拼写
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fsrs import Card, Rating, Scheduler, State

from . import db

# 单例调度器：参数用 FSRS 默认（FSRS-6 权重），desired_retention 0.9
_scheduler = Scheduler(desired_retention=0.9, enable_fuzzing=False)

MODE_RECOGNIZE = "recognize"
MODE_SPELL = "spell"
MODE_RECALL = "recall"
MODE_DICTATION = "dictation"

# 选练范围：mixed=到期+新词；review=只复习到期；mistakes=只练有错误记录的词
QUEUE_MIXED = "mixed"
QUEUE_REVIEW = "review"
QUEUE_MISTAKES = "mistakes"

_MODE_LABELS = {
    MODE_RECOGNIZE: "认词", MODE_SPELL: "拼写",
    MODE_RECALL: "释义回忆", MODE_DICTATION: "听写",
}

# stability 低于这个值（天）说明记得不牢，复习时强制拼写
WEAK_STABILITY = 5.0


def _to_dt(text: str | None) -> datetime | None:
    if not text:
        return None
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _to_str(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat(timespec="seconds")


def card_from_row(row) -> Card:
    return Card(
        card_id=row["id"],
        state=State(row["state"]),
        step=row["step"],
        stability=row["stability"],
        difficulty=row["difficulty"],
        due=_to_dt(row["due"]),
        last_review=_to_dt(row["last_review"]),
    )


def review_card(row, rating: int, elapsed_ms: int = 0) -> Card:
    """对一张卡评分，返回更新后的 Card（不落库）。"""
    card = card_from_row(row)
    new_card, _log = _scheduler.review_card(
        card, Rating(rating), review_duration=elapsed_ms or None
    )
    return new_card


@dataclass
class QueueItem:
    card_id: int
    word_id: int
    mode: str
    headword: str
    trans: list[str]
    pos: list[str]
    ipa_uk: str | None
    ipa_us: str | None
    is_new: bool
    stability: float | None


def _iso_utc_now() -> datetime:
    return datetime.now(timezone.utc)


def due_count(wordbook_id: str) -> int:
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS n FROM cards
               WHERE wordbook_id = ? AND suspended = 0 AND due <= ?""",
            (wordbook_id, _to_str(_iso_utc_now())),
        ).fetchone()
    return int(row["n"])


def new_count(wordbook_id: str, min_rank: int = 0) -> int:
    """词本里还没有卡片 = 未学。min_rank 与取新词时保持同一口径。"""
    with db.get_db() as conn:
        if min_rank > 0:
            row = conn.execute(
                """SELECT COUNT(*) AS n FROM wordbook_entries e
                   JOIN words w ON w.id = e.word_id
                   LEFT JOIN cards c ON c.word_id = e.word_id
                        AND c.wordbook_id = e.wordbook_id
                   WHERE e.wordbook_id = ? AND c.id IS NULL
                     AND (w.freq_rank IS NULL OR w.freq_rank >= ?)""",
                (wordbook_id, min_rank),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT COUNT(*) AS n FROM wordbook_entries e
                   LEFT JOIN cards c ON c.word_id = e.word_id
                        AND c.wordbook_id = e.wordbook_id
                   WHERE e.wordbook_id = ? AND c.id IS NULL""",
                (wordbook_id,),
            ).fetchone()
    return int(row["n"])


def today_reviewed() -> int:
    """今天已经作答的次数（含同一词的多次）。"""
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM reviews WHERE date(reviewed_at, 'localtime') = ?",
            (datetime.now().strftime("%Y-%m-%d"),),
        ).fetchone()
    return int(row["n"])


def _fetch_cards(wordbook_id: str, due_only: bool, limit: int) -> list:
    where = "c.wordbook_id = ? AND c.suspended = 0"
    params: list = [wordbook_id]
    if due_only:
        where += " AND c.due <= ?"
        params.append(_to_str(_iso_utc_now()))
    params.append(limit)
    with db.get_db() as conn:
        return conn.execute(
            f"""SELECT c.*, w.headword, w.trans_json, w.pos_json, w.ipa_uk, w.ipa_us
                FROM cards c JOIN words w ON w.id = c.word_id
                WHERE {where}
                ORDER BY c.due ASC
                LIMIT ?""",
            params,
        ).fetchall()


def _fetch_new(wordbook_id: str, limit: int, min_rank: int = 0) -> list:
    """取未学的新词。

    min_rank > 0 时跳过词频排名在它之前的超基础词
    （state / part / system 这种，大多数学习者早会了，不该占新词配额）。
    """
    with db.get_db() as conn:
        if min_rank > 0:
            return conn.execute(
                """SELECT e.word_id, w.headword, w.trans_json, w.pos_json,
                          w.ipa_uk, w.ipa_us, w.freq_rank
                   FROM wordbook_entries e
                   JOIN words w ON w.id = e.word_id
                   LEFT JOIN cards c ON c.word_id = e.word_id
                        AND c.wordbook_id = e.wordbook_id
                   WHERE e.wordbook_id = ? AND c.id IS NULL
                     AND (w.freq_rank IS NULL OR w.freq_rank >= ?)
                   ORDER BY e.seq ASC
                   LIMIT ?""",
                (wordbook_id, min_rank, limit),
            ).fetchall()
        return conn.execute(
            """SELECT e.word_id, w.headword, w.trans_json, w.pos_json,
                      w.ipa_uk, w.ipa_us, w.freq_rank
               FROM wordbook_entries e
               JOIN words w ON w.id = e.word_id
               LEFT JOIN cards c ON c.word_id = e.word_id AND c.wordbook_id = e.wordbook_id
               WHERE e.wordbook_id = ? AND c.id IS NULL
               ORDER BY e.seq ASC
               LIMIT ?""",
            (wordbook_id, limit),
        ).fetchall()


def _item_from_card(row, mode: str) -> QueueItem:
    return QueueItem(
        card_id=row["id"],
        word_id=row["word_id"],
        mode=mode,
        headword=row["headword"],
        trans=json.loads(row["trans_json"] or "[]"),
        pos=json.loads(row["pos_json"] or "[]"),
        ipa_uk=row["ipa_uk"],
        ipa_us=row["ipa_us"],
        is_new=False,
        stability=row["stability"],
    )


def pick_review_mode(stability: float | None) -> str:
    """记得牢 -> 只考中文回忆；记不牢 -> 强制拼写（最难的一关）。"""
    if stability is None or stability < WEAK_STABILITY:
        return MODE_SPELL
    return MODE_RECALL


def _fetch_mistake_cards(wordbook_id: str, limit: int) -> list:
    """有错误记录或 lapse 的复习卡，按错误次数/稳定度排序。"""
    with db.get_db() as conn:
        return conn.execute(
            """SELECT c.*, w.headword, w.trans_json, w.pos_json, w.ipa_uk, w.ipa_us
               FROM cards c JOIN words w ON w.id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0
                 AND (c.lapses > 0 OR EXISTS (
                      SELECT 1 FROM reviews r WHERE r.card_id = c.id AND r.correct = 0))
               ORDER BY c.lapses DESC, c.difficulty DESC, c.id ASC
               LIMIT ?""",
            (wordbook_id, limit),
        ).fetchall()


def _fetch_due_sorted(wordbook_id: str, limit: int) -> list:
    """到期卡优先按稳定度低、错误次数多排序。"""
    with db.get_db() as conn:
        return conn.execute(
            """SELECT c.*, w.headword, w.trans_json, w.pos_json, w.ipa_uk, w.ipa_us
               FROM cards c JOIN words w ON w.id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0 AND c.due <= ?
               ORDER BY COALESCE(c.stability, 0) ASC, c.lapses DESC, c.due ASC
               LIMIT ?""",
            (wordbook_id, _to_str(_iso_utc_now()), limit),
        ).fetchall()


def build_queue(
    wordbook_id: str, new_per_day: int, review_per_day: int,
    min_rank: int = 0, mode: str = QUEUE_MIXED, limit: int = 0,
    focus: str = "",
) -> list[QueueItem]:
    """组装今天的学习队列。

    mode:
      mixed    —— 到期复习 + 新词三连交错
      review   —— 只复习到期卡（按稳定度低优先）
      mistakes —— 只练错题卡（按 lapse 降序）
    focus: dictation 时新词三连改为「认词→拼写→听写」
    limit: >0 时截断总题量（每日计划预算用）
    """
    mode = mode if mode in (QUEUE_MIXED, QUEUE_REVIEW, QUEUE_MISTAKES) else QUEUE_MIXED

    if mode == QUEUE_MISTAKES:
        rows = _fetch_mistake_cards(wordbook_id, max(review_per_day, 20))
        items = [_item_from_card(r, pick_review_mode(r["stability"])) for r in rows]
        return items[:limit] if limit > 0 else items

    if mode == QUEUE_REVIEW:
        rows = _fetch_due_sorted(wordbook_id, max(review_per_day, 0))
        items = [_item_from_card(r, pick_review_mode(r["stability"])) for r in rows]
        return items[:limit] if limit > 0 else items

    reviews = _fetch_due_sorted(wordbook_id, max(review_per_day, 0))
    fresh = _fetch_new(wordbook_id, limit=max(new_per_day, 0), min_rank=min_rank)

    rev_items = [_item_from_card(r, pick_review_mode(r["stability"])) for r in reviews]

    use_dictation = focus == "dictation"
    new_group: list[QueueItem] = []
    for r in fresh:
        base = dict(
            card_id=0,
            word_id=r["word_id"],
            headword=r["headword"],
            trans=json.loads(r["trans_json"] or "[]"),
            pos=json.loads(r["pos_json"] or "[]"),
            ipa_uk=r["ipa_uk"],
            ipa_us=r["ipa_us"],
            is_new=True,
            stability=None,
        )
        new_group.append(QueueItem(mode=MODE_RECOGNIZE, **base))
        new_group.append(QueueItem(mode=MODE_SPELL, **base))
        new_group.append(QueueItem(mode=MODE_DICTATION if use_dictation else MODE_RECALL, **base))

    if not rev_items:
        out = new_group
    elif not new_group:
        out = rev_items
    else:
        per_group = max(len(rev_items) // max(len(fresh), 1), 1)
        out = []
        gi = 0
        for i, item in enumerate(rev_items, 1):
            out.append(item)
            if i % per_group == 0 and gi < len(fresh):
                out.extend(new_group[gi * 3:(gi + 1) * 3])
                gi += 1
        out.extend(new_group[gi * 3:])
    return out[:limit] if limit > 0 else out


def build_queue_default(
    wordbook_id: str, new_per_day: int, review_per_day: int,
    mode: str = QUEUE_MIXED, limit: int = 0,
) -> list[QueueItem]:
    focus = db.get_setting("plan_focus", "mixed")
    effective_new = new_per_day
    if db.get_setting("plan_pause_new", "0") == "1" and mode == QUEUE_MIXED:
        effective_new = 0
    return build_queue(
        wordbook_id, effective_new, review_per_day,
        _min_rank_setting(), mode=mode, limit=limit, focus=focus,
    )


def mistake_word_ids(wordbook_id: str) -> set[int]:
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT c.word_id FROM cards c
               WHERE c.wordbook_id = ? AND c.suspended = 0
                 AND (c.lapses > 0 OR EXISTS (
                      SELECT 1 FROM reviews r WHERE r.card_id = c.id AND r.correct = 0))""",
            (wordbook_id,),
        ).fetchall()
    return {int(r["word_id"]) for r in rows}


def ensure_card(conn, wordbook_id: str, word_id: int) -> int:
    """取或建卡片，返回 card id。新词第一次作答前调用。"""
    now = _iso_utc_now()
    row = conn.execute(
        "SELECT id FROM cards WHERE wordbook_id = ? AND word_id = ?",
        (wordbook_id, word_id),
    ).fetchone()
    if row:
        return int(row["id"])

    card = Card()
    cur = conn.execute(
        """INSERT INTO cards(wordbook_id, word_id, state, step, stability, difficulty,
                             due, last_review, reps, lapses, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)""",
        (
            wordbook_id, word_id, int(card.state), card.step,
            card.stability, card.difficulty,
            _to_str(card.due), _to_str(card.last_review), db.utcnow(),
        ),
    )
    return int(cur.lastrowid)


def apply_review(
    wordbook_id: str,
    word_id: int,
    mode: str,
    rating: int,
    correct: bool,
    elapsed_ms: int,
    answer: str,
) -> dict:
    """落一次评分：更新卡片 + 写 reviews 表。"""
    with db.get_db() as conn:
        card_id = ensure_card(conn, wordbook_id, word_id)
        row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        updated = review_card(row, rating, elapsed_ms)

        reps = row["reps"] + 1
        lapses = row["lapses"] + (1 if rating == 1 else 0)
        conn.execute(
            """UPDATE cards SET state=?, step=?, stability=?, difficulty=?,
                               due=?, last_review=?, reps=?, lapses=?
               WHERE id=?""",
            (
                int(updated.state), updated.step, updated.stability, updated.difficulty,
                _to_str(updated.due), _to_str(updated.last_review), reps, lapses, card_id,
            ),
        )
        cur = conn.execute(
            """INSERT INTO reviews(card_id, rating, mode, correct, elapsed_ms, answer, reviewed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (card_id, rating, mode, 1 if correct else 0, elapsed_ms, answer, db.utcnow()),
        )
        review_id = int(cur.lastrowid)

        # 复习日志也用 fsrs 的 ReviewLog 留档，将来可跑参数优化
        _log_row = conn.execute(
            """INSERT INTO attempts(kind, prompt, expected, answer, verdict, score, created_at)
               VALUES (?, ?, '', ?, ?, ?, ?)""",
            (mode, str(word_id), answer,
             "correct" if correct else "wrong", float(rating), db.utcnow()),
        )

    return {
        "card_id": card_id,
        "review_id": review_id,
        "attempt_id": int(_log_row.lastrowid),
        "state": int(updated.state),
        "stability": updated.stability,
        "difficulty": updated.difficulty,
        "due": _to_str(updated.due),
        "interval_days": _interval_days(updated.due),
    }


def _interval_days(due: datetime | None) -> float:
    if due is None:
        return 0.0
    delta = due - _iso_utc_now()
    return round(max(delta.total_seconds(), 0) / 86400, 2)


def retrievability(stability: float | None, last_review: str | None) -> float | None:
    """给前端一个"还记得多少"的百分比，画掌握度用。"""
    if not stability or not last_review:
        return None
    card = Card(stability=stability, last_review=_to_dt(last_review), due=_iso_utc_now())
    try:
        return round(_scheduler.get_card_retrievability(card), 3)
    except Exception:
        return None


def _min_rank_setting() -> int:
    """跳过超基础词的阈值，从设置读，默认 1500。"""
    return db.get_int_setting("skip_below_rank", 1500)


def new_count_default(wordbook_id: str) -> int:
    return new_count(wordbook_id, _min_rank_setting())


def project_finish(wordbook_id: str, new_per_day: int) -> dict:
    """按当前配额估算学完还剩多少天；设置了考试日期时判断能否赶上。"""
    remaining = new_count_default(wordbook_id)
    per_day = max(new_per_day, 1)
    days = remaining // per_day + (1 if remaining % per_day else 0)
    left: int | None = None
    exam_text = db.get_setting("exam_date", "")
    if exam_text:
        try:
            exam = datetime.strptime(exam_text, "%Y-%m-%d").date()
            left = (exam - datetime.now().date()).days
        except ValueError:
            left = None
    return {
        "remaining": remaining,
        "new_per_day": per_day,
        "days_to_first_pass": days,
        "days_until_exam": left,
        "fits": (days <= left) if left is not None else None,
    }
