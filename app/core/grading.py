"""作答批改：拼写、释义回忆、翻译。

设计原则：评分只依赖客观事实（是否拼对、覆盖了几个义项），
不依赖用户自评，这样 FSRS 的记忆参数才有意义。

三个入口：
- grade_spell(expected, answer, exchange)  -> SpellResult
- grade_recall(trans_list, answer)         -> RecallResult
- grade_translation(...) 在 Phase 2 走 AI，这里提供规则兜底
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

# 中文里常见但不承载语义的虚词/标点，参与匹配只会稀释覆盖率
ZH_STOP = set("的地得了着过和与及或是在有为以对于把被从向并且但而且还就都也很更最一二三")

# 释义里常见的引导词，去掉后再切词；括号里的内容作为独立义项保留（不删除）
ZH_NOISE = re.compile(r"(?:[a-z]+\.|[①②③④⑤]|等等)")
ZH_SPLIT = re.compile(r"[，,；;、/\|（）()\[\]【】\s]+")
# 否定前缀：出现在关键词前面时取消该次命中（"不重要"不能算命中"重要"）
ZH_NEGATIONS = set("不没非未别无莫勿")
LATIN_SPLIT = re.compile(r"[^a-z0-9']+")

POS_TAGS = {
    "n": "名词", "v": "动词", "vt": "及物动词", "vi": "不及物动词",
    "adj": "形容词", "adv": "副词", "prep": "介词", "conj": "连词",
    "pron": "代词", "art": "冠词", "num": "数词", "int": "感叹词",
    "abbr": "缩写", "phr": "短语",
}


def normalize_en(text: str) -> str:
    """英文归一并保留撇号：英式拼写、大小写、连字符差异不该算错。"""
    t = unicodedata.normalize("NFKD", text or "").lower().strip()
    t = t.replace("’", "'").replace("‘", "'")
    t = re.sub(r"[\u2010-\u2015]", "-", t)
    t = LATIN_SPLIT.sub("", t)
    return t


def edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(
                prev[j] + 1,          # 删除
                cur[j - 1] + 1,       # 插入
                prev[j - 1] + (ca != cb),
            ))
        prev = cur
    return prev[-1]


def parse_exchange_forms(exchange: str | None) -> list[str]:
    """ECDICT exchange 形如 "d:perceived/p:perceived/3:perceives/i:perceiving"。

    同一词的变形都算对的——用户写 perceived 还是 perceive 不该判错。
    """
    if not exchange:
        return []
    out = []
    for part in exchange.split("/"):
        if ":" in part:
            _, _, form = part.partition(":")
            form = form.strip()
            if form:
                out.append(form)
    return out


@dataclass
class SpellResult:
    verdict: str            # exact | variant | near | wrong
    rating: int             # 1 Again 2 Hard 3 Good 4 Easy
    distance: int = 0
    hint: str = ""
    matched_form: str = ""

    @property
    def correct(self) -> bool:
        return self.verdict in {"exact", "variant", "near"}


def grade_spell(expected: str, answer: str, exchange: str | None = None) -> SpellResult:
    """拼写批改。

    分级：
    - exact   完全一致                  -> Good(新词首答 Easy)
    - variant 命中词形变化（复数/过去式） -> Good，但提示原形
    - near    编辑距离小（短词 1、长词 <=2）-> Hard
    - wrong   其余                       -> Again
    """
    exp = normalize_en(expected)
    got = normalize_en(answer)
    if not exp:
        return SpellResult("wrong", 1, distance=0, hint="该词条没有可判定的英文拼写")
    if not got:
        return SpellResult("wrong", 1, distance=len(exp), hint="没写内容")

    if got == exp:
        return SpellResult("exact", 3, matched_form=expected)

    forms = {normalize_en(f): f for f in parse_exchange_forms(exchange)}
    # 用户可能只写了变形，而卡片考的是原形
    if got in forms:
        return SpellResult("variant", 3, hint=f"这是 {forms[got]} 的变形", matched_form=forms[got])

    dist = edit_distance(got, exp)
    # 相邻字母写反（their -> thier、form -> from）编辑距离恒为 2，必须优先识别，
    # 不能受短词 limit=1 的限制。
    if _is_adjacent_swap(got, exp):
        return SpellResult("near", 2, distance=dist, hint=_near_hint(exp, got))

    limit = 1 if len(exp) <= 6 else 2
    # 常见手误：少一个字母、双写辅音、ie/ei 顺序，这类都算"接近"。
    # 但必须保住词头和长度，否则 abanding 之于 abandon 会被误判成对。
    if dist <= limit and _looks_like_typo(got, exp, limit):
        # 短词末尾多写一个字母恰好构成另一个常见词（though -> thought）不判手滑
        if _looks_like_other_word(got, exp):
            return SpellResult("wrong", 1, distance=dist, hint=f"正确答案：{expected}")
        return SpellResult("near", 2, distance=dist, hint=_near_hint(exp, got))

    # 也允许"接近某个变形"
    for form_norm, form_orig in forms.items():
        if edit_distance(got, form_norm) <= limit and _looks_like_typo(got, form_norm, limit):
            return SpellResult("near", 2, distance=dist,
                               hint=f"接近 {form_orig}（{expected} 的变形）",
                               matched_form=form_orig)

    return SpellResult("wrong", 1, distance=dist, hint=f"正确答案：{expected}")


def _is_adjacent_swap(a: str, b: str) -> bool:
    """判断 a 是否只是 b 里相邻两个字母写反了。

    percieve ↔ perceive 是典型手滑，编辑距离却是 2，必须单独识别；
    而 abanding → abandon 同样是 2 但不是换位，应当判错。
    """
    if len(a) != len(b):
        return False
    diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    if len(diffs) != 2 or diffs[1] != diffs[0] + 1:
        return False
    i, j = diffs
    return a[i] == b[j] and a[j] == b[i]


def _looks_like_typo(got: str, expected: str, limit: int) -> bool:
    """近似拼写必须是"手滑"而不是"不会"。

    - 单处编辑（漏/多/错 1 个字母）：算手滑，如 enviroment / assesment
    - 相邻两字母写反：算手滑，如 percieve / wich
    - 其余两处及以上差异：判错，让这个词早点重练
    """
    if not got or not expected or got[0] != expected[0]:
        return False
    if abs(len(got) - len(expected)) > limit:
        return False
    dist = edit_distance(got, expected)
    if dist <= 1:
        return True
    return _is_adjacent_swap(got, expected)


def _looks_like_other_word(got: str, expected: str) -> bool:
    """短词（<=6）仅在末尾多写一个字母且原词是结果前缀时，视为拼成了另一个词。

    例如 though -> thought：编辑距离 1，但 thought 是独立单词而非手滑。
    """
    return (
        len(expected) <= 6
        and len(got) == len(expected) + 1
        and got.startswith(expected)
    )


def _near_hint(expected: str, got: str) -> str:
    if len(got) < len(expected):
        return f"少字母了：{expected}"
    if len(got) > len(expected):
        return f"多字母了：{expected}"
    return f"拼写接近，正确是 {expected}"


def strip_pos(text: str) -> str:
    """去掉释义开头的词性标记，返回 (正文, 词性列表)。"""
    t = (text or "").strip()
    found: list[str] = []
    # 形如 "v. 拥抱" / "n.&v. 变化" / "adj. 抽象的；摘要"
    m = re.match(r"^((?:[a-z]{1,4}\.?(?:&[a-z]{1,4}\.?)?[\s,、]*)+)", t, re.I)
    if m:
        head = m.group(1)
        for tag in re.findall(r"\b([a-z]{1,4})\b", head.lower()):
            if tag in POS_TAGS:
                found.append(tag)
        t = t[m.end():]
    return t.strip(" ：:，,"), found


def sense_keywords(trans: str) -> set[str]:
    """把一条中文释义切成有区分度的关键词集合。

    "v. 拥抱，抱；欣然接受，乐于接受" -> {"拥抱","欣然接受","乐于接受"}
    中文不分词也能用：按标点切出的短句已经是有意义的语义单元。
    """
    body, _ = strip_pos(trans)
    body = ZH_NOISE.sub("", body)
    # 括号里的义项拆成独立片段保留（如 "银行（河岸）" -> 银行 / 河岸）
    body = body.replace("（", "，").replace("）", "，").replace("(", "，").replace(")", "，")
    parts = [p.strip() for p in ZH_SPLIT.split(body) if p.strip()]
    keys: set[str] = set()
    for p in parts:
        # 单字片段区分度太低（"抱"），但"抱"确实是有效义项，只在长度>=2 时收
        if len(p) >= 2:
            keys.add(p)
        elif len(p) == 1 and p not in ZH_STOP:
            keys.add(p)
    return keys


@dataclass
class RecallResult:
    verdict: str            # exact | partial | near | wrong
    rating: int
    coverage: float         # 命中的义项比例
    hit: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)
    hint: str = ""

    @property
    def correct(self) -> bool:
        return self.verdict in {"exact", "partial"}


def _keyword_hit(keyword: str, answer: str) -> bool:
    """关键词命中：完整包含，且前面没有否定词（"不重要"不算命中"重要"）。"""
    start = 0
    while True:
        idx = answer.find(keyword, start)
        if idx < 0:
            return False
        if idx == 0 or answer[idx - 1] not in ZH_NEGATIONS:
            return True
        start = idx + 1


def grade_recall(trans_list: list[str], answer: str) -> RecallResult:
    """中文释义回忆批改。

    用"覆盖了多少个义项关键词"来判定，而不是整句比对——
    用户写"放弃"和标准答案"放弃，抛弃"应当算部分正确。
    """
    ans = (answer or "").strip()
    if not ans:
        return RecallResult("wrong", 1, 0.0, hint="没写内容")

    all_keys: set[str] = set()
    for t in trans_list:
        all_keys |= sense_keywords(t)
    if not all_keys:
        return RecallResult("wrong", 1, 0.0, hint="该词条没有中文释义")

    hit = []
    for k in sorted(all_keys):
        if _keyword_hit(k, ans):
            hit.append(k)
    missed = sorted(all_keys - set(hit))
    coverage = len(hit) / len(all_keys)

    if coverage >= 0.99:
        return RecallResult("exact", 4, coverage, hit, missed)
    if coverage >= 0.5:
        return RecallResult("partial", 3, coverage, hit, missed,
                            hint="还有义项：" + "；".join(missed[:3]))
    if coverage > 0:
        return RecallResult("near", 2, coverage, hit, missed,
                            hint="只想起一部分：" + "；".join(hit[:3]))
    return RecallResult("wrong", 1, 0.0, [], missed,
                        hint="参考：" + "；".join(trans_list[:2]))


# ---------- 翻译批改（规则兜底，AI 不可用时用） ----------

@dataclass
class TranslationResult:
    score: int
    verdict: str
    coverage: float
    missed_terms: list[str] = field(default_factory=list)
    note: str = ""


def grade_translation_rule(
    source_en: str,
    answer_zh: str,
    zh_ref: str | None = None,
    key_terms: list[str] | None = None,
    direction: str = "en2zh",
) -> TranslationResult:
    """无 AI 时的翻译评分。

    只做两件低风险的事：关键术语是否译出、长度是否合理。
    明确告诉用户这是粗评，AI 接入后会替代它。
    """
    ans = (answer_zh or "").strip()
    if not ans:
        return TranslationResult(0, "empty", 0.0, note="没写内容")

    terms = key_terms or []
    if not terms and zh_ref:
        terms = [k for k in sense_keywords(zh_ref) if len(k) >= 2][:6]

    missed = [t for t in terms if t not in ans]
    coverage = 1.0 - (len(missed) / len(terms)) if terms else 1.0

    # 中英字数比大致 0.4~1.2（中文一个字对应英文 1.5~2 个字母）。
    # 只有明显不成比例才算漏译，避免把"环境很脆弱"这种简洁译法误伤。
    ratio = len(ans) / max(len(source_en or ""), 1)
    if direction == "zh2en":
        # 中译英没有"关键术语覆盖"可用：按长度比例 + 英文词形给一个粗分
        en_words = len(re.findall(r"[A-Za-z][A-Za-z'\-]*", ans))
        src_cjk = len(re.findall(r"[\u4e00-\u9fff]", source_en or ""))
        expected = max(2, int(round(src_cjk * 0.9)))
        occupancy = min(1.0, en_words / expected)
        score = int(round(occupancy * 70 + (30 if en_words >= 3 else 10)))
        verdict = "good" if score >= 80 else "partial" if score >= 50 else "poor"
        note = (
            "规则粗评：未接入 AI 时按英文词数与长度比例估算，只作参考。"
            if not terms else "规则粗评：按术语覆盖与长度比例估算，只作参考。"
        )
        return TranslationResult(score, verdict, occupancy, missed, note)

    # 英译中：中英字数比大致 0.4~1.2（中文一个字对应英文 1.5~2 个字母）。
    # 只有明显不成比例才算漏译，避免把"环境很脆弱"这种简洁译法误伤。
    note = "规则粗评：按关键术语覆盖与长度比例估算，只作参考。"
    if ratio < 0.18:
        coverage *= 0.6
        note = "译文明显偏短，疑似漏译（规则粗评，只作参考）。"

    score = int(round(coverage * 100))
    verdict = "good" if score >= 80 else "partial" if score >= 50 else "poor"
    return TranslationResult(score, verdict, coverage, missed, note)


def detect_pos_from_trans(trans_list: list[str]) -> list[str]:
    """从释义串里抽词性，供"给词性猜词"题型使用。"""
    out: list[str] = []
    for t in trans_list:
        _, tags = strip_pos(t)
        for tag in tags:
            if tag not in out:
                out.append(tag)
    return out
