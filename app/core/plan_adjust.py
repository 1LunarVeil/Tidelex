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
    modes = analytics.mode_breakdown(7, wb)
    today = analytics.daily_activity(3, wb)
    today_reviews = sum(d["reviews"] for d in today)
    today_wrong = sum(d["wrong"] for d in today)
    accuracy = round((today_reviews - today_wrong) / today_reviews * 100, 1) if today_reviews else None
    return {
        "wordbook_id": wb,
        "due": overview["due"],
        "unseen": scheduler.new_count_default(wb),
        "learned": overview["learned"],
        "total": overview["total"],
        "streak": overview["streak"],
        "last3_reviews": today_reviews,
        "last3_wrong": today_wrong,
        "last3_accuracy": accuracy,
        "modes": modes,
    }


def build_daily_plan(wordbook_id: str | None = None, available_minutes: int | None = None,
                     plan_override: dict | None = None, focus_override: str | None = None) -> dict:
    """根据到期量、剩余词数、最近正确率与可用时长生成任务卡。

    所有队列预算（plan_new / plan_review / due_review_budget / mistakes_budget）都从这里
    统一产出，/api/queue 与 /api/mistakes/queue 直接复用，避免计划与实际练习不一致。
    """
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    plan = _normalize_plan(plan_override) if plan_override else _plan_from_settings()
    if focus_override and focus_override in FOCUS_LABELS:
        plan["focus"] = focus_override
    snap = _recent_snapshot(wb)
    minutes = available_minutes or plan["daily_minutes"] or 60

    # 每条任务的经验耗时（秒）
    per_word_review = 22
    per_new_word = 100      # 新词三连：认词+拼写+回忆
    per_sentence = 180
    per_dictation = 30

    quota = scheduler.remaining_quota(wb, plan["new_per_day"], plan["review_per_day"])
    budget_sec = max(60, minutes * 60)
    time_review_cap = max(0, int(budget_sec // per_word_review))

    # 错题专项预算：今日尚未练过的错题卡，受每日复习上限与可用时长共同约束。
    # 今日新建的错题卡也计入 remaining（按卡去重），答过一张后预算随之递减。
    from . import mistakes as mistakes_mod

    mstats = mistakes_mod.today_stats(wb)
    mistake_count = int(mstats["total"])
    mistake_remaining = int(mstats["remaining"])
    mistake_quota = max(0, plan["review_per_day"] - quota["review_used"])
    mistakes_budget = min(mistake_remaining, mistake_quota, time_review_cap)

    # 到期复习预算：mode=review 与计划里的到期任务共用（含时长压缩）
    due_review_budget = min(quota["review"], time_review_cap)

    if plan["focus"] == "mistakes" and mistake_count > 0:
        # 错题专项：任务量与错题队列同源；今日已练过的错题会从剩余量中扣除
        due_cap = min(mistake_remaining, mistake_quota)
        review_label = "复习错题"
    else:
        # 无错题时（或非错题专项）按到期卡安排，避免计划出现按钮可点但队列为空
        due_cap = quota["review"]
        review_label = "复习到期词"
    new_cap = 0 if plan["pause_new"] else quota["new"]
    accuracy = snap["last3_accuracy"]
    reason_bits: list[str] = []

    # 最近正确率偏低：压缩新词、优先复习
    if accuracy is not None and accuracy < 60 and snap["last3_reviews"] >= 10:
        new_cap = int(new_cap * 0.6)
        reason_bits.append("近三天正确率偏低，已减少新词并保留复习")
    if plan["focus"] in ("review", "mistakes"):
        new_cap = 0
    elif plan["focus"] == "sentences":
        new_cap = int(new_cap * 0.5)

    remaining_sec = budget_sec
    sentences = 0
    dictation = 0
    if plan["focus"] == "sentences":
        sentences = min(5, max(1, int(remaining_sec * 0.4 // per_sentence)))
        remaining_sec -= sentences * per_sentence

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
    if plan["focus"] == "dictation":
        # 听写模式：新词三连的最后一关就是听写，题量与新词数一致，不另占时间
        dictation = new

    def est(count: int, seconds: int) -> int:
        return max(1, round(count * seconds / 60)) if count > 0 else 0

    tasks = [
        {"key": "review", "label": review_label,
         "count": due, "unit": "词", "estimate_min": est(due, per_word_review)},
        {"key": "new", "label": "学习新词", "count": new, "unit": "词", "estimate_min": est(new, per_new_word)},
        {"key": "sentences", "label": "长难句翻译", "count": sentences, "unit": "句", "estimate_min": est(sentences, per_sentence)},
        {"key": "dictation", "label": "听写训练", "count": dictation, "unit": "词",
         "estimate_min": 0 if plan["focus"] == "dictation" else est(dictation, per_dictation)},
    ]
    tasks = [t for t in tasks if t["count"] > 0] or [
        {"key": "review", "label": review_label, "count": 0, "unit": "词", "estimate_min": 0}
    ]
    total_min = sum(t["estimate_min"] for t in tasks)
    return {
        "date": db.local_date(),
        "wordbook_id": wb,
        "available_minutes": minutes,
        "focus": plan["focus"],
        "focus_label": FOCUS_LABELS.get(plan["focus"], "混合学习"),
        "review_label": review_label,
        "pause_new": plan["pause_new"],
        "new_per_day": plan["new_per_day"],
        "review_per_day": plan["review_per_day"],
        # 当日剩余预算（已扣除今日已学/已复习），/api/queue 直接复用这份预算
        "plan_new": new,
        "plan_review": due,
        "due_review_budget": due_review_budget,
        "mistakes_budget": mistakes_budget,
        "mistake_count": mistake_count,
        "mistake_done_today": int(mstats["done_today"]),
        "new_used": quota["new_used"],
        "review_used": quota["review_used"],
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
    plan = _apply_plan_values({
        "new_per_day": new_per_day,
        "review_per_day": review_per_day,
        "daily_minutes": daily_minutes,
        "focus": focus,
        "pause_new": pause_new,
    }, source="manual")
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
    """规则引擎：根据反馈与最近数据给出调整建议。

    每条 reason 都由本分支实际产生的字段变化（changes diff）生成，
    保证「建议说明」与「前后对比」一致。
    """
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

    def apply(**updates) -> set[str]:
        """写入本分支的目标值，返回相对当前 changes 真正发生变化的字段集合。"""
        diff: set[str] = set()
        for key, value in updates.items():
            if changes[key] != value:
                diff.add(key)
            changes[key] = value
        return diff

    fb = recent_feedback(3)
    low_mood_streak = 0
    for item in fb[:2]:
        if item.get("mood") is not None and int(item["mood"]) <= 2:
            low_mood_streak += 1
        else:
            break
    if low_mood_streak >= 2:
        diff = apply(pause_new=True, focus="review")
        if diff == {"pause_new", "focus"}:
            reasons.append("连续两次状态偏低：暂停新词，先巩固复习与错题")
        elif "pause_new" in diff:
            reasons.append("连续两次状态偏低：暂停新词")
        elif "focus" in diff:
            reasons.append("连续两次状态偏低：学习重点改为复习巩固")

    if snap["last3_reviews"] >= 10 and snap["last3_accuracy"] is not None and snap["last3_accuracy"] < 60:
        diff = apply(
            pause_new=True,
            focus="review",
            new_per_day=max(0, min(plan["new_per_day"], int(plan["new_per_day"] * 0.5))),
            review_per_day=min(400, max(plan["review_per_day"], int(plan["review_per_day"] * 1.2))),
        )
        if diff:
            bits: list[str] = []
            if "pause_new" in diff:
                bits.append("暂停新词")
            elif "new_per_day" in diff:
                bits.append("减少新词")
            if "review_per_day" in diff:
                bits.append("增加复习")
            if "focus" in diff:
                bits.append("学习重点改为复习巩固")
            reasons.append("近三日正确率明显偏低：" + "、".join(bits))

    tag_counter: dict[str, int] = {}
    for item in fb:
        for t in (item.get("tags") or "").split(","):
            if t.strip():
                tag_counter[t.strip()] = tag_counter.get(t.strip(), 0) + 1
    hard_n = tag_counter.get("hard", 0)
    example_n = tag_counter.get("example", 0)
    if hard_n >= 2 or example_n >= 2:
        before_new = changes["new_per_day"]
        target_new = min(before_new, max(1, int(before_new * 0.7))) if before_new > 0 else 0
        updates = {"new_per_day": target_new}
        # 「太难」才切错题专项；「看不懂例句」只压缩新词量并提示多看例句，
        # 不虚构一个不存在的“例句复习”字段或强制改学习重点。
        if hard_n >= 2:
            updates["focus"] = "mistakes"
        diff = apply(**updates)
        if diff:
            bits = []
            if "new_per_day" in diff:
                bits.append("降低新词量")
            if "focus" in diff:
                bits.append("学习重点改为错题专项")
            if example_n >= 2:
                bits.append("建议多看例句")
            reasons.append("反馈集中在太难/看不懂例句：" + "，".join(bits))
        else:
            reasons.append("反馈集中在太难/看不懂例句：保持当前节奏，建议多看例句")

    if available_minutes and available_minutes < plan["daily_minutes"]:
        ratio = max(0.3, available_minutes / max(plan["daily_minutes"], 1))
        base_new = changes["new_per_day"]
        base_review = changes["review_per_day"]
        diff = apply(
            new_per_day=max(1, int(base_new * ratio)) if base_new > 0 else 0,
            review_per_day=max(10, int(base_review * ratio)),
        )
        if diff:
            reasons.append(f"可用时长降至 {available_minutes} 分钟：按比例压缩任务量")
        else:
            reasons.append(f"可用时长降至 {available_minutes} 分钟：当前任务量已处于低位，保持现有配额")
        apply(daily_minutes=available_minutes)

    text = (feedback_text or "").lower()
    if any(k in text for k in ("阅读", "长难句", "看不懂句子", "句子")):
        if "focus" in apply(focus="sentences"):
            reasons.append("反馈提到阅读/长难句困难：学习重点改为长难句强化")
    if any(k in text for k in ("听写", "听力", "听不出")):
        if "focus" in apply(focus="dictation"):
            reasons.append("反馈提到听力困难：学习重点改为听写训练")
    if any(k in text for k in ("没时间", "太忙", "时间少", "加班")):
        base_new = changes["new_per_day"]
        diff = apply(new_per_day=max(1, int(base_new * 0.5)) if base_new > 0 else 0)
        if "new_per_day" in diff:
            reasons.append("时间紧张：新词量减半")
        else:
            reasons.append("时间紧张：新词量已处于较低水平，保持当前新词量")

    if mood is not None and mood <= 2 and not reasons:
        base_new = changes["new_per_day"]
        base_review = changes["review_per_day"]
        diff = apply(
            new_per_day=max(1, int(base_new * 0.7)) if base_new > 0 else 0,
            review_per_day=max(10, int(base_review * 0.7)),
        )
        if diff:
            reasons.append("状态较低：按 70% 减量，保持连续学习")
        else:
            reasons.append("状态较低：当前配额已处于低位，保持现有节奏，注意休息")

    changed = any(changes[k] != plan[k] for k in changes)
    if not changed:
        changes = dict(plan)
        # 没有实际变化时不保留“已调整”的文案；仅保留无变化的提示
        reasons = [r for r in reasons if "保持" in r]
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
            """INSERT INTO plan_adjustments(date, before_json, after_json, reason, engine, status,
                                             created_at, feedback_id)
               VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (
                db.local_date(), json.dumps(before, ensure_ascii=False),
                json.dumps(after, ensure_ascii=False), suggestion["reason"],
                suggestion.get("engine", "rule"), now, fb["id"],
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


PLAN_KEYS = ("new_per_day", "review_per_day", "daily_minutes", "focus", "pause_new")


def _normalize_plan(plan: dict) -> dict:
    focus = str(plan.get("focus") or "mixed")
    if focus not in FOCUS_LABELS:
        focus = "mixed"
    return {
        "new_per_day": max(0, min(120, int(plan.get("new_per_day", 45)))),
        "review_per_day": max(0, min(400, int(plan.get("review_per_day", 150)))),
        "daily_minutes": max(5, min(240, int(plan.get("daily_minutes", 60)))),
        "focus": focus,
        "pause_new": bool(plan.get("pause_new")),
    }


def _write_plan_settings(conn, values: dict) -> None:
    """在调用方事务内写入五项计划设置（UPSERT，固定 SQL）。"""
    for key, raw in (
        ("new_per_day", str(int(values["new_per_day"]))),
        ("review_per_day", str(int(values["review_per_day"]))),
        ("daily_minutes", str(int(values["daily_minutes"]))),
        ("plan_focus", str(values["focus"])),
        ("plan_pause_new", "1" if values["pause_new"] else "0"),
    ):
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, raw),
        )


def _apply_plan_values(values: dict, source: str = "manual") -> dict:
    """手动保存计划：设置与当日快照同一事务提交。"""
    normalized = _normalize_plan(values)
    with db.get_db() as conn:
        _write_plan_settings(conn, normalized)
        plan = build_daily_plan(plan_override=normalized)
        conn.execute(
            """INSERT INTO daily_plans(date, plan_json, source, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(date) DO UPDATE SET plan_json = excluded.plan_json,
                 source = excluded.source, updated_at = excluded.updated_at""",
            (plan["date"], json.dumps(plan, ensure_ascii=False), source, db.utcnow()),
        )
    return plan


def _plan_matches(current: dict, target: dict) -> bool:
    norm_cur = _normalize_plan(current)
    norm_tgt = _normalize_plan(target)
    return all(norm_cur[k] == norm_tgt[k] for k in PLAN_KEYS)


def _store_daily_plan(conn, plan: dict, source: str) -> None:
    conn.execute(
        """INSERT INTO daily_plans(date, plan_json, source, updated_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(date) DO UPDATE SET plan_json = excluded.plan_json,
             source = excluded.source, updated_at = excluded.updated_at""",
        (plan["date"], json.dumps(plan, ensure_ascii=False), source, db.utcnow()),
    )


def confirm_adjustment(adj_id: int) -> dict:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM plan_adjustments WHERE id = ?", (adj_id,)).fetchone()
        if not row:
            raise KeyError("调整记录不存在")
        if row["status"] != "pending":
            raise ValueError("该调整已处理")
        after = _normalize_plan(json.loads(row["after_json"]))
        cur = conn.execute(
            "UPDATE plan_adjustments SET status = 'applied', decided_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (db.utcnow(), adj_id),
        )
        if not cur.rowcount:
            raise ValueError("该调整已处理")
        _write_plan_settings(conn, after)
        plan = build_daily_plan(plan_override=after)
        _store_daily_plan(conn, plan, "adjusted")
    return {"ok": True, "id": adj_id, "status": "applied"}


def reject_adjustment(adj_id: int) -> dict:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM plan_adjustments WHERE id = ?", (adj_id,)).fetchone()
        if not row:
            raise KeyError("调整记录不存在")
        if row["status"] != "pending":
            raise ValueError("只有待确认的调整可以拒绝")
        cur = conn.execute(
            "UPDATE plan_adjustments SET status = 'rejected', decided_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (db.utcnow(), adj_id),
        )
        if not cur.rowcount:
            raise ValueError("只有待确认的调整可以拒绝")
    return {"ok": True, "id": adj_id, "status": "rejected"}


def rollback_adjustment(adj_id: int) -> dict:
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM plan_adjustments WHERE id = ?", (adj_id,)).fetchone()
        if not row:
            raise KeyError("调整记录不存在")
        if row["status"] != "applied":
            raise ValueError("只有已生效的调整可以撤销")
        before = _normalize_plan(json.loads(row["before_json"]))
        after = _normalize_plan(json.loads(row["after_json"]))
        # 后续手动修改或新调整已覆盖时不允许撤销，避免把新设置回滚掉
        if not _plan_matches(_plan_from_settings(), after):
            raise ValueError("当前计划已被后续修改覆盖，无法撤销这条旧调整")
        cur = conn.execute(
            "UPDATE plan_adjustments SET status = 'rolled_back', rolled_back_at = ? "
            "WHERE id = ? AND status = 'applied'",
            (db.utcnow(), adj_id),
        )
        if not cur.rowcount:
            raise ValueError("只有已生效的调整可以撤销")
        _write_plan_settings(conn, before)
        plan = build_daily_plan(plan_override=before)
        _store_daily_plan(conn, plan, "adjusted")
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

def invalidate_today_plan() -> None:
    """设置/词本变更后清掉当日计划快照，下一次读取时按新设置重算。"""
    with db.get_db() as conn:
        conn.execute("DELETE FROM daily_plans WHERE date = ?", (db.local_date(),))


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
