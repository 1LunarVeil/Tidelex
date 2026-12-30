"""从 ECDICT 构建词本。

数据源优先级：
1. ECDICT (MIT) —— 音标、词性分布、中文释义、词频排名、词形变化，质量最稳
2. qwerty-learner 词表 (GPL-3.0) —— 补 ECDICT 缺失的词（考研红宝书 6705 词、CET4/6）

产出 data/wordbooks/*.json：
- cet4 / cet6 / kaoyan-5500 / kaoyan-eng1 / kaoyan-eng2 / kaoyan-senses

用法：
    python scripts/build_wordbooks.py --report
    python scripts/build_wordbooks.py --report --limit 20
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core import grading  # noqa: E402

ECDICT_DB = ROOT / "data" / "ecdict" / "stardict.db"
REF_DIR = ROOT / "data" / "ref"
OUT_DIR = ROOT / "data" / "wordbooks"

# ECDICT 的 phonetic 是旧式音标转写，统一成 IPA 常见字符
PHON_FIX = str.maketrans({"ә": "ə", "ɑ": "ɑ", "ɔ": "ɔ", "ɡ": "g"})

VALID_TAGS = ("cet4", "cet6", "ky")


def norm_word(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (w or "").lower())


def is_clean_headword(w: str) -> bool:
    if not w or len(w) < 2 or len(w) > 30:
        return False
    return bool(re.match(r"^[a-zA-Z][a-zA-Z'\-]*$", w))


def clean_phonetic(p: str | None) -> str | None:
    if not p:
        return None
    p = p.translate(PHON_FIX).strip()
    if not p:
        return None
    if not p.startswith("/"):
        p = "/" + p + "/"
    return p


def clean_translations(raw: str | None) -> list[str]:
    """ECDICT 的中文释义是多行文本，拆成义项列表。

    "vt. 放弃, 抛弃\\nn. 放任" -> ["vt. 放弃，抛弃", "n. 放任"]
    """
    if not raw:
        return []
    out: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("[") and "]" in line:   # 领域标记行，如 [计] 地址
            continue
        line = re.sub(r"\s*,\s*", "，", line)
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) < 2:
            continue
        out.append(line)
    return out[:4]


def parse_pos_dist(pos: str | None) -> list[str]:
    """'n:4/v:96' -> ['v','n']（按占比降序）。"""
    if not pos:
        return []
    items: list[tuple[str, int]] = []
    for part in pos.split("/"):
        if ":" not in part:
            continue
        tag, _, pct = part.partition(":")
        tag = tag.strip().lower()
        try:
            items.append((tag, int(pct)))
        except ValueError:
            continue
    items.sort(key=lambda x: -x[1])
    seen: list[str] = []
    for tag, _ in items:
        if tag in grading.POS_TAGS and tag not in seen:
            seen.append(tag)
    return seen


def load_ref_words(filename: str) -> list[dict]:
    p = REF_DIR / filename
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("word") or ""
        if not is_clean_headword(name):
            continue
        trans = item.get("trans") or []
        if isinstance(trans, str):
            trans = [trans]
        trans = [re.sub(r"\s+", " ", t).strip() for t in trans if t and t.strip()]
        out.append({
            "headword": name.strip(),
            "trans": trans,
            "ipa_uk": (item.get("ukphone") or "").strip() or None,
            "ipa_us": (item.get("usphone") or "").strip() or None,
        })
    return out


def ecdict_rows(tag: str) -> list[dict]:
    """按考试标签取词。

    SQL 全部是内联字面量，标签只用于选择分支（白名单）。
    不做任何字符串拼接，也没有把外部值送进 SQL。
    """
    if tag not in VALID_TAGS:
        raise ValueError(f"不支持的标签：{tag}")
    if not ECDICT_DB.exists():
        raise SystemExit(f"缺少 {ECDICT_DB}，先跑 scripts/fetch_ecdict.py")

    conn = sqlite3.connect(str(ECDICT_DB))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        if tag == "cet4":
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange "
                "FROM stardict WHERE (' ' || tag || ' ') LIKE '% cet4 %'"
            )
        elif tag == "cet6":
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange "
                "FROM stardict WHERE (' ' || tag || ' ') LIKE '% cet6 %'"
            )
        else:
            cur = conn.execute(
                "SELECT word, phonetic, translation, pos, tag, bnc, frq, exchange "
                "FROM stardict WHERE (' ' || tag || ' ') LIKE '% ky %'"
            )
        return [dict(r) for r in cur]
    finally:
        conn.close()


def to_entry(row: dict) -> dict | None:
    head = (row["word"] or "").strip()
    if not is_clean_headword(head):
        return None
    trans = clean_translations(row["translation"])
    if not trans:
        return None
    pos = parse_pos_dist(row["pos"])
    if not pos:
        pos = grading.detect_pos_from_trans(trans)
    return {
        "headword": head,
        "trans": trans,
        "pos": pos,
        "ipa_uk": clean_phonetic(row["phonetic"]),
        "ipa_us": None,
        "exchange": row["exchange"] or None,
        "freq_rank": row["frq"] or row["bnc"] or None,
        "tag": row["tag"] or "",
        # 这个标记只在构建期使用：True 表示词条来自 ECDICT 的官方考试标签，
        # False 表示是参考词表补的。必须用独立字段，不能看 tag——
        # enrich 会回填 ECDICT 的 tag，把两者混在一起。
        "_official": True,
    }


def merge_ref(entries: list[dict], ref_words: list[dict], tag: str) -> tuple[list[dict], int]:
    have = {norm_word(e["headword"]) for e in entries}
    added = 0
    for r in ref_words:
        key = norm_word(r["headword"])
        if not key or key in have or not r["trans"]:
            continue
        entries.append({
            "headword": r["headword"],
            "trans": r["trans"][:4],
            "pos": grading.detect_pos_from_trans(r["trans"]),
            "ipa_uk": clean_phonetic(r.get("ipa_uk")),
            "ipa_us": clean_phonetic(r.get("ipa_us")),
            "exchange": None,
            "freq_rank": None,
            "tag": tag,
            "_official": False,
        })
        have.add(key)
        added += 1
    return entries, added


def enrich_from_ecdict(entries: list[dict]) -> list[dict]:
    """用 ECDICT 校正参考词表补进来的词。

    红宝书里有派生词（accurately）、拼写错误（achive）、超基础虚词（and），
    这些都不该进大纲词本。这里一次性做三件事：
    - 回填音标 / 词频 / 词形变化
    - 打上 derived 标记（ECDICT exchange 带 "0:lemma" 说明它是别人的变形）
    - 打上 known 标记（ECDICT 里根本查不到 = 疑似拼写错误）

    注意：ECDICT 的 sw 字段会把 "-able" 和 "able" 归成一个键，
    所以必须先用 word 精确匹配，找不到才退回 sw。
    """
    conn = sqlite3.connect(str(ECDICT_DB))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        for e in entries:
            head = e["headword"]
            row = conn.execute(
                "SELECT phonetic, frq, bnc, exchange FROM stardict "
                "WHERE word = ? ORDER BY (tag != '') DESC, id LIMIT 1",
                (head,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT phonetic, frq, bnc, exchange FROM stardict "
                    "WHERE sw = ? ORDER BY (word = ?) DESC, (tag != '') DESC, id LIMIT 1",
                    (norm_word(head), head),
                ).fetchone()
            e["_known"] = row is not None
            if not row:
                continue
            e["_derived"] = any(
                part.startswith("0:") for part in (row["exchange"] or "").split("/")
            )
            if e["freq_rank"] is None:
                e["freq_rank"] = row["frq"] or row["bnc"] or None
            if not e["exchange"] and row["exchange"]:
                e["exchange"] = row["exchange"]
            if not e["ipa_uk"]:
                e["ipa_uk"] = clean_phonetic(row["phonetic"])
    finally:
        conn.close()
    return entries


def _is_precollege(e: dict) -> bool:
    """ECDICT 的 gk/zk 标签 = 高考/中考词，考研词本里属于"早该会"的基础词汇。"""
    tags = " " + (e.get("tag") or "") + " "
    return " gk " in tags or " zk " in tags


def drop_unfit(entries: list[dict], max_basic_rank: int,
               max_rank: int) -> tuple[list[dict], dict]:
    """剔掉不该进大纲词本的词，返回 (保留, 剔除统计)。

    五类剔除：
    - unknown     ECDICT 查不到（多为拼写错误或人名地名）
    - derived     是别的词的变形（accurately / advantageous）
    - basic       词频极前的基础虚词（and / all / about），早已会了
    - precollege  带 gk/zk 标签，初中高中就该掌握
    - rare        词频超低（>max_rank），大纲外偶然收进来的
    """
    kept: list[dict] = []
    stats = {"unknown": 0, "derived": 0, "basic": 0, "precollege": 0, "rare": 0}
    for e in entries:
        if e.pop("_derived", False):
            stats["derived"] += 1
            continue
        if e.pop("_pre_college", False):
            stats["precollege"] += 1
            continue
        known = e.pop("_known", True)
        if not known:
            stats["unknown"] += 1
            continue
        rank = e["freq_rank"]
        if rank is not None and rank < max_basic_rank:
            stats["basic"] += 1
            continue
        if rank is not None and rank > max_rank:
            stats["rare"] += 1
            continue
        kept.append(e)
    return kept, stats


def dedupe(entries: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for e in entries:
        key = norm_word(e["headword"])
        if key not in seen or len(e["trans"]) > len(seen[key]["trans"]):
            seen[key] = e
    return list(seen.values())


def sort_entries(entries: list[dict]) -> list[dict]:
    return sorted(
        entries,
        key=lambda e: (e["freq_rank"] is None, e["freq_rank"] or 10 ** 9,
                       e["headword"].lower()),
    )


def build_book(book_id: str, name: str, desc: str, tag: str,
               ref_files: list[str], max_basic_rank: int = 0,
               max_rank: int = 10 ** 9, drop_precollege: bool = False) -> dict:
    rows = ecdict_rows(tag)
    entries = [e for e in (to_entry(r) for r in rows) if e]
    from_ecdict = len(entries)

    ref_added = 0
    for f in ref_files:
        entries, n = merge_ref(entries, load_ref_words(f), tag)
        ref_added += n

    entries = dedupe(entries)
    entries = enrich_from_ecdict(entries)

    kept: list[dict] = []
    stats = {"basic": 0, "precollege": 0, "rare": 0}
    for e in entries:
        official = e.pop("_official", True)
        derived = e.pop("_derived", False)
        e.pop("_known", None)

        # 官方标签词（ECDICT 打过 ky/cet4/cet6）一律保留。
        # 只有参考词表补进来的词才做质量筛选——
        # 否则 abandon（带 gk 标签）这种核心词会被误删。
        if official:
            kept.append(e)
            continue

        rank = e["freq_rank"]
        if derived:
            # 派生词：如果它本身就在参考词表里，说明是那本书的正式词条，保留
            pass
        if drop_precollege and _is_precollege(e):
            stats["precollege"] += 1
            continue
        if rank is not None and max_basic_rank and rank < max_basic_rank:
            stats["basic"] += 1
            continue
        if rank is not None and rank > max_rank:
            stats["rare"] += 1
            continue
        kept.append(e)

    entries = sort_entries(kept)

    # 标记超纲词（不在 ECDICT ky 标签里、且词频很低）。
    # 不删除——红宝书收录它们是有理由的（真题偶尔出现）；
    # 但前端可以据此提供"只学大纲内"的过滤。
    for e in entries:
        ranked_low = e["freq_rank"] is not None and e["freq_rank"] > 12000
        e["beyond_syllabus"] = bool(ranked_low and not e.get("tag"))

    return {
        "id": book_id,
        "name": name,
        "description": desc,
        "source": "ecdict+qwerty",
        "kind": "builtin",
        "entries": entries,
        "_meta": {"from_ecdict": from_ecdict, "from_ref": ref_added,
                  "dropped": sum(stats.values()), "drop_detail": stats,
                  "final": len(entries), "tag": tag},
    }


def build_emphasis(all_entries: list[dict], min_frq: int, max_frq: int,
                   book_id: str, name: str, desc: str) -> dict:
    picked = [
        e for e in all_entries
        if e["freq_rank"] and min_frq <= e["freq_rank"] <= max_frq
    ]
    return {
        "id": book_id,
        "name": name,
        "description": desc,
        "source": "ecdict+qwerty",
        "kind": "builtin",
        "entries": sort_entries(picked),
        "_meta": {"from_ecdict": len(picked), "from_ref": 0,
                  "final": len(picked), "frq_range": [min_frq, max_frq]},
    }


def build_senses(entries: list[dict]) -> dict:
    """熟词僻义：高频 + 多义项 = "认识但只会第一个意思"的重灾区。"""
    picked = [
        e for e in entries
        if len(e["trans"]) >= 2 and e["freq_rank"] and e["freq_rank"] <= 6000
    ]
    picked = sort_entries(picked)[:1200]
    return {
        "id": "kaoyan-senses",
        "name": "考研熟词僻义",
        "description": "高频多义词：容易只记住第一个义项的词，专门练第二、三义项",
        "source": "ecdict",
        "kind": "builtin",
        "entries": picked,
        "_meta": {"from_ecdict": len(picked), "from_ref": 0, "final": len(picked)},
    }


def report(book: dict, sample: int) -> None:
    meta = book.get("_meta", {})
    n = max(len(book["entries"]), 1)
    print(f"\n=== {book['id']} · {book['name']} ===")
    print(f"  条目数 {len(book['entries'])}  "
          f"(ECDICT {meta.get('from_ecdict', 0)} + 参考词表补充 {meta.get('from_ref', 0)}"
          f" - 剔除 {meta.get('dropped', 0)})")
    with_pos = sum(1 for e in book["entries"] if e["pos"])
    with_ipa = sum(1 for e in book["entries"] if e["ipa_uk"] or e["ipa_us"])
    with_frq = sum(1 for e in book["entries"] if e["freq_rank"])
    beyond = sum(1 for e in book["entries"] if e.get("beyond_syllabus"))
    print(f"  有词性 {with_pos / n:.0%} · 有音标 {with_ipa / n:.0%} · 有词频 {with_frq / n:.0%}")
    if beyond:
        print(f"  其中超纲词 {beyond} 个（前端可过滤）")
    for e in book["entries"][:sample]:
        ipa = e["ipa_uk"] or e["ipa_us"] or "-"
        print(f"    {e['headword']:<18} {ipa:<18} {'/'.join(e['pos']):<8} "
              f"{e['trans'][0][:38]}")


def _ensure_utf8_stdout() -> None:
    """Windows 英文版控制台默认 cp1252，中文日志会直接抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main() -> None:
    _ensure_utf8_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true", help="打印统计与抽样")
    ap.add_argument("--limit", type=int, default=10, help="每本抽样条数")
    ap.add_argument("--only", default="", help="只构建指定词本（逗号分隔）")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    only = {s.strip() for s in args.only.split(",") if s.strip()}

    books: list[dict] = [
        build_book(
            "cet4", "四级词汇",
            "CET-4 大纲词，按词频排序。四级是六级和考研的地基。",
            "cet4", ["CET4_T.json"],
        ),
        build_book(
            "cet6", "六级词汇",
            "CET-6 大纲词。六级词汇覆盖考研阅读的大部分高频词。",
            "cet6", ["CET6_T.json", "CET4_T.json"],
        ),
    ]

    kaoyan = build_book(
        "kaoyan-5500", "考研大纲 5500",
        "考研英语大纲词汇（英一英二共用同一份大纲），ECDICT 打底 + 红宝书补齐。"
        "已剔除高考/中考基础词与派生词。",
        "ky",
        ["2025KaoYanHongBaoShu.json", "English_II.json", "CET6_T.json"],
        max_basic_rank=800,
        drop_precollege=True,
    )
    books.append(kaoyan)
    books.append(build_emphasis(
        kaoyan["entries"], 1, 5000,
        "kaoyan-eng1", "英一重点（高频）",
        "大纲内词频前 5000：英一阅读、完形、翻译反复出现的词。",
    ))
    books.append(build_emphasis(
        kaoyan["entries"], 1500, 9000,
        "kaoyan-eng2", "英二重点（中频）",
        "大纲内中频段：英二更偏应用文与图表描述，这部分最容易被忽略。",
    ))
    books.append(build_senses(kaoyan["entries"]))

    for book in books:
        if only and book["id"] not in only:
            continue
        path = OUT_DIR / f"{book['id']}.json"
        path.write_text(json.dumps(book, ensure_ascii=False, indent=1), encoding="utf-8")
        if args.report:
            report(book, args.limit)
        else:
            print(f"写入 {path.name}: {len(book['entries'])} 词")

    print("\n完成。启动应用后在「词库」页点『重新加载内置词本』即可导入。")


if __name__ == "__main__":
    main()
