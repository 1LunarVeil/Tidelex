"""学习计划：智能每日计划（规则版）与反馈驱动的计划调整。

AI 与规则都只产出「调整建议」，必须由用户确认后才写入 settings；
支持一键撤销（恢复 before_json）。每日调整次数受限（默认 2 次）。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from . import analytics, config, db, scheduler

MAX_ADJUST_PER_DAY = 2

FOCUS_LABELS = {
    "mixed": "混合学习",
    "review": "复习巩固",
    "mistakes": "错题专项",
    "sentences": "长难句强化",
    "dictation": "听写训练",
}

# 常见词根词缀/首字母提示模板（无 AI 时的本地提示）
ROOT_HINTS = [
    ("tion", "以 -tion 结尾：通常是名词后缀"),
    ("sion", "以 -sion 结尾：通常是名词后缀"),
    ("ment", "以 -ment 结尾：名词后缀"),
    ("able", "以 -able 结尾：形容词后缀，'可…的'"),
    ("ible", "以 -ible 结尾：形容词后缀，'可…的'"),
    ("ive", "以 -ive 结尾：形容词后缀"),
    ("ous", "以 -ous 结尾：形容词后缀"),
    ("ize", "以 -ize 结尾：动词后缀"),
    ("ify", "以 -ify 结尾：动词后缀"),
]


def _plan_from_settings() -> dict:
    return {
        "new_per_day": db.get_int_setting("new_per_day", 45),
        "review_per_day": db.get_int_setting("review_per_day", 150),
        "daily_minutes": db.get_int_setting("daily_minutes", 60),
        "focus": db.get_setting("plan_focus", "mixed"),
        "pause_new": db.get_setting("plan_pause_new", "0") == "1",
    }


def _recent_snapshot(wordbook_id: str | None = None) -> dict:
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    overview = analytics.overview(wb)
    modes = analytics.mode_breakdown(7)
    today = analytics.daily_activity(3)
    today_reviews = sum(d["reviews"] for d in today)
    today_wrong = sum(d["wrong"] for d in today)
    accuracy = round((today_reviews - today_wrong) / today_reviews * 100, 1) if today_reviews else None
    return {
        "wordbook_id": wb,
        "due": overview["due"],
        "unseen": overview["unseen"],
        "learned": overview["learned"],
        "total": overview["total"],
        "streak": overview["streak"],
        "last3_reviews": today_reviews,
        "last3_wrong": today_wrong,
        "last3_accuracy": accuracy,
        "modes": modes,
    }


def build_daily_plan(wordbook_id: str | None = None, available_minutes: int | None = None) -> dict:
    """根据到期量、剩余词数、最近正确率与可用时长生成任务卡。"""
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    plan = _plan_from_settings()
    snap = _recent_snapshot(wb)
    minutes = available_minutes or plan["daily_minutes"] or 60

    # 每条任务的经验耗时（秒）
    per_word_review = 22
    per_new_word = 100      # 新词三连：认词+拼写+回忆
    per_sentence = 180
    per_dictation = 30

    due_cap = min(snap["due"], plan["review_per_day"])
    new_cap = 0 if plan["pause_new"] else min(snap["unseen"], plan["new_per_day"])
    accuracy = snap["last3_accuracy"]
    reason_bits: list[str] = []

    # 最近正确率偏低：压缩新词、优先复习
    if accuracy is not None and accuracy < 60 and snap["last3_reviews"] >= 10:
        new_cap = int(new_cap * 0.6)
        reason_bits.append("近三天正确率偏低，已减少新词并保留复习")
    if plan["focus"] == "review":
        new_cap = int(new_cap * 0.5)
    elif plan["focus"] == "mistakes":
        new_cap = 0
    elif plan["focus"] in ("dictation", "sentences"):
        new_cap = int(new_cap * 0.5)

    budget_sec = max(60, minutes * 60)
    remaining_sec = budget_sec
    sentences = 0
    dictation = 0
    if plan["focus"] == "sentences":
        sentences = min(5, max(1, int(remaining_sec * 0.4 // per_sentence)))
        remaining_sec -= sentences * per_sentence
    elif plan["focus"] == "dictation":
        dictation = min(20, max(1, int(remaining_sec * 0.4 // per_dictation)))
        remaining_sec -= dictation * per_dictation

    # 先安排到期复习，再用剩余时间安排新词；任务估算与可用时长保持一致
    due = min(due_cap, max(0, int(remaining_sec // per_word_review)))
    remaining_sec -= due * per_word_review
    if due < due_cap:
        reason_bits.append("时长有限，已压缩复习量")
    new = min(new_cap, max(0, int(remaining_sec // per_new_word)))
    remaining_sec -= new * per_new_word
    if new < new_cap and new_cap > 0:
        reason_bits.append("时长有限，已压缩新词量")

    if plan["focus"] in ("mixed", "sentences") and sentences == 0:
        sentences = min(5, max(0, int(remaining_sec // per_sentence)))
        remaining_sec -= sentences * per_sentence
    if plan["focus"] in ("mixed", "dictation") and dictation == 0:
        dictation = min(10, max(0, int(remaining_sec // per_dictation)))
        remaining_sec -= dictation * per_dictation

    def est(count: int, seconds: int) -> int:
        return max(1, round(count * seconds / 60)) if count > 0 else 0

    tasks = [
        {"key": "review", "label": "复习到期词", "count": due, "unit": "词", "estimate_min": est(due, per_word_review)},
        {"key": "new", "label": "学习新词", "count": new, "unit": "词", "estimate_min": est(new, per_new_word)},
        {"key": "sentences", "label": "长难句翻译", "count": sentences, "unit": "句", "estimate_min": est(sentences, per_sentence)},
        {"key": "dictation", "label": "听写训练", "count": dictation, "unit": "词", "estimate_min": est(dictation, per_dictation)},
    ]
    tasks = [t for t in tasks if t["count"] > 0] or [
        {"key": "review", "label": "复习到期词", "count": 0, "unit": "词", "estimate_min": 0}
    ]
    total_min = sum(t["estimate_min"] for t in tasks)
    return {
        "date": db.local_date(),
        "wordbook_id": wb,
        "available_minutes": minutes,
        "focus": plan["focus"],
        "focus_label": FOCUS_LABELS.get(plan["focus"], "混合学习"),
        "pause_new": plan["pause_new"],
        "new_per_day": plan["new_per_day"],
        "review_per_day": plan["review_per_day"],
        "tasks": tasks,
        "total_minutes": total_min,
        "due": snap["due"],
        "unseen": snap["unseen"],
        "streak": snap["streak"],
        "accuracy": accuracy,
        "reason": "；".join(reason_bits) or "按当前节奏安排",
    }


def update_plan_settings(
    new_per_day: int, review_per_day: int, daily_minutes: int,
    focus: str = "mixed", pause_new: bool = False,
) -> dict:
    """用户手动制定计划：直接校验并保存设置，不受 AI 调整每日次数限制。"""
    if not isinstance(new_per_day, int) or not 0 <= new_per_day <= 120:
        raise ValueError("每天新词上限应在 0–120 之间")
    if not isinstance(review_per_day, int) or not 0 <= review_per_day <= 400:
        raise ValueError("每天复习上限应在 0–400 之间")
    if not isinstance(daily_minutes, int) or not 5 <= daily_minutes <= 240:
        raise ValueError("每日可用分钟应在 5–240 之间")
    if focus not in FOCUS_LABELS:
        raise ValueError("学习重点不在可选范围内")
    db.set_setting("new_per_day", str(new_per_day))
    db.set_setting("review_per_day", str(review_per_day))
    db.set_setting("daily_minutes", str(daily_minutes))
    db.set_setting("plan_focus", focus)
    db.set_setting("plan_pause_new", "1" if pause_new else "0")
    plan = build_daily_plan()
    save_daily_plan(plan, source="manual")
    return plan


def save_daily_plan(plan: dict, source: str = "rule") -> None:
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO daily_plans(date, plan_json, source, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(date) DO UPDATE SET plan_json = excluded.plan_json,
                 source = excluded.source, updated_at = excluded.updated_at""",
            (plan["date"], json.dumps(plan, ensure_ascii=False), source, db.utcnow()),
        )


