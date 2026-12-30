"""学习队列编排与 FSRS 调度。

跟常见背词 App 的差别：评级来自答题结果（见 grading.py），
不是用户自评四个按钮，所以这里的 rating 是"已经算好的客观分"。

队列规则：
- 到期卡优先，且新学卡穿插在中间（避免一口气 45 个新词炸掉）
- 每张新词连续走 认词 -> 拼写 -> 回忆 三种题型，才算"学过一遍"
- 复习卡按 stability 决定考拼写还是考释义：记得牢的只考回忆，不牢的强制拼写
- 每日新词/复习配额按当天累计扣减，重复进入不会重新拿满配额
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
# 错题消错规则：最近连续答对 MASTERED_STREAK 次后离开错题本。
# 不用 stability 阈值（FSRS 对普通新错词连续答对数十次 stability 也仅约 2.1）。
MASTERED_STREAK = 3
# 新词三连豁免复习配额的最大作答次数：正常三连 3 次；答错重答允许到 6 次，
# 超过 6 次仍未收尾（recall/dictation）则按超出部分计入复习配额，防止无限重答。
MAX_TRIPLE_ANSWERS = 6

# 当日已完成错题重练的判定（与 mistakes.today_stats / practice_queue 共用）：
# - 今天之前创建的错题卡：今天答过一次即视为已练（当日不再重复下发）；
# - 今天新建的错题卡：首次作答是产生错题的“学新词”，今天再答一次才算已重练。
# 这样今天刚错的词仍可立即进入错题重练，而重练过的卡不会在当日队列里反复出现。
MISTAKE_DONE_TODAY = """(EXISTS (
    SELECT 1 FROM reviews rd WHERE rd.card_id = c.id
      AND date(rd.reviewed_at, 'localtime') = ?
      AND (
        date(c.created_at, 'localtime') != ?
        OR (SELECT COUNT(*) FROM reviews rd2 WHERE rd2.card_id = c.id
            AND date(rd2.reviewed_at, 'localtime') = ?) >= 2
      )
))"""


def _to_dt(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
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


def _local_today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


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


def today_used(wordbook_id: str) -> dict:
    """今天已经用掉的新词配额与复习配额（按本机日期，只统计仍在词本里的卡片）。"""
    day = _local_today()
    with db.get_db() as conn:
        new_row = conn.execute(
            """SELECT COUNT(*) AS n FROM cards c
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE c.wordbook_id = ? AND date(c.created_at, 'localtime') = ?""",
            (wordbook_id, day),
        ).fetchone()
        # 今日已用复习配额：
        # - 今天之前创建的卡：今天的每次作答都算复习；
        # - 今天新建的卡：若首答是认词（新词三连 recognize→spell→recall/dictation），
        #   三连期间的作答（含答错重答）都算学新词，直到第一次 recall/dictation
        #   完成三连后才计入；完成后的再次作答才消耗复习配额；
        #   若一直不做收尾，超过 MAX_TRIPLE_ANSWERS 次后按超出部分计入，防止无限重答；
        #   非新词三连创建的卡（如直接拼写产生的今日错题），首答后再次作答即计入。
        review_row = conn.execute(
            """SELECT COALESCE(SUM(CASE
                       WHEN date(created_at, 'localtime') != ? THEN cnt
                       WHEN first_mode = 'recognize' THEN
                           CASE WHEN done_id IS NULL THEN
                               CASE WHEN cnt > ? THEN cnt - ? ELSE 0 END
                           ELSE (SELECT COUNT(*) FROM reviews rx
                                 WHERE rx.card_id = t.card_id AND rx.id > t.done_id
                                   AND date(rx.reviewed_at, 'localtime') = ?)
                           END
                       ELSE MAX(cnt - 1, 0)
                   END), 0) AS n
               FROM (
                   SELECT c.id AS card_id, c.created_at AS created_at, COUNT(*) AS cnt,
                          (SELECT r0.mode FROM reviews r0 WHERE r0.card_id = c.id
                           ORDER BY r0.id ASC LIMIT 1) AS first_mode,
                          (SELECT r1.id FROM reviews r1
                           WHERE r1.card_id = c.id AND r1.mode IN ('recall', 'dictation')
                           ORDER BY r1.id ASC LIMIT 1) AS done_id
                   FROM reviews r
                   JOIN cards c ON c.id = r.card_id
                   JOIN wordbook_entries e
                        ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
                   WHERE c.wordbook_id = ?
                     AND date(r.reviewed_at, 'localtime') = ?
                   GROUP BY c.id, c.created_at
               ) t""",
            (day, MAX_TRIPLE_ANSWERS, MAX_TRIPLE_ANSWERS, day, wordbook_id, day),
        ).fetchone()
    return {"new": int(new_row["n"] or 0), "review": int(review_row["n"] or 0)}


def remaining_quota(wordbook_id: str, new_per_day: int, review_per_day: int) -> dict:
    """当天剩余配额：上限减去今日已用量，且不超过真实可学/到期数量。"""
    used = today_used(wordbook_id)
    due_now = _due_now_count(wordbook_id)
    unseen = new_count_default(wordbook_id)
    return {
        "new": max(0, min(unseen, new_per_day - used["new"])),
        "review": max(0, min(due_now, review_per_day - used["review"])),
        "new_used": used["new"],
        "review_used": used["review"],
        "due_now": due_now,
        "unseen": unseen,
    }


def _due_now_count(wordbook_id: str) -> int:
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS n FROM cards c
               JOIN wordbook_entries e
                    ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0 AND c.due <= ?""",
            (wordbook_id, _to_str(_iso_utc_now())),
        ).fetchone()
    return int(row["n"] or 0)


