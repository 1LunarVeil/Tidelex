"""学习分析：周报、诊断与每日计划输入（去除写死的用户画像）。

口径约定：正确率统一为加权口径（总正确次数 / 总作答次数），按词本过滤；
空数据返回 None，不显示 0%。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from . import analytics, db


def weekly_report_data(wordbook_id: str) -> dict:
    """给 AI 的结构化周报输入。字段都是短句/数字，方便模型抓重点。"""
    from . import sentences as sentences_mod

    act = analytics.daily_activity(7, wordbook_id)
    modes = analytics.mode_breakdown(7, wordbook_id)
    hard = analytics.hardest_words(12, wordbook_id)
    ov = analytics.overview(wordbook_id)
    tags = analytics.error_tags(7)
    exams = analytics.exam_stats(7)
    sent = sentences_mod.stats()
    translations = analytics.translation_stats(7)
    exam_date = db.get_setting("exam_date", "")
    daily_minutes = db.get_int_setting("daily_minutes", 60)
    avg_acc = analytics.weighted_accuracy(7, wordbook_id)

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
        "可投入时间": f"每天约 {daily_minutes} 分钟",
        "考试时间": exam_date,
    }


def rule_diagnosis(wordbook_id: str | None = None) -> dict:
    """无 AI 时的规则版学习诊断：识别瓶颈与短板，给出可执行建议。"""
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    data = weekly_report_data(wb)
    modes = {m["mode"]: m for m in data["分题型表现"]}
    act = data["近七天"]
    total = sum(d["作答次数"] for d in act)
    avg_acc = analytics.weighted_accuracy(7, wb)
    spill = None
    recognize = modes.get("recognize")
    spell = modes.get("spell")
    recall = modes.get("recall")
    bottleneck = "词汇输入量"
    advice: list[str] = []

    if spell and recognize and spell["count"] >= 5 and spell["accuracy"] + 12 < recognize["accuracy"]:
        bottleneck = "拼写产出"
        advice.append("拼写正确率明显低于认词：减少纯认词，把拼写加入每日复习。")
    elif recall and spell and recall["count"] >= 5 and recall["accuracy"] + 12 < spell["accuracy"]:
        bottleneck = "释义回忆"
        advice.append("释义回忆明显偏弱：多看例句与搭配，回忆时先写核心义项。")
    elif total == 0:
        bottleneck = "尚未开始"
        advice.append("本周还没有学习记录，从今天的每日计划开始。")
    elif avg_acc is not None and avg_acc < 70:
        bottleneck = "正确率与节奏"
        advice.append("整体正确率偏低：降低新词量，优先复习到期词与错题。")

    hard_words = data["反复出错的词"]
    if hard_words:
        advice.append(f"反复出错的词 {len(hard_words)} 个，优先在错题本专项重练。")
    sentence_stats = data.get("长难句") or {}
    if sentence_stats.get("总句数", 0) == 0:
        advice.append("长难句句库为空：可把真题阅读/翻译原文导入句库，按句练习结构与翻译。")
    elif sentence_stats.get("未练", 0) > 0 and (sentence_stats.get("已练", 0) == 0 or avg_acc is None or avg_acc >= 75):
        advice.append(f"句库还有 {sentence_stats.get('未练', 0)} 句未练，可安排长难句翻译。")
    exam_recent = (data.get("真卷成绩") or [])
    if exam_recent:
        weakest = min(exam_recent, key=lambda x: x.get("accuracy", 0))
        if weakest.get("accuracy", 100) < 60:
            advice.append(f"真题「{_md_escape(weakest.get('qtype', ''))}」正确率偏低（{weakest.get('accuracy')}%），优先复盘错因。")
    if not advice:
        advice.append("各题型表现均衡，保持当前节奏并适当增加长难句翻译练习。")
    if data.get("连续打卡天数", 0) >= 7:
        spill = f"已连续学习 {data['连续打卡天数']} 天"
    return {
        "wordbook_id": wb,
        "period": data["周期"],
        "total_reviews": total,
        "avg_accuracy": avg_acc,
        "bottleneck": bottleneck,
        "advice": advice,
        "hardest_words": hard_words,
        "streak": data["连续打卡天数"],
        "weekly_total": total,
        "mode_breakdown": data["分题型表现"],
        "note": spill or "",
        "engine": "rule",
    }


def _md_escape(text: str) -> str:
    s = str(text or "").replace("\r", " ").replace("\n", " ")
    for ch in ("\\", "`", "*", "_", "[", "]", "|", "#", ">", "<"):
        s = s.replace(ch, "\\" + ch)
    return s


def rule_report_markdown(diag: dict) -> str:
    lines = [
        f"## 学习诊断（{diag['period']}）",
        "",
        f"- 近七天作答：{diag['total_reviews']} 次"
        + (f"，平均正确率 {diag['avg_accuracy']}%" if diag["avg_accuracy"] is not None else "，暂无作答"),
        f"- 连续打卡：{diag['streak']} 天",
        f"- 主要瓶颈：{diag['bottleneck']}",
        "",
        "### 分题型",
    ]
    for m in diag["mode_breakdown"]:
        lines.append(
            f"- {m['label']}：{m['count']} 次，正确率 {m['accuracy']}%，平均 {m['avg_seconds']}s"
        )
    if diag["hardest_words"]:
        lines.append("")
        lines.append("### 反复出错的词")
        lines.append("、".join(_md_escape(w) for w in diag["hardest_words"]))
    lines.append("")
    lines.append("### 下一步建议")
    for a in diag["advice"]:
        lines.append(f"- {a}")
    return "\n".join(lines)


def export_learning_report(wordbook_id: str | None = None) -> str:
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    data = weekly_report_data(wb)
    diag = rule_diagnosis(wb)
    parts = [
        rule_report_markdown(diag),
        "\n## 周报数据\n",
        f"- 近七天平均正确率："
        + (f"{data['近七天平均正确率']}%" if data["近七天平均正确率"] is not None else "暂无作答"),
        f"- 真卷成绩："
        + ("；".join(f"{_md_escape(e['qtype'])} {e['correct']}/{e['total']}（{e['accuracy']}%）"
                     for e in data["真卷成绩"]) or "暂无"),
        f"- 真题错因："
        + ("；".join(
            f"{_md_escape(t['tag'])} {t['count']} 套"
            + (f" / 错 {t.get('wrong_questions', 0)} 题（{t.get('wrong_share', 0)}%）"
               if t.get("wrong_questions") is not None else "")
            for t in data["真题错因"]
        ) or "暂无"),
        f"- 长难句：总 {data['长难句']['总句数']} 句，已练 {data['长难句']['已练']}，"
        f"缺译文 {data['长难句']['缺译文']}",
        f"- 翻译批改（7 天）：{data['翻译批改']['total']} 次，"
        f"AI 均分 {data['翻译批改']['avg_score_ai'] if data['翻译批改']['avg_score_ai'] is not None else '—'}，"
        f"规则均分 {data['翻译批改']['avg_score_rule'] if data['翻译批改']['avg_score_rule'] is not None else '—'}",
    ]
    ov = analytics.overview(wb)
    parts.append("\n## 掌握度分布\n")
    for b in ov["bands"]:
        parts.append(f"- {b['label']}：{b['count']}")
    parts.append(
        f"\n## 统计范围\n\n- 词本：{wb}\n- 导出时间：{db.local_date()}\n"
        "- 单词作答统计按当前词本；句子练习与翻译页批改分别统计。\n"
    )
    return "\n".join(parts)