def get_daily_plan() -> dict | None:
    day = db.local_date()
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM daily_plans WHERE date = ?", (day,)).fetchone()
    if not row:
        return None
    try:
        data = json.loads(row["plan_json"])
        data["source"] = row["source"]
        return data
    except json.JSONDecodeError:
        return None


# ---- 反馈与规则引擎 ----

def add_feedback(
    source: str, content: str = "", mood: int | None = None,
    available_minutes: int | None = None, target_type: str = "",
    target_id: str = "", tags: list[str] | None = None,
) -> dict:
    now = db.utcnow()
    with db.get_db() as conn:
        cur = conn.execute(
            """INSERT INTO feedback(created_at, local_date, source, target_type, target_id,
                                    content, mood, available_minutes, tags)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                now, db.local_date(), source[:40], target_type[:40], str(target_id)[:80],
                (content or "")[:1000], mood, available_minutes, ",".join(tags or []),
            ),
        )
        fid = int(cur.lastrowid)
    return {"id": fid, "created_at": now}


def recent_feedback(days: int = 7) -> list[dict]:
    start = (datetime.now().date() - timedelta(days=days - 1)).isoformat()
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM feedback WHERE local_date >= ? ORDER BY id DESC", (start,)
        ).fetchall()
    return [dict(r) for r in rows]


def _adjustments_today() -> int:
    day = db.local_date()
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM plan_adjustments WHERE date = ? AND status IN ('applied','pending')",
            (day,),
        ).fetchone()
    return int(row["n"])


def _suggest_rule(feedback_text: str, mood: int | None, available_minutes: int | None) -> dict:
    """规则引擎：根据反馈与最近数据给出调整建议。"""
    plan = _plan_from_settings()
    snap = _recent_snapshot()
    changes = {
        "new_per_day": plan["new_per_day"],
        "review_per_day": plan["review_per_day"],
        "daily_minutes": plan["daily_minutes"],
        "focus": plan["focus"],
        "pause_new": plan["pause_new"],
    }
    reasons: list[str] = []

    fb = recent_feedback(3)
    low_mood_streak = 0
    for item in fb[:2]:
        if item.get("mood") is not None and int(item["mood"]) <= 2:
            low_mood_streak += 1
        else:
            break
    if low_mood_streak >= 2:
        changes["pause_new"] = True
        changes["focus"] = "review"
        reasons.append("连续两次状态偏低：暂停新词，先巩固复习与错题")

    if snap["last3_reviews"] >= 10 and snap["last3_accuracy"] is not None and snap["last3_accuracy"] < 60:
        changes["pause_new"] = True
        changes["focus"] = "review"
        changes["new_per_day"] = max(0, int(plan["new_per_day"] * 0.5))
        reasons.append("近三日正确率明显偏低：暂停新词并增加复习")

    tag_counter: dict[str, int] = {}
    for item in fb:
        for t in (item.get("tags") or "").split(","):
            if t.strip():
                tag_counter[t.strip()] = tag_counter.get(t.strip(), 0) + 1
    if tag_counter.get("hard", 0) >= 2 or tag_counter.get("example", 0) >= 2:
        changes["new_per_day"] = max(5, int(plan["new_per_day"] * 0.7))
        changes["focus"] = "mistakes" if tag_counter.get("hard", 0) >= 2 else "mixed"
        reasons.append("反馈集中在太难/看不懂例句：降低新词量并加强错题与例句复习")

    if available_minutes and available_minutes < plan["daily_minutes"]:
        ratio = max(0.3, available_minutes / max(plan["daily_minutes"], 1))
        changes["new_per_day"] = max(0, int(changes["new_per_day"] * ratio))
        changes["review_per_day"] = max(10, int(changes["review_per_day"] * ratio))
        reasons.append(f"可用时长降至 {available_minutes} 分钟：按比例压缩任务量")
    if available_minutes:
        changes["daily_minutes"] = available_minutes

    text = (feedback_text or "").lower()
    if any(k in text for k in ("阅读", "长难句", "看不懂句子", "句子")):
        changes["focus"] = "sentences"
        reasons.append("反馈提到阅读/长难句困难：加入长难句专项")
    if any(k in text for k in ("听写", "听力", "听不出")):
        changes["focus"] = "dictation"
        reasons.append("反馈提到听力困难：加入听写训练")
    if any(k in text for k in ("没时间", "太忙", "时间少", "加班")):
        changes["new_per_day"] = max(0, int(changes["new_per_day"] * 0.5))
        reasons.append("时间紧张：新词量减半")

    if mood is not None and mood <= 2 and not reasons:
        changes["new_per_day"] = max(0, int(plan["new_per_day"] * 0.7))
        reasons.append("状态较低：先减量，保持连续学习")

    changed = (
        changes["new_per_day"] != plan["new_per_day"]
        or changes["review_per_day"] != plan["review_per_day"]
        or changes["daily_minutes"] != plan["daily_minutes"]
        or changes["focus"] != plan["focus"]
        or changes["pause_new"] != plan["pause_new"]
    )
    if not changed:
        changes = dict(plan)
    return {
        "need_adjust": changed,
        "reason": "；".join(reasons) or "当前节奏合适，暂不需要调整",
        "changes": changes,
        "engine": "rule",
        "model": "",
    }


def _analyze_with_ai_if_possible(feedback_text: str, mood: int | None, available_minutes: int | None) -> dict:
    from .ai import prompts

    ai_plan = _plan_from_settings()
    snap = _recent_snapshot()
    res = prompts.analyze_feedback(ai_plan, snap, feedback_text, mood, available_minutes)
    if res is None:
        return _suggest_rule(feedback_text, mood, available_minutes)
    plan = _plan_from_settings()
    changes = {
        "new_per_day": res["changes"]["new_per_day"] if res["changes"]["new_per_day"] is not None else plan["new_per_day"],
        "review_per_day": res["changes"]["review_per_day"] if res["changes"]["review_per_day"] is not None else plan["review_per_day"],
        "daily_minutes": res["changes"]["daily_minutes"] if res["changes"]["daily_minutes"] is not None else plan["daily_minutes"],
        "focus": res["changes"]["focus"],
        "pause_new": bool(res["changes"]["pause_new"]),
    }
    # 安全边界：即使模型输出异常，也不允许把参数推到不合理范围
    changes["new_per_day"] = max(0, min(120, int(changes["new_per_day"])))
    changes["review_per_day"] = max(0, min(400, int(changes["review_per_day"])))
    changes["daily_minutes"] = max(10, min(240, int(changes["daily_minutes"])))
    if not res["need_adjust"]:
        changes = dict(plan)
    return {
        "need_adjust": bool(res["need_adjust"]),
        "reason": res["reason"] or "AI 认为当前节奏合适",
        "changes": changes,
        "engine": "ai",
        "model": res.get("model", ""),
    }


def propose_adjustment(
    content: str = "", mood: int | None = None, available_minutes: int | None = None,
    source: str = "checkin", target_type: str = "", target_id: str = "",
    tags: list[str] | None = None, use_ai: bool = True,
) -> dict:
    """记录反馈并生成一条待确认的调整建议（不修改设置）。"""
    if _adjustments_today() >= MAX_ADJUST_PER_DAY:
        raise ValueError(f"今天已经调整过 {MAX_ADJUST_PER_DAY} 次计划，明天再来")

    fb = add_feedback(source, content, mood, available_minutes, target_type, target_id, tags)
    before = _plan_from_settings()

    if use_ai:
        suggestion = _analyze_with_ai_if_possible(content, mood, available_minutes)
    else:
        suggestion = _suggest_rule(content, mood, available_minutes)

    after = suggestion["changes"] if suggestion.get("need_adjust") else dict(before)
    now = db.utcnow()
    with db.get_db() as conn:
        cur = conn.execute(
            """INSERT INTO plan_adjustments(date, before_json, after_json, reason, engine, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
            (
                db.local_date(), json.dumps(before, ensure_ascii=False),
                json.dumps(after, ensure_ascii=False), suggestion["reason"],
                suggestion.get("engine", "rule"), now,
            ),
        )
        aid = int(cur.lastrowid)
    return {
        "id": aid,
        "feedback_id": fb["id"],
        "before": before,
        "after": after,
        "changes": _diff(before, after),
        "reason": suggestion["reason"],
        "engine": suggestion.get("engine", "rule"),
        "model": suggestion.get("model", ""),
        "need_adjust": bool(suggestion.get("need_adjust")),
        "status": "pending",
        "max_per_day": MAX_ADJUST_PER_DAY,
        "used_today": _adjustments_today(),
    }


def _diff(before: dict, after: dict) -> list[dict]:
    out = []
    labels = {
        "new_per_day": "每天新词上限",
        "review_per_day": "每天复习上限",
        "daily_minutes": "每日可用分钟",
        "focus": "学习重点",
        "pause_new": "暂停新词",
    }
    for key, label in labels.items():
        if before.get(key) != after.get(key):
            b = before.get(key)
            a = after.get(key)
            if key == "focus":
                b = FOCUS_LABELS.get(str(b), str(b))
                a = FOCUS_LABELS.get(str(a), str(a))
            elif key == "pause_new":
                b = "是" if b else "否"
                a = "是" if a else "否"
            out.append({"key": key, "label": label, "before": b, "after": a})
    return out


def _apply_plan(plan: dict) -> None:
    db.set_setting("new_per_day", str(int(plan["new_per_day"])))
    db.set_setting("review_per_day", str(int(plan["review_per_day"])))
    db.set_setting("daily_minutes", str(int(plan["daily_minutes"])))
    db.set_setting("plan_focus", str(plan.get("focus") or "mixed"))
    db.set_setting("plan_pause_new", "1" if plan.get("pause_new") else "0")
    save_daily_plan(build_daily_plan(), source="adjusted")


def confirm_adjustment(adj_id: int) -> dict:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM plan_adjustments WHERE id = ?", (adj_id,)).fetchone()
    if not row:
        raise KeyError("调整记录不存在")
    if row["status"] != "pending":
        raise ValueError("该调整已处理")
    after = json.loads(row["after_json"])
    _apply_plan(after)
    with db.get_db() as conn:
        conn.execute(
            "UPDATE plan_adjustments SET status = 'applied', decided_at = ? WHERE id = ?",
            (db.utcnow(), adj_id),
        )
    return {"ok": True, "id": adj_id, "status": "applied"}


def reject_adjustment(adj_id: int) -> dict:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM plan_adjustments WHERE id = ?", (adj_id,)).fetchone()
        if not row:
            raise KeyError("调整记录不存在")
        conn.execute(
            "UPDATE plan_adjustments SET status = 'rejected', decided_at = ? WHERE id = ?",
            (db.utcnow(), adj_id),
        )
    return {"ok": True, "id": adj_id, "status": "rejected"}


def rollback_adjustment(adj_id: int) -> dict:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM plan_adjustments WHERE id = ?", (adj_id,)).fetchone()
        if not row:
            raise KeyError("调整记录不存在")
        if row["status"] != "applied":
            raise ValueError("只有已生效的调整可以撤销")
        before = json.loads(row["before_json"])
        _apply_plan(before)
        conn.execute(
            "UPDATE plan_adjustments SET status = 'rolled_back', rolled_back_at = ? WHERE id = ?",
            (db.utcnow(), adj_id),
        )
    return {"ok": True, "id": adj_id, "status": "rolled_back"}


def list_adjustments(limit: int = 20) -> list[dict]:
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM plan_adjustments ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            before = json.loads(d.pop("before_json"))
            after = json.loads(d.pop("after_json"))
            d["changes"] = _diff(before, after)
            d["before"] = before
            d["after"] = after
        except json.JSONDecodeError:
            d["changes"] = []
        out.append(d)
    return out


# ---- 无 AI 本地提示 ----

def local_hint(word: str, trans: list[str], mode: str, hints_used: int = 0) -> dict:
    """拼写/回忆卡主的本地分级提示：不直接给答案。"""
    w = (word or "").strip()
    low = w.lower()
    if mode == "spell":
        if hints_used <= 0:
            for suffix, tip in ROOT_HINTS:
                if low.endswith(suffix):
                    return {"hint": f"{tip}。首字母是 {w[0].upper()}。", "reveal_first": w[0], "engine": "rule"}
            return {"hint": f"共 {len(w)} 个字母，首字母是 {w[0].upper()}。", "reveal_first": w[0], "engine": "rule"}
        if hints_used == 1:
            return {"hint": f"前两个字母：{w[:2]}…，词性提示见题干。", "reveal_first": w[:2], "engine": "rule"}
        return {"hint": f"词长 {len(w)}，最后两个字母：…{w[-2:]}。", "reveal_first": w[:2], "engine": "rule"}
    # 回忆：提示中文释义的首字或词性
    if hints_used <= 0:
        first = ""
        for t in trans:
            body = re.sub(r"^[a-z.]+\s*", "", t or "").strip()
            if body:
                first = body[0]
                break
        return {"hint": f"释义以「{first}」开头，共 {len(trans)} 个义项。", "reveal_first": first, "engine": "rule"}
    return {"hint": "试着回忆例句或搭配场景，再决定是否看答案。", "reveal_first": "", "engine": "rule"}