def _fetch_new(wordbook_id: str, limit: int, min_rank: int = 0) -> list:
    """取未学的新词。

    min_rank > 0 时跳过词频排名在它之前的超基础词
    （state / part / system 这种，大多数学习者早会了，不该占新词配额）。
    """
    with db.get_db() as conn:
        if min_rank > 0:
            return conn.execute(
                """SELECT e.word_id, w.headword,
                          COALESCE(e.trans_json, w.trans_json) AS trans_json,
                          COALESCE(e.pos_json, w.pos_json) AS pos_json,
                          COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                          COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                          w.freq_rank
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
            """SELECT e.word_id, w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      COALESCE(e.pos_json, w.pos_json) AS pos_json,
                      COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                      COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us,
                      w.freq_rank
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


def pick_mistake_mode(lapses: int | None, stability: float | None) -> str:
    """错题重练题型：反复遗忘（lapses>=2）强制拼写，其余按稳定度决定。

    /api/mistakes/queue 与 /api/queue?mode=mistakes 共用这一个判定，避免同卡不同题型。
    """
    if (lapses or 0) >= 2:
        return MODE_SPELL
    return pick_review_mode(stability)


def _fetch_mistake_cards(wordbook_id: str, limit: int) -> list:
    """有错误记录且尚未消错的复习卡，按错误次数/稳定度排序。

    与 mistakes.summary/practice_queue 共用同一消错条件：最近连续答对
    MASTERED_STREAK 次的词视为已掌握，不再进入错题队列；
    只返回仍在词本成员中的卡片（覆盖重导后旧卡不会出现）。
    """
    with db.get_db() as conn:
        return conn.execute(
            """SELECT c.*, w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      COALESCE(e.pos_json, w.pos_json) AS pos_json,
                      COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                      COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us
               FROM cards c
               JOIN words w ON w.id = c.word_id
               JOIN wordbook_entries e
                      ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0
                 AND EXISTS (SELECT 1 FROM reviews r WHERE r.card_id = c.id AND r.correct = 0)
                 AND NOT (
                     COALESCE((SELECT r2.correct FROM reviews r2 WHERE r2.card_id = c.id
                               ORDER BY r2.id DESC LIMIT 1), 0) = 1
                     AND COALESCE((SELECT r2.correct FROM reviews r2 WHERE r2.card_id = c.id
                                   ORDER BY r2.id DESC LIMIT 1 OFFSET 1), 0) = 1
                     AND COALESCE((SELECT r2.correct FROM reviews r2 WHERE r2.card_id = c.id
                                   ORDER BY r2.id DESC LIMIT 1 OFFSET 2), 0) = 1
                 )
                 AND NOT """ + MISTAKE_DONE_TODAY + """
               ORDER BY c.lapses DESC, c.difficulty DESC, c.id ASC
               LIMIT ?""",
            (wordbook_id, _local_today(), _local_today(), _local_today(), limit),
        ).fetchall()


def _fetch_due_sorted(wordbook_id: str, limit: int) -> list:
    """到期卡优先按稳定度低、错误次数多排序（只含仍在词本里的卡片）。"""
    with db.get_db() as conn:
        return conn.execute(
            """SELECT c.*, w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      COALESCE(e.pos_json, w.pos_json) AS pos_json,
                      COALESCE(NULLIF(e.ipa_uk, ''), w.ipa_uk) AS ipa_uk,
                      COALESCE(NULLIF(e.ipa_us, ''), w.ipa_us) AS ipa_us
               FROM cards c
               JOIN words w ON w.id = c.word_id
               JOIN wordbook_entries e
                      ON e.wordbook_id = c.wordbook_id AND e.word_id = c.word_id
               WHERE c.wordbook_id = ? AND c.suspended = 0 AND c.due <= ?
               ORDER BY COALESCE(c.stability, 0) ASC, c.lapses DESC, c.due ASC
               LIMIT ?""",
            (wordbook_id, _to_str(_iso_utc_now()), limit),
        ).fetchall()


def build_queue(
    wordbook_id: str, new_per_day: int, review_per_day: int,
    min_rank: int = 0, mode: str = QUEUE_MIXED, limit: int = 0,
    focus: str = "",
    new_cap: int | None = None, review_cap: int | None = None,
) -> list[QueueItem]:
    """组装今天的学习队列。

    mode:
      mixed    —— 到期复习 + 新词三连交错
      review   —— 只复习到期卡（按稳定度低优先）
      mistakes —— 只练错题卡（按 lapse 降序）
    focus: dictation 时新词三连改为「认词→拼写→听写」
    limit: >0 时截断总题量（每日计划预算用）
    new_cap / review_cap: 已由每日计划算好的当日剩余预算（None 表示按设置现算）
    """
    mode = mode if mode in (QUEUE_MIXED, QUEUE_REVIEW, QUEUE_MISTAKES) else QUEUE_MIXED

    if new_cap is None or review_cap is None:
        quota = remaining_quota(wordbook_id, new_per_day, review_per_day)
        if new_cap is None:
            new_cap = quota["new"]
        if review_cap is None:
            review_cap = quota["review"]

    if mode == QUEUE_MISTAKES:
        # 错题重练只受每日复习上限扣今日已用约束（不被"今日到期卡数"截断）
        used = today_used(wordbook_id)["review"]
        daily_left = max(0, review_per_day - used)
        cap = daily_left if review_cap is None else min(max(0, review_cap), daily_left)
        rows = _fetch_mistake_cards(wordbook_id, cap)
        items = [_item_from_card(r, pick_mistake_mode(r["lapses"], r["stability"])) for r in rows]
        return items[:limit] if limit > 0 else items

    if mode == QUEUE_REVIEW:
        rows = _fetch_due_sorted(wordbook_id, max(review_cap, 0))
        items = [_item_from_card(r, pick_review_mode(r["stability"])) for r in rows]
        return items[:limit] if limit > 0 else items

    reviews = _fetch_due_sorted(wordbook_id, max(review_cap, 0))
    fresh = _fetch_new(wordbook_id, limit=max(new_cap, 0), min_rank=min_rank)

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


def ensure_card(conn, wordbook_id: str, word_id: int) -> int:
    """取或建卡片，返回 card id。新词第一次作答前调用（并发安全）。"""
    row = conn.execute(
        "SELECT id FROM cards WHERE wordbook_id = ? AND word_id = ?",
        (wordbook_id, word_id),
    ).fetchone()
    if row:
        return int(row["id"])

    card = Card()
    conn.execute(
        """INSERT OR IGNORE INTO cards(wordbook_id, word_id, state, step, stability, difficulty,
                                       due, last_review, reps, lapses, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)""",
        (
            wordbook_id, word_id, int(card.state), card.step,
            card.stability, card.difficulty,
            _to_str(card.due), _to_str(card.last_review), db.utcnow(),
        ),
    )
    row = conn.execute(
        "SELECT id FROM cards WHERE wordbook_id = ? AND word_id = ?",
        (wordbook_id, word_id),
    ).fetchone()
    return int(row["id"])


def apply_review(
    wordbook_id: str,
    word_id: int,
    mode: str,
    rating: int,
    correct: bool,
    elapsed_ms: int,
    answer: str,
    client_token: str = "",
    attempt: dict | None = None,
) -> dict:
    """落一次评分：更新卡片 + 写 reviews + 写 attempts（同一事务）。

    client_token 非空且已存在时直接返回第一次的结果（幂等，不重复推进 FSRS）。
    attempt 为 {"prompt","expected","verdict","score","feedback"} 时与评分同成同败。
    """
    with db.get_db() as conn:
        if client_token:
            old = conn.execute(
                """SELECT r.id AS review_id, r.card_id, r.rating, r.correct,
                          c.state, c.stability, c.difficulty, c.due
                   FROM reviews r JOIN cards c ON c.id = r.card_id
                   WHERE r.client_token = ?""",
                (client_token,),
            ).fetchone()
            if old:
                return {
                    "card_id": int(old["card_id"]),
                    "review_id": int(old["review_id"]),
                    "state": int(old["state"]),
                    "stability": old["stability"],
                    "difficulty": old["difficulty"],
                    "due": old["due"],
                    "interval_days": _interval_days(_to_dt(old["due"])),
                    "rating": int(old["rating"]),
                    "correct": bool(old["correct"]),
                    "idempotent": True,
                }

        card_id = ensure_card(conn, wordbook_id, word_id)
        row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        updated = review_card(row, rating, elapsed_ms)

        reps = row["reps"] + 1
        lapses = row["lapses"] + (0 if correct else 1)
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
            """INSERT INTO reviews(card_id, rating, mode, correct, elapsed_ms, answer,
                                   reviewed_at, client_token)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (card_id, rating, mode, 1 if correct else 0, elapsed_ms, answer,
             db.utcnow(), client_token),
        )
        review_id = int(cur.lastrowid)

        if attempt is not None:
            conn.execute(
                """INSERT INTO attempts(review_id, kind, prompt, expected, answer,
                                        verdict, score, feedback_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    review_id, mode, str(attempt.get("prompt", word_id)),
                    str(attempt.get("expected", "")), answer,
                    str(attempt.get("verdict", "")), float(attempt.get("score", rating)),
                    json.dumps(attempt.get("feedback") or {}, ensure_ascii=False),
                    db.utcnow(),
                ),
            )

    return {
        "card_id": card_id,
        "review_id": review_id,
        "state": int(updated.state),
        "stability": updated.stability,
        "difficulty": updated.difficulty,
        "due": _to_str(updated.due),
        "interval_days": _interval_days(updated.due),
        "rating": rating,
        "correct": bool(correct),
        "idempotent": False,
    }


def _interval_days(due: datetime | None) -> float:
    if due is None:
        return 0.0
    delta = due - _iso_utc_now()
    return round(max(delta.total_seconds(), 0) / 86400, 2)


def _min_rank_setting() -> int:
    """跳过超基础词的阈值，从设置读，默认 1500。"""
    return db.get_int_setting("skip_below_rank", 1500)


def new_count_default(wordbook_id: str) -> int:
    return new_count(wordbook_id, _min_rank_setting())


def project_finish(wordbook_id: str, new_per_day: int) -> dict:
    """按当前配额估算学完还剩多少天；设置了考试日期时判断能否赶上。

    new_per_day<=0 或暂停新词时返回 days_to_first_pass=None（不显示"按 1/天"）。
    """
    remaining = new_count_default(wordbook_id)
    pause = db.get_setting("plan_pause_new", "0") == "1"
    per_day = max(int(new_per_day), 0)
    if pause or per_day <= 0:
        days: int | None = None
    elif remaining == 0:
        days = 0
    else:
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
        "fits": (days <= left) if (days is not None and left is not None) else None,
        "paused": bool(pause or per_day <= 0),
    }
