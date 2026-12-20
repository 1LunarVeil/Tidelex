"""批改逻辑单测。

这里的用例是"规则的行为契约"：以后改阈值必须同步改测试，
否则很容易把"手滑"判成"不会"或者反过来。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.grading import (  # noqa: E402
    detect_pos_from_trans,
    edit_distance,
    grade_recall,
    grade_spell,
    grade_translation_rule,
    normalize_en,
    parse_exchange_forms,
    sense_keywords,
    strip_pos,
)

EXCHANGE = "0:perceive/d:perceived/p:perceived/3:perceives/i:perceiving"


class TestNormalize:
    def test_lowercase_and_strip_punct(self):
        assert normalize_en("  Environment!  ") == "environment"

    def test_keeps_apostrophe(self):
        assert normalize_en("Don’t") == "don't"

    def test_hyphen_variants_collapse(self):
        # 各种破折号/连字符统一成普通连字符再去掉
        assert normalize_en("ice\u2010cream") == normalize_en("ice-cream")

    def test_unicode_spaces(self):
        assert normalize_en("café") == "cafe"

    def test_empty(self):
        assert normalize_en("") == ""
        assert normalize_en(None) == ""


class TestEditDistance:
    @pytest.mark.parametrize(
        "a,b,expected",
        [
            ("", "", 0),
            ("a", "", 1),
            ("", "abc", 3),
            ("search", "search", 0),
            ("serch", "search", 1),
            ("perceive", "perceive", 0),
            ("abandon", "abandon", 0),
        ],
    )
    def test_cases(self, a, b, expected):
        assert edit_distance(a, b) == expected

    def test_symmetric(self):
        assert edit_distance("kitten", "sitting") == edit_distance("sitting", "kitten")


class TestExchange:
    def test_parse_forms(self):
        forms = parse_exchange_forms(EXCHANGE)
        assert "perceived" in forms
        assert "perceives" in forms
        assert "perceiving" in forms
        # "0:perceive" 也是有效变形（lemma 本身）
        assert "perceive" in forms

    def test_none(self):
        assert parse_exchange_forms(None) == []
        assert parse_exchange_forms("") == []


class TestGradeSpell:
    def test_exact(self):
        r = grade_spell("environment", "environment")
        assert r.verdict == "exact"
        assert r.correct

    def test_case_insensitive(self):
        r = grade_spell("Environment", "ENVIRONMENT")
        assert r.verdict == "exact"

    def test_inflection_counts_as_variant(self):
        r = grade_spell("perceive", "perceived", EXCHANGE)
        assert r.verdict == "variant"
        assert r.rating == 3
        assert r.correct

    def test_single_letter_slip_is_near(self):
        # assesment 少一个 s，是典型手滑
        r = grade_spell("assessment", "assesment")
        assert r.verdict == "near"
        assert r.rating == 2

    def test_adjacent_transposition_is_near(self):
        # percieve 是相邻字母写反，编辑距离 2 但属于手滑
        r = grade_spell("perceive", "percieve")
        assert r.verdict == "near"

    def test_wrong_word_is_wrong(self):
        r = grade_spell("abandon", "abanding")
        assert r.verdict == "wrong"
        assert r.rating == 1
        assert not r.correct

    def test_empty_is_wrong(self):
        r = grade_spell("search", "")
        assert r.verdict == "wrong"
        assert r.rating == 1

    def test_completely_different(self):
        r = grade_spell("democracy", "apple")
        assert r.verdict == "wrong"

    def test_rating_ordering(self):
        # 评级必须单调：exact >= near > wrong
        exact = grade_spell("search", "search").rating
        near = grade_spell("search", "serch").rating
        wrong = grade_spell("search", "xyz").rating
        assert exact >= near > wrong


class TestStripPos:
    def test_simple(self):
        body, tags = strip_pos("v. 拥抱，抱")
        assert body == "拥抱，抱"
        assert tags == ["v"]

    def test_combined(self):
        body, tags = strip_pos("n.&v. 变化")
        assert "变化" in body
        assert set(tags) == {"n", "v"}

    def test_no_pos(self):
        body, tags = strip_pos("抽象的")
        assert body == "抽象的"
        assert tags == []

    def test_adj(self):
        body, tags = strip_pos("adj. 丰富的，充裕的")
        assert body == "丰富的，充裕的"
        assert tags == ["adj"]


class TestSenseKeywords:
    def test_splits_on_punctuation(self):
        keys = sense_keywords("v. 拥抱，抱；欣然接受")
        assert "拥抱" in keys
        assert "欣然接受" in keys

    def test_filters_noise(self):
        keys = sense_keywords("n. 州，状态")
        assert "n" not in keys
        assert "州" in keys

    def test_empty(self):
        assert sense_keywords("") == set()


class TestGradeRecall:
    TRANS = ["v. 放弃，抛弃", "n. 放任"]

    def test_exact_full(self):
        r = grade_recall(self.TRANS, "放弃，抛弃，放任")
        assert r.verdict == "exact"
        assert r.coverage == 1.0
        assert r.rating == 4

    def test_partial(self):
        r = grade_recall(self.TRANS, "放弃，抛弃")
        assert r.verdict == "partial"
        assert 0.4 <= r.coverage < 1.0

    def test_wrong(self):
        r = grade_recall(self.TRANS, "完全无关的内容")
        assert r.verdict == "wrong"
        assert r.rating == 1

    def test_empty(self):
        r = grade_recall(self.TRANS, "")
        assert r.verdict == "wrong"
        assert "没写" in r.hint

    def test_correct_flag(self):
        assert grade_recall(self.TRANS, "放弃，抛弃").correct
        assert grade_recall(self.TRANS, "放弃，抛弃，放任").correct


class TestTranslationRule:
    def test_empty(self):
        r = grade_translation_rule("Hello world.", "")
        assert r.score == 0
        assert r.verdict == "empty"

    def test_terms_covered(self):
        r = grade_translation_rule(
            "The environment is fragile.",
            "环境很脆弱。",
            key_terms=["环境", "脆弱"],
        )
        assert r.missed_terms == []
        assert r.score >= 80

    def test_terms_missed(self):
        r = grade_translation_rule(
            "The environment is fragile.",
            "这个东西不好。",
            key_terms=["环境", "脆弱"],
        )
        assert len(r.missed_terms) == 2
        assert r.score < 50

    def test_short_answer_penalised(self):
        r = grade_translation_rule(
            "This is a very long English sentence about many things.",
            "好",
            key_terms=[],
        )
        assert r.score <= 60


class TestDetectPos:
    def test_multi(self):
        assert detect_pos_from_trans(["v. 拥抱", "n. 拥抱"]) == ["v", "n"]

    def test_empty(self):
        assert detect_pos_from_trans([]) == []

    def test_dedup(self):
        assert detect_pos_from_trans(["v. 一个", "v. 两个"]) == ["v"]
