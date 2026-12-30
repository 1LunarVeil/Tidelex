"""API 路由：把 core 层暴露成 REST。

约定：所有响应都是 JSON；错误统一 {detail: str}。
AI 调用全部经 router 做降级，失败返回规则结果或明确错误，不会挂住界面。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..core import (
    analytics, backup, config, db, diagnosis, grading, mistakes, online_wordbooks,
    plan_adjust, scheduler, sentences as sentences_mod, vocab, wordbook_builder,
)
from ..core.ai import client, prompts, router as ai_router
from ..core.config import VOICES
from ..core.speech import tts

api = APIRouter(prefix="/api")


# ---------------- 学习 ----------------

@api.get("/today")
def get_today(wordbook_id: str | None = None):
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    ov = analytics.overview(wb)
    new_per_day = db.get_int_setting("new_per_day", 45)
    review_per_day = db.get_int_setting("review_per_day", 150)
    quota = scheduler.remaining_quota(wb, new_per_day, review_per_day)
    pause_new = db.get_setting("plan_pause_new", "0") == "1"
    plan = plan_adjust.build_daily_plan(wb)
    today_new = int(plan.get("plan_new", 0))
    today_review = int(plan.get("plan_review", quota["review"]))
    return {
        **ov,
        "new_per_day": new_per_day,
        "review_per_day": review_per_day,
        "today_new": today_new,
        "today_review": today_review,
        "new_used": quota["new_used"],
        "review_used": quota["review_used"],
        "pause_new": pause_new,
        "projection": analytics.projected_finish(wb),
        "wordbook_exists": vocab.get_wordbook(wb) is not None,
    }


def _today_plan_budget(wb: str) -> dict:
    """读取（或即时生成）今日计划预算，供 /api/queue 与 /api/plan/today 共用。"""
    return plan_adjust.build_daily_plan(wb)


@api.get("/queue")
def get_queue(
    wordbook_id: str | None = None,
    mode: str = scheduler.QUEUE_MIXED,
    limit: int = 0,
    focus: str = "",
):
    """练习队列：预算统一来自 build_daily_plan，避免计划与队列各算一套。

    focus 为空时使用当前计划重点；显式传入 focus 时按该重点重算预算
    （用于计划页「去听写」等临时入口，不改变已保存设置）。
    """
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    mode = mode if mode in (scheduler.QUEUE_MIXED, scheduler.QUEUE_REVIEW, scheduler.QUEUE_MISTAKES) else scheduler.QUEUE_MIXED
    focus = focus if focus in {"mixed", "review", "mistakes", "sentences", "dictation"} else ""
    new_per_day = db.get_int_setting("new_per_day", 45)
    review_per_day = db.get_int_setting("review_per_day", 150)
    plan = plan_adjust.build_daily_plan(wb, focus_override=focus or None)
    plan_focus = plan.get("focus") or "mixed"

    if mode == scheduler.QUEUE_MIXED and plan_focus == "review":
        # 计划重点为复习时，队列同样不再下发新词（与今日计划一致）
        items = scheduler.build_queue(
            wb, 0, review_per_day, mode=scheduler.QUEUE_REVIEW,
            limit=max(0, limit), focus=plan_focus, new_cap=0,
            review_cap=int(plan.get("due_review_budget", 0)),
        )
    elif mode == scheduler.QUEUE_MIXED and plan_focus == "mistakes":
        mistake_budget = int(plan.get("mistakes_budget", 0))
        if mistake_budget > 0:
            items = scheduler.build_queue(
                wb, 0, review_per_day, mode=scheduler.QUEUE_MISTAKES,
                limit=max(0, limit), focus=plan_focus, new_cap=0,
                review_cap=mistake_budget,
            )
        else:
            # 错题专项下无错题（或今日已练完）时回退到期复习，与计划里的回退任务一致
            items = scheduler.build_queue(
                wb, 0, review_per_day, mode=scheduler.QUEUE_REVIEW,
                limit=max(0, limit), focus=plan_focus, new_cap=0,
                review_cap=int(plan.get("plan_review", 0)),
            )
    elif mode == scheduler.QUEUE_MIXED:
        items = scheduler.build_queue(
            wb, new_per_day, review_per_day,
            min_rank=scheduler._min_rank_setting(), mode=mode,
            limit=max(0, limit), focus=plan_focus,
            new_cap=int(plan.get("plan_new", 0)),
            review_cap=int(plan.get("plan_review", 0)),
        )
    elif mode == scheduler.QUEUE_REVIEW:
        items = scheduler.build_queue(
            wb, 0, review_per_day, mode=mode, limit=max(0, limit), focus=plan_focus,
            new_cap=0, review_cap=int(plan.get("due_review_budget", 0)),
        )
    else:
        # 错题专项：与计划里的 mistakes_budget 同源（已扣当日已练、受配额与时长约束）
        items = scheduler.build_queue(
            wb, 0, review_per_day, mode=mode, limit=max(0, limit), focus=plan_focus,
            new_cap=0, review_cap=int(plan.get("mistakes_budget", 0)),
        )
    return {
        "wordbook_id": wb,
        "mode": mode,
        "focus": plan_focus,
        "count": len(items),
        "items": [item.__dict__ for item in items],
    }


class AnswerIn(BaseModel):
    wordbook_id: str = Field(min_length=1, max_length=64)
    word_id: int = Field(gt=0)
    mode: str = Field(default="spell", max_length=20)
    answer: str = Field(default="", max_length=1000)
    elapsed_ms: int = Field(default=0, ge=0, le=600_000)
    self_rating: int | None = Field(default=None, ge=1, le=4)
    client_token: str = Field(default="", max_length=80)


@api.post("/answer")
def post_answer(body: AnswerIn):
    with db.get_db() as conn:
        entry = conn.execute(
            """SELECT w.headword,
                      COALESCE(e.trans_json, w.trans_json) AS trans_json,
                      COALESCE(NULLIF(e.exchange, ''), w.exchange) AS exchange
               FROM wordbook_entries e
               JOIN wordbooks wb ON wb.id = e.wordbook_id
               JOIN words w ON w.id = e.word_id
               WHERE e.wordbook_id = ? AND e.word_id = ?""",
            (body.wordbook_id, body.word_id),
        ).fetchone()
    if not entry:
        raise HTTPException(404, "词条不在当前词本中，或词本已不存在")

    trans = json.loads(entry["trans_json"] or "[]")
    mode = body.mode if body.mode in (
        scheduler.MODE_SPELL, scheduler.MODE_DICTATION,
        scheduler.MODE_RECALL, scheduler.MODE_RECOGNIZE,
    ) else scheduler.MODE_SPELL

    if mode in (scheduler.MODE_SPELL, scheduler.MODE_DICTATION):
        res = grading.grade_spell(entry["headword"], body.answer, entry["exchange"])
        rating, correct, verdict = res.rating, res.correct, res.verdict
        detail = {"hint": res.hint, "distance": res.distance,
                  "matched_form": res.matched_form}
        expected = entry["headword"]
    elif mode == scheduler.MODE_RECALL:
        res = grading.grade_recall(trans, body.answer)
        rating, correct, verdict = res.rating, res.correct, res.verdict
        detail = {"hint": res.hint, "coverage": round(res.coverage, 3),
                  "hit": res.hit, "missed": res.missed}
        expected = "；".join(trans)
    else:
        rating = body.self_rating or 3
        correct = rating >= 3
        verdict = "self"
        detail = {"hint": ""}
        expected = "；".join(trans)
        mode = scheduler.MODE_RECOGNIZE

    elapsed = max(0, min(int(body.elapsed_ms), 600_000))
    out = scheduler.apply_review(
        body.wordbook_id, body.word_id, mode,
        rating, correct, elapsed, body.answer,
        client_token=body.client_token.strip(),
        attempt={
            "prompt": str(body.word_id),
            "expected": expected,
            "verdict": verdict,
            "score": float(rating),
            "feedback": {**detail, "mode": mode},
        },
    )

    return {
        **out,
        "verdict": verdict,
        "correct": correct,
        "rating": rating,
        "expected": expected,
        "detail": detail,
    }


# ---------------- 词库 ----------------

@api.get("/wordbooks")
def get_wordbooks():
    return {
        "items": vocab.list_wordbooks(),
        "voices": VOICES,
        "empty": len(vocab.list_wordbooks()) == 0,
    }


@api.get("/wordbooks/builtin")
def list_builtin_wordbooks():
    if not config.WORDBOOK_DIR.exists():
        return {"items": [], "hint": "词本尚未生成，可使用「下载 ECDICT 并构建词本」。"}
    existing = {w["id"] for w in vocab.list_wordbooks()}
    online_ids = online_wordbooks.catalog_local_ids()
    items = []
    for p in sorted(config.WORDBOOK_DIR.glob("*.json")):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("kind") == "online":
            # 在线下载的词本属于本地词本，不重复列为内置词本
            continue
        wb_id = payload.get("id", p.stem)
        if wb_id in existing:
            # 已经导入本地词本的构建模板不重复展示；删除本地词本后可重新构建
            continue
        if wb_id in online_ids:
            # 四级/六级等与在线词本同一套词表：统一由在线词本槽位提供，避免两处重复
            continue
        items.append({
            "id": wb_id,
            "name": payload.get("name", p.stem),
            "description": payload.get("description", ""),
            "count": len(payload.get("entries") or []),
            "imported": False,
            "source": payload.get("source", ""),
        })
    return {"items": items}


@api.post("/wordbooks/builtin/load")
def load_builtin_wordbooks(only: str = "", reload_all: bool = False):
    if not config.WORDBOOK_DIR.exists():
        raise HTTPException(400, "词本尚未生成，可使用「下载 ECDICT 并构建词本」。")
    wanted = {s.strip() for s in only.split(",") if s.strip()}
    existing = {w["id"] for w in vocab.list_wordbooks()}
    online_ids = online_wordbooks.catalog_local_ids()
    loaded = []
    for p in sorted(config.WORDBOOK_DIR.glob("*.json")):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        wb_id = payload.get("id", p.stem)
        if payload.get("kind") == "online":
            continue
        if wanted and wb_id not in wanted:
            continue
        if wb_id in online_ids:
            # 与在线词本共用槽位：只允许通过在线词本下载，避免内置/在线两份同名词本
            loaded.append({"id": wb_id, "error": "该词本请从「在线词本」下载"})
            continue
        if wb_id in existing and not reload_all:
            continue
        try:
            result = vocab.load_wordbook(payload, overwrite=True)
            loaded.append(result)
        except ValueError as exc:
            loaded.append({"id": wb_id, "error": str(exc)})
    return {"loaded": loaded}


@api.get("/wordbooks/build/status")
def build_status():
    return {**wordbook_builder.status(), "ecdict_ready": wordbook_builder.ecdict_ready(),
            "local_refs": wordbook_builder.local_ref_available()}


@api.post("/wordbooks/build/start")
def build_start():
    try:
        return wordbook_builder.start_build(raise_if_running=True)
    except wordbook_builder.BuildConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@api.post("/wordbooks/build/cancel")
def build_cancel():
    return {"cancelled": wordbook_builder.cancel(), **wordbook_builder.status()}


@api.get("/wordbooks/online")
def online_wordbooks_catalog():
    """在线词本目录：固定、已核对的上游链接（不接收外部 URL）。"""
    return {
        "items": online_wordbooks.catalog_for_client(),
        "source": "qwerty-learner",
        "license": online_wordbooks.QWERTY_LICENSE,
        "source_url": online_wordbooks.QWERTY_REPO,
        "commit": online_wordbooks.QWERTY_COMMIT,
    }


@api.post("/wordbooks/online/{item_id}/download")
def download_online_wordbook(item_id: str):
    if online_wordbooks.get_item(item_id) is None:
        raise HTTPException(404, "词本不在在线目录中")
    try:
        return online_wordbooks.download_and_import(item_id)
    except online_wordbooks.CatalogError as exc:
        raise HTTPException(503, str(exc)) from exc


class WordbookImport(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=120)
    description: str = Field(default="", max_length=500)
    entries: list[dict] = Field(default_factory=list, max_length=20_000)
    source: str = Field(default="user", max_length=40)
    kind: str = Field(default="imported", max_length=20)


@api.post("/wordbooks")
def create_wordbook(body: WordbookImport):
    # 普通导入不允许覆盖 ECDICT 构建的内置词本或在线词本保留 id
    if not vocab.valid_wordbook_id(body.id):
        raise HTTPException(400, "词本 id 只能包含字母、数字、下划线与连字符（1-64 字符）")
    if body.id in vocab.reserved_builtin_ids() or body.id in online_wordbooks.catalog_local_ids():
        raise HTTPException(409, "该 id 属于系统词本保留 id，请换一个词本 id")
    if not body.entries:
        raise HTTPException(400, "词本里没有词条")
    try:
        payload = body.model_dump()
        payload["kind"] = "imported" if payload.get("kind") not in {"imported"} else payload["kind"]
        # 先校验并入库，成功后才写 JSON 文件，避免非法词本在磁盘留下模板
        result = vocab.load_wordbook(payload)
        vocab.save_payload_file(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return result


def _run_upload(data: bytes, filename: str, name: str, wordbook_id: str) -> dict:
    """在线程池中解析并导入上传的词本（避免阻塞事件循环）。"""
    entries = vocab.detect_and_parse(filename or "list.txt", data)
    if not entries:
        raise ValueError("没有解析出词条，检查文件格式")

    wb_id = (wordbook_id or "").strip()
    if not wb_id:
        # 默认 id：时间戳 + 随机后缀，循环查重，避免同日同数量文件相撞
        import secrets as _secrets

        for _ in range(20):
            candidate = f"user-{int(__import__('time').time())}-{_secrets.token_hex(3)}"
            if vocab.get_wordbook(candidate) is None:
                wb_id = candidate[:64]
                break
        else:
            wb_id = f"user-{_secrets.token_hex(8)}"[:64]
    if not vocab.valid_wordbook_id(wb_id):
        raise ValueError("词本 id 只能包含字母、数字、下划线与连字符（1-64 字符）")
    if wb_id in vocab.reserved_builtin_ids() or wb_id in online_wordbooks.catalog_local_ids():
        raise ValueError("该 id 属于系统词本保留 id，请换一个词本 id")
    display_name = (name or (Path(filename or "词本").stem))[:80]
    payload = {
        "id": wb_id,
        "name": display_name,
        "description": f"导入自 {(filename or '')[:120]}",
        "entries": entries,
        "source": "user",
        "kind": "imported",
    }
    result = vocab.load_wordbook(payload)
    vocab.save_payload_file(payload)
    return result


@api.post("/wordbooks/upload")
async def upload_wordbook(
    file: UploadFile = File(...),
    name: str = Query(default="", max_length=120),
    wordbook_id: str = Query(default="", max_length=64),
):
    # 分块读取并在超过上限时立即中止，避免把超大文件整个读入内存
    limit = 20 * 1024 * 1024
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, "文件超过 20MB")
        chunks.append(chunk)
    data = b"".join(chunks)
    from starlette.concurrency import run_in_threadpool

    try:
        return await run_in_threadpool(
            _run_upload, data, file.filename or "list.txt", name, wordbook_id
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, f"导入失败：{exc}") from exc


@api.delete("/wordbooks/{wordbook_id}")
def remove_wordbook(wordbook_id: str):
    try:
        result = vocab.delete_wordbook(wordbook_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    plan_adjust.invalidate_today_plan()
    return {"ok": True, **result}


@api.get("/wordbooks/{wordbook_id}/export")
def export_wordbook(wordbook_id: str):
    try:
        return vocab.export_wordbook_payload(wordbook_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@api.get("/words")
def search_words(
    q: str = "",
    wordbook_id: str | None = None,
    state: str = "all",
    limit: int = 120,
    offset: int = 0,
):
    limit = max(1, min(limit, 300))
    return vocab.search_words(q, wordbook_id, state, limit, offset)


@api.get("/words/{word_id}")
def word_detail(word_id: int, wordbook_id: str | None = None):
    w = vocab.get_word(word_id, wordbook_id)
    if not w:
        raise HTTPException(404, "词条不存在")
    return w


@api.get("/lookup")
def lookup_word(q: str = Query(min_length=1, max_length=80), wordbook_id: str | None = None):
    return {"items": vocab.lookup(q, wordbook_id=wordbook_id)}


# ---------------- 朗读 ----------------

@api.get("/tts")
def get_tts(
    text: str,
    voice: str | None = None,
    rate: int | None = None,
    engine: str | None = None,
):
    voice = voice or db.get_setting("tts_voice", "en-US-AriaNeural")
    if voice not in {v["id"] for v in VOICES}:
        raise HTTPException(400, "不支持的朗读音色")
    rate = rate if rate is not None else db.get_int_setting("tts_rate", 0)
    rate = max(-50, min(30, int(rate)))
    engine = engine or db.get_setting("tts_engine", "auto")
    if engine not in {"auto", "sapi", "edge"}:
        raise HTTPException(400, "不支持的朗读引擎")

    clean = (text or "").strip()
    if not clean:
        raise HTTPException(400, "没有要朗读的内容")
    if len(clean) > 1500:
        raise HTTPException(400, "文本太长，请分段朗读")

    try:
        path, used = tts.synthesize(clean, voice, rate, engine)
    except tts.TTSError as exc:
        raise HTTPException(503, str(exc)) from exc
    media = "audio/wav" if path.suffix == ".wav" else "audio/mpeg"
    return FileResponse(
        path,
        media_type=media,
        headers={"X-TTS-Engine": used, "Cache-Control": "public, max-age=86400"},
    )


@api.get("/tts/voices")
def get_voices(force: bool = False):
    status = tts.engine_status(force=force)
    return {"presets": VOICES, "sapi": [v["name"] for v in status.get("voices", [])], "status": status}


# ---------------- 翻译与 AI ----------------

class TranslateIn(BaseModel):
    source: str = Field(max_length=4000)
    answer: str = Field(default="", max_length=4000)
    direction: str = Field(default="en2zh", max_length=10)
    reference: str | None = Field(default=None, max_length=4000)
    key_terms: list[str] | None = Field(default=None, max_length=20)
    persist: bool = True


@api.post("/translate/grade")
def grade_translation(body: TranslateIn):
    cache_key = _translation_cache_key(body)
    cached = _read_translation_cache(cache_key)
    if cached is not None:
        if body.persist:
            _record_translate_attempt(body, cached)
        return cached

    result = prompts.grade_translation_with_fallback(
        body.source, body.answer, body.direction, body.reference, body.key_terms
    )
    if result.get("engine") == "ai":
        _write_translation_cache(cache_key, result)

    if body.persist:
        _record_translate_attempt(body, result)
    return result


def _record_translate_attempt(body: TranslateIn, result: dict) -> None:
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO attempts(kind, prompt, expected, answer, verdict,
                                    score, feedback_json, created_at)
               VALUES ('translate', ?, ?, ?, ?, ?, ?, ?)""",
            (
                body.source, body.reference or "", body.answer,
                result.get("engine", "rule"), float(result.get("score", 0)),
                json.dumps(result, ensure_ascii=False), db.utcnow(),
            ),
        )


def _translation_cache_key(body: TranslateIn) -> str:
    import hashlib

    raw = json.dumps(
        [body.direction, body.source.strip(), body.answer.strip(),
         (body.reference or "").strip()],
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _read_translation_cache(key: str) -> dict | None:
    from datetime import datetime, timedelta, timezone

    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT feedback_json FROM attempts
               WHERE kind = 'translate-cache' AND prompt = ?
                 AND created_at >= ?
               ORDER BY id DESC LIMIT 1""",
            (key, cutoff),
        ).fetchone()
    if not row or not row["feedback_json"]:
        return None
    try:
        data = json.loads(row["feedback_json"])
    except json.JSONDecodeError:
        return None
    data["cached"] = True
    return data


def _write_translation_cache(key: str, result: dict) -> None:
    from datetime import datetime, timedelta, timezone

    cutoff = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO attempts(kind, prompt, expected, answer, verdict,
                                    score, feedback_json, created_at)
               VALUES ('translate-cache', ?, '', '', 'ai', ?, ?, ?)""",
            (key, float(result.get("score", 0)),
             json.dumps(result, ensure_ascii=False), db.utcnow()),
        )
        conn.execute(
            "DELETE FROM attempts WHERE kind = 'translate-cache' AND created_at < ?",
            (cutoff,),
        )


class AiTextIn(BaseModel):
    sentence: str = Field(default="", max_length=4000)
    translation: str | None = Field(default=None, max_length=4000)
    word: str = Field(default="", max_length=80)
    trans: list[str] = Field(default_factory=list, max_length=12)
    pos: list[str] = Field(default_factory=list, max_length=12)
    mode: str = Field(default="spell", max_length=20)
    attempt: str = Field(default="", max_length=500)
    hints_used: int = Field(default=0, ge=0, le=20)
    example: str = Field(default="", max_length=1000)
    exchange: str = Field(default="", max_length=500)


@api.post("/ai/explain")
def ai_explain(body: AiTextIn):
    sentence = (body.sentence or "").strip()
    if not sentence:
        raise HTTPException(400, "缺少句子")
    res = prompts.explain_sentence(sentence, body.translation)
    if res is None:
        return {
            "text": sentences_mod.local_structure_hint(sentence),
            "engine": "rule", "model": "", "degraded": True,
        }
    return res


@api.post("/ai/word")
def ai_word(body: AiTextIn):
    word = (body.word or "").strip()
    if not word:
        raise HTTPException(400, "缺少单词")
    res = prompts.word_detail(word, body.trans or [], body.pos or [])
    if res is None:
        raise HTTPException(503, "AI 端点暂不可用，请检查设置中的模型配置")
    return res


@api.post("/ai/hint")
def ai_hint(body: AiTextIn):
    """学习卡的分级提示：AI 优先，失败自动降级到本地规则提示。"""
    word = (body.word or "").strip()
    if not word:
        raise HTTPException(400, "缺少单词")
    trans = body.trans or []
    pos = body.pos or []
    mode = body.mode or "spell"
    attempt = body.attempt or ""
    used = int(body.hints_used or 0)

    res = prompts.hint_for_word(word, trans, pos, mode, attempt, used)
    if res is not None:
        return res
    return plan_adjust.local_hint(word, trans, mode, used)


@api.post("/ai/quiz")
def ai_quiz(body: AiTextIn):
    """针对一个词生成 3 道练习题；AI 失败降级为规则题库。"""
    word = (body.word or "").strip()
    if not word:
        raise HTTPException(400, "缺少单词")
    trans = body.trans or []
    pos = body.pos or []
    res = prompts.generate_quiz(word, trans, pos, body.example or "")
    if res is not None:
        return res
    exchange = body.exchange or ""
    return {
        "items": _rule_quiz(word, trans, exchange),
        "engine": "rule",
        "model": "",
    }


def _rule_quiz(word: str, trans: list[str], exchange: str = "") -> list[dict]:
    items: list[dict] = []
    definition = "；".join(trans[:2]) or "该词"
    items.append({
        "kind": "cloze",
        "stem": f"请根据释义填出单词：{definition}（{len(word)} 个字母）",
        "answer": word,
        "explanation": f"目标词是 {word}。",
    })
    forms = []
    for part in (exchange or "").split("/"):
        if ":" in part:
            _, _, form = part.partition(":")
            if form and form.lower() != word.lower():
                forms.append(form.strip())
    if forms:
        items.append({
            "kind": "translate",
            "stem": f"写出 {word} 的词形变化（至少一个，如：{forms[0]}）",
            "answer": forms[0],
            "explanation": "词形变化： " + "、".join(forms[:4]),
        })
    items.append({
        "kind": "translate",
        "stem": f"用中文写出 {word} 的核心意思",
        "answer": definition,
        "explanation": "对照释义检查是否答全核心义项。",
    })
    return items


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    context: dict | None = None
    save: bool = True
    allow_cloud: bool = False
    consent_token: str = Field(default="", max_length=80)


# 云端外发一次性确认码：challenge -> (摘要, 过期时间)，短 TTL、单次消费
_consent_challenges: dict[str, dict] = {}
_consent_lock = __import__("threading").Lock()
_CONSENT_TTL = 120.0


def _context_digest(question: str, context: dict | None) -> str:
    import hashlib

    raw = json.dumps([question, context or {}], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _issue_consent_challenge(question: str, context: dict | None) -> str:
    import secrets as _secrets
    import time as _time

    code = _secrets.token_urlsafe(16)
    with _consent_lock:
        now = _time.time()
        for key in [k for k, v in _consent_challenges.items() if v["expires"] < now]:
            _consent_challenges.pop(key, None)
        _consent_challenges[code] = {
            "digest": _context_digest(question, context),
            "expires": now + _CONSENT_TTL,
        }
    return code


def _consume_consent_challenge(code: str, question: str, context: dict | None) -> bool:
    import time as _time

    if not code:
        return False
    with _consent_lock:
        entry = _consent_challenges.pop(code, None)
    if not entry or entry["expires"] < _time.time():
        return False
    return entry["digest"] == _context_digest(question, context)


@api.post("/ai/chat")
def ai_chat(body: ChatIn):
    question = (body.question or "").strip()
    if not question:
        raise HTTPException(400, "请输入问题")
    if body.context is not None:
        ctx_raw = json.dumps(body.context, ensure_ascii=False)
        if len(ctx_raw) > 16_000:
            raise HTTPException(413, "上下文过大")

    consent = db.get_setting("cloud_share_consent", "0") == "1"
    # 只对「对话助教」实际路由到的第一个可用端点判断是否云端：
    # 云端仅用于翻译/批改时，不应每次聊天都要求外发确认。
    has_cloud = _role_routes_to_cloud("chat") or _has_cloud_candidate("chat")
    if has_cloud and not consent:
        # 服务端一次性确认：请求体 allow_cloud 不再单独构成同意
        if not _consume_consent_challenge(body.consent_token, question, body.context):
            challenge = _issue_consent_challenge(question, body.context)
            return {
                "text": "当前对话助教使用云端模型，尚未确认是否允许将上下文发送到云端。"
                        "请确认本次发送，或先在设置 → 云端与隐私中确认，或切回本地模型。",
                "engine": "rule",
                "model": "",
                "needs_consent": True,
                "consent_token": challenge,
            }

    if body.save:
        with db.get_db() as conn:
            conn.execute(
                "INSERT INTO chat_messages(role, content, engine, model, created_at) "
                "VALUES ('user', ?, '', '', ?)",
                (question[:4000], db.utcnow()),
            )

    res = prompts.chat_with_context(question, body.context, allow_cloud=True)
    if res is None:
        reply = _rule_chat_reply(question, body.context)
        out = {"text": reply, "engine": "rule", "model": "", "degraded": True}
    else:
        out = res

    if body.save:
        with db.get_db() as conn:
            conn.execute(
                "INSERT INTO chat_messages(role, content, engine, model, created_at) "
                "VALUES ('assistant', ?, ?, ?, ?)",
                (out["text"][:8000], out.get("engine", ""), out.get("model", ""), db.utcnow()),
            )
    return out


def _has_enabled_cloud() -> bool:
    for p in ai_router.list_providers():
        if p.enabled and (p.kind or "local") != "local" and p.model:
            return True
    return False


def _has_cloud_candidate(role: str) -> bool:
    """该角色候选链路中是否存在已启用的云端端点（本地失败可能回退到它）。"""
    rmodels = ai_router.role_models()
    preferred = ai_router.role_map().get(role, "")
    for p in ai_router._candidates(role):
        model = rmodels.get(role, "") if p.name == preferred else ""
        model = model or p.model
        if p.enabled and model and (p.kind or "local") != "local":
            return True
    return False


def _role_routes_to_cloud(role: str) -> bool:
    """该角色按候选顺序第一个可用端点是否云端（未选模型的端点跳过）。"""
    rmodels = ai_router.role_models()
    preferred = ai_router.role_map().get(role, "")
    for p in ai_router._candidates(role):
        model = rmodels.get(role, "") if p.name == preferred else ""
        model = model or p.model
        if p.enabled and model:
            return (p.kind or "local") != "local"
    return False


def _rule_chat_reply(question: str, context: dict | None) -> str:
    ctx = context or {}
    lines = ["AI 助教暂不可用（未配置模型或端点离线）。先给出本地提示："]
    word = ctx.get("word") or {}
    if isinstance(word, dict) and word.get("headword"):
        lines.append(f"- 当前单词：{word['headword']}（{'；'.join(word.get('trans') or [])[:60]}）")
    if word and context.get("sentence"):
        lines.append(f"- 当前句子：{str(context['sentence'])[:120]}")
    if "计划" in question or "时间" in question or "怎么学" in question:
        lines.append("- 学习计划可在「计划」页调整；你也可以提交今日状态，让规则引擎给出建议。")
    elif "翻译" in question:
        lines.append("- 翻译批改在「翻译」页；无 AI 时提供基于术语覆盖与长度比例的粗评。")
    elif "句子" in question or "长难句" in question:
        lines.append("- 长难句页的「讲结构」会给出本地连接词与从句信号提示。")
    lines.append("配置本地模型或云端 API 后，可在这里获得更具体的讲解与计划建议。")
    return "\n".join(lines)


@api.get("/ai/chat/history")
def chat_history(limit: int = 50):
    limit = max(1, min(limit, 200))
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM chat_messages ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return {"items": [dict(r) for r in reversed(rows)]}


@api.delete("/ai/chat/history")
def clear_chat_history():
    with db.get_db() as conn:
        conn.execute("DELETE FROM chat_messages")
    return {"ok": True}


# ---------------- 句子库 ----------------

class SentencesIn(BaseModel):
    text: str = Field(default="", max_length=500_000)
    items: list[dict] = Field(default_factory=list, max_length=2000)
    source: str = Field(default="", max_length=120)
    min_words: int = Field(default=0, ge=0, le=500)
    max_words: int = Field(default=0, ge=0, le=500)
    auto_split: bool = True


@api.post("/sentences/import")
def import_sentences(body: SentencesIn):
    items = list(body.items)
    if not items and body.text.strip():
        if body.auto_split:
            items = [{"en": s} for s in sentences_mod.split_sentences(body.text)]
        else:
            items = [
                {"en": ln.strip()}
                for ln in body.text.splitlines()
                if ln.strip()
            ]
    if not items:
        raise HTTPException(400, "没有可导入的内容")
    clean_items = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise HTTPException(400, f"第 {idx + 1} 条句子格式不正确")
        en = item.get("en")
        if not isinstance(en, str) or not en.strip():
            continue
        zh = item.get("zh")
        if zh is not None and not isinstance(zh, str):
            raise HTTPException(400, f"第 {idx + 1} 条句子的译文格式不正确")
        clean_items.append({
            "en": en[:4000],
            "zh": (zh or "")[:4000],
            "source": str(item.get("source") or "")[:120],
            "level": str(item.get("level") or "")[:10],
            "notes": str(item.get("notes") or "")[:4000],
        })
    if not clean_items:
        raise HTTPException(400, "没有可导入的内容")

    result = sentences_mod.add_sentences(
        clean_items, source=body.source,
        min_words=body.min_words, max_words=body.max_words,
    )
    return {**result, "checked": len(items)}


@api.post("/sentences/samples")
def import_sample_sentences():
    """导入内置自编示例长难句（首次使用即可练习，不涉及真题版权）。"""
    result = sentences_mod.add_sentences(
        [dict(x) for x in sentences_mod.SAMPLE_SENTENCES],
        source="示例句库",
    )
    return {**result, "checked": len(sentences_mod.SAMPLE_SENTENCES)}


@api.get("/sentences")
def get_sentences(
    source: str = "",
    level: str = "",
    state: str = "all",
    order: str = "new",
    limit: int = 50,
    offset: int = 0,
    with_vocab: bool = False,
):
    data = sentences_mod.list_sentences(
        source=source, level=level, state=state,
        limit=limit, offset=offset, order=order,
    )
    if with_vocab:
        data["items"] = sentences_mod.attach_vocab_hits(data["items"])
    return data


@api.get("/sentences/stats")
def sentence_stats():
    return {
        **sentences_mod.stats(),
        "sources": sentences_mod.sources(),
    }


@api.get("/sentences/{sentence_id}")
def get_sentence(sentence_id: int):
    s = sentences_mod.get_sentence(sentence_id)
    if not s:
        raise HTTPException(404, "句子不存在")
    item = sentences_mod.attach_vocab_hits([s])[0]
    return sentences_mod.attach_local_hint(item)


@api.delete("/sentences/{sentence_id}")
def remove_sentence(sentence_id: int):
    n = sentences_mod.delete_sentences([sentence_id])
    if not n:
        raise HTTPException(404, "句子不存在")
    return {"ok": True}


class SentencePatch(BaseModel):
    favorite: bool | None = None
    zh: str | None = Field(default=None, max_length=4000)
    notes: str | None = Field(default=None, max_length=4000)


@api.patch("/sentences/{sentence_id}")
def patch_sentence(sentence_id: int, body: SentencePatch):
    s = sentences_mod.get_sentence(sentence_id)
    if not s:
        raise HTTPException(404, "句子不存在")
    if body.favorite is not None:
        sentences_mod.set_favorite(sentence_id, body.favorite)
    if body.zh is not None:
        with db.get_db() as conn:
            conn.execute(
                "UPDATE sentences SET zh = ?, zh_engine = 'manual' WHERE id = ?",
                (body.zh.strip(), sentence_id),
            )
    if body.notes is not None:
        sentences_mod.save_notes(sentence_id, body.notes)
    s = sentences_mod.get_sentence(sentence_id)
    return sentences_mod.attach_local_hint(sentences_mod.attach_vocab_hits([s])[0])


@api.get("/sentences/practice/pick")
def pick_sentences(n: int = 5, level: str = "", source: str = "", favorite: bool = False):
    items = sentences_mod.pick_for_practice(n=n, level=level, source=source)
    if favorite:
        fav = sentences_mod.list_sentences(state="favorite", limit=max(n, 50))
        items = fav["items"][:n]
    return {"items": [sentences_mod.attach_local_hint(s) for s in sentences_mod.attach_vocab_hits(items)]}


class SentenceAnswerIn(BaseModel):
    sentence_id: int = Field(gt=0)
    direction: str = Field(default="en2zh", max_length=10)
    answer: str = Field(max_length=4000)


@api.post("/sentences/practice/grade")
def grade_sentence(body: SentenceAnswerIn):
    s = sentences_mod.get_sentence(body.sentence_id)
    if not s:
        raise HTTPException(404, "句子不存在")

    source_text = s["en"] if body.direction == "en2zh" else (s["zh"] or "")
    reference = s["zh"] if body.direction == "en2zh" else None
    if body.direction == "zh2en" and not s["zh"]:
        raise HTTPException(400, "这句还没有中文译文，不能做中译英")

    result = prompts.grade_translation_with_fallback(
        source_text, body.answer.strip(), body.direction, reference
    )
    stats = sentences_mod.record_practice(
        body.sentence_id, body.direction, body.answer.strip(),
        float(result.get("score", 0)), result.get("engine", ""), result,
    )
    return {**result, "history": stats["history"],
            "practice_count": stats.get("practice_count", len(stats["history"])),
            "sentence": s}


class TranslateBatchIn(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)
    provider: str | None = Field(default=None, max_length=80)
    overwrite: bool = False


@api.post("/sentences/prefill")
def prefill_translations(body: TranslateBatchIn):
    """批量补译文：总时长上限 120 秒，超时后停止并返回已处理数量。"""
    import time as _time

    deadline = _time.monotonic() + 120.0
    rows = sentences_mod.list_sentences(state="untranslated", limit=max(1, min(body.limit, 100)))
    items = rows["items"]
    if not items and not body.overwrite:
        return {"done": 0, "failed": 0, "message": "没有缺译文的句子"}

    if body.overwrite:
        with db.get_db() as conn:
            items = [
                sentences_mod._row(r) for r in conn.execute(
                    "SELECT * FROM sentences ORDER BY id DESC LIMIT ?",
                    (max(1, min(body.limit, 100)),),
                ).fetchall()
            ]

    done = failed = 0
    errors: list[str] = []
    for s in items:
        if _time.monotonic() >= deadline:
            errors.append("已达到整批 120 秒上限，剩余句子请再次点击补译文")
            break
        try:
            remaining = deadline - _time.monotonic()
            if remaining <= 1:
                errors.append("已达到整批 120 秒上限，剩余句子请再次点击补译文")
                break
            res = ai_router.ask(
                "translate_batch",
                [
                    {"role": "system",
                     "content": "你是英译中翻译器。只输出译文，不要解释、不要引号、不要原文。"},
                    {"role": "user", "content": s["en"]},
                ],
                temperature=0.2,
                max_tokens=800,
                timeout=min(60.0, max(5.0, remaining)),
            )
            if res is None:
                failed += 1
                errors.append(f"#{s['id']}: 端点不可用")
                continue
            zh = res.text.strip().strip('"').strip()
            if not zh:
                failed += 1
                continue
            with db.get_db() as conn:
                conn.execute(
                    "UPDATE sentences SET zh = ?, zh_engine = ? WHERE id = ?",
                    (zh, f"ai:{res.model}"[:80], s["id"]),
                )
            done += 1
        except Exception as exc:
            failed += 1
            errors.append(f"#{s['id']}: {exc}")
    return {
        "done": done,
        "failed": failed,
        "errors": errors[:5],
        "message": f"补了 {done} 句" + (f"，{failed} 句失败" if failed else ""),
    }


# ---------------- Provider 管理 ----------------

def _provider_public_dict(p) -> dict:
    return p.public()


@api.get("/providers")
def get_providers():
    providers = ai_router.list_providers()
    return {
        "items": [_provider_public_dict(p) for p in providers],
        "roles": ai_router.role_map(),
        "role_models": ai_router.role_models(),
        "active": ai_router.active_provider_summary(),
        "today": ai_router.today_stats(),
        "budget": ai_router.budget_state(),
        "templates": config.PROVIDER_TEMPLATES,
        "role_defs": config.ROLES,
    }


class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    label: str = Field(default="", max_length=120)
    kind: str = Field(default="local", max_length=20)
    base_url: str = Field(max_length=500)
    api_key: str | None = Field(default=None, max_length=500)
    model: str = Field(default="", max_length=200)
    timeout: int = Field(default=180, ge=5, le=600)
    enabled: int = Field(default=1, ge=0, le=1)
    max_tokens: int = Field(default=0, ge=0, le=200_000)
    connect_timeout: int = Field(default=10, ge=1, le=120)
    read_timeout: int = Field(default=180, ge=5, le=600)
    price_json: str | dict = "{}"
    consent_at: str | None = None


@api.post("/providers")
def save_provider(body: ProviderIn):
    payload = body.model_dump()
    payload["kind"] = "cloud" if payload.get("kind") == "cloud" else "local"
    if payload.get("api_key") is None:
        payload.pop("api_key", None)
    if body.consent_at is None:
        payload.pop("consent_at", None)
    try:
        result = ai_router.save_provider(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, **result}


@api.delete("/providers/{name}")
def remove_provider(name: str):
    ai_router.delete_provider(name)
    return {"ok": True}


@api.get("/providers/{name}/models")
def provider_models(name: str):
    p = ai_router.get_provider(name)
    if not p:
        raise HTTPException(404, "端点不存在")
    try:
        models = client.list_models(
            p.base_url, p.api_key, timeout=12,
            ca_file=db.get_setting("custom_ca_file", ""),
        )
    except client.AIUnavailable as exc:
        from ..core import security as _security

        raise HTTPException(503, _security.redact(str(exc), 300)) from exc
    return {
        "name": name,
        "base_url": p.base_url,
        "selected": p.model,
        "models": models,
    }


class SwitchModelIn(BaseModel):
    model: str = Field(default="", max_length=200)


@api.post("/providers/{name}/model")
def switch_model(name: str, payload: SwitchModelIn):
    model = payload.model.strip()
    p = ai_router.get_provider(name)
    if not p:
        raise HTTPException(404, "端点不存在")
    ai_router.save_provider({
        "name": p.name,
        "label": p.label,
        "kind": p.kind,
        "base_url": p.base_url,
        "api_key": None,
        "model": model,
        "timeout": p.timeout,
        "enabled": p.enabled,
        "max_tokens": p.max_tokens,
        "connect_timeout": p.connect_timeout,
        "read_timeout": p.read_timeout,
        "price_json": p.price_json,
        "consent_at": p.consent_at,
    })
    return {"ok": True, "name": name, "model": model,
            "max_tokens": p.max_tokens or client.guess_max_tokens(model)}


@api.post("/providers/test")
def test_providers():
    return {"items": ai_router.health()}


class RoleIn(BaseModel):
    role: str = Field(min_length=1, max_length=40)
    provider: str = Field(default="", max_length=80)
    model: str | None = Field(default=None, max_length=200)


@api.post("/providers/role")
def set_role(body: RoleIn):
    try:
        ai_router.set_role(body.role, body.provider, body.model)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


class RoleBatchIn(BaseModel):
    provider: str = Field(min_length=1, max_length=80)
    roles: list[str] = Field(default_factory=list, max_length=20)


@api.post("/providers/roles/batch")
def set_roles_batch(body: RoleBatchIn):
    roles = body.roles or [r["key"] for r in config.ROLES]
    known = {r["key"] for r in config.ROLES}
    # 先整体校验再写入，避免未知角色/端点不存在时前序角色已部分生效
    unknown = [r for r in roles if r not in known]
    if unknown:
        raise HTTPException(400, f"未知角色：{', '.join(unknown)}")
    if ai_router.get_provider(body.provider) is None:
        raise HTTPException(400, "端点不存在")
    try:
        for r in roles:
            # 不传 model：批量分配端点时保留各角色已有的模型覆盖
            ai_router.set_role(r, body.provider)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "roles": roles, "provider": body.provider}


@api.get("/ai/logs")
def ai_logs(limit: int = 40):
    return {"items": ai_router.recent_logs(min(limit, 200))}


@api.delete("/ai/logs")
def clear_ai_logs():
    return {"ok": True, "deleted": ai_router.clear_logs()}


@api.get("/ai/budget")
def ai_budget():
    return ai_router.budget_state()


# ---------------- 学习计划 / 反馈调整 ----------------

@api.get("/plan/today")
def plan_today(save: bool = False, wordbook_id: str | None = None):
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    plan = plan_adjust.build_daily_plan(wb)
    plan_adjust.save_daily_plan(plan, source="rule")
    return {**plan, "mistakes": mistakes.daily_plan_section(wb),
            "adjustments_today": plan_adjust._adjustments_today(),
            "max_adjust_per_day": plan_adjust.MAX_ADJUST_PER_DAY}


class PlanSettingsIn(BaseModel):
    new_per_day: int = Field(ge=0, le=120)
    review_per_day: int = Field(ge=0, le=400)
    daily_minutes: int = Field(ge=5, le=240)
    focus: str = Field(default="mixed", max_length=20)
    pause_new: bool = False


@api.put("/plan/settings")
def save_plan_settings(body: PlanSettingsIn):
    try:
        plan = plan_adjust.update_plan_settings(
            body.new_per_day, body.review_per_day, body.daily_minutes,
            body.focus, body.pause_new,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {**plan, "mistakes": mistakes.daily_plan_section(plan.get("wordbook_id")),
            "adjustments_today": plan_adjust._adjustments_today(),
            "max_adjust_per_day": plan_adjust.MAX_ADJUST_PER_DAY}


class FeedbackIn(BaseModel):
    content: str = Field(default="", max_length=1000)
    mood: int | None = Field(default=None, ge=1, le=5)
    available_minutes: int | None = Field(default=None, ge=5, le=600)
    source: str = Field(default="checkin", max_length=40)
    target_type: str = Field(default="", max_length=40)
    target_id: str = Field(default="", max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=10)
    use_ai: bool = True


@api.post("/plan/feedback")
def submit_plan_feedback(body: FeedbackIn):
    try:
        return plan_adjust.propose_adjustment(
            content=body.content, mood=body.mood,
            available_minutes=body.available_minutes,
            source=body.source, target_type=body.target_type,
            target_id=body.target_id, tags=body.tags,
            use_ai=body.use_ai,
        )
    except ValueError as exc:
        raise HTTPException(429, str(exc)) from exc


@api.get("/plan/adjustments")
def plan_adjustments(limit: int = 20):
    return {"items": plan_adjust.list_adjustments(limit),
            "used_today": plan_adjust._adjustments_today(),
            "max_per_day": plan_adjust.MAX_ADJUST_PER_DAY}


@api.post("/plan/adjustments/{adj_id}/confirm")
def confirm_adjustment(adj_id: int):
    try:
        return plan_adjust.confirm_adjustment(adj_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@api.post("/plan/adjustments/{adj_id}/reject")
def reject_adjustment(adj_id: int):
    try:
        return plan_adjust.reject_adjustment(adj_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@api.post("/plan/adjustments/{adj_id}/rollback")
def rollback_adjustment(adj_id: int):
    try:
        return plan_adjust.rollback_adjustment(adj_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


# ---------------- 错题本 ----------------

@api.get("/mistakes")
def mistakes_summary(wordbook_id: str | None = None):
    return mistakes.summary(wordbook_id)


@api.get("/mistakes/queue")
def mistakes_queue(wordbook_id: str | None = None, limit: int = 0):
    """错题专项队列：默认与 /api/queue?mode=mistakes 同预算（不硬截断 20），limit>0 时才显式截断。"""
    return mistakes.practice_queue(wordbook_id, limit)


# ---------------- 真题记录 ----------------

class ExamIn(BaseModel):
    qtype: str = Field(max_length=30)
    total: int = Field(gt=0, le=500)
    correct: int = Field(ge=0, le=500)
    causes: list[str] = Field(default_factory=list, max_length=10)
    note: str = Field(default="", max_length=500)
    paper: str = Field(default="", max_length=80)
    exam_date: str | None = Field(default=None, max_length=20)


@api.post("/exams")
def add_exam(body: ExamIn):
    if body.correct > body.total:
        raise HTTPException(400, "正确数不能大于总题数")
    raw_day = (body.exam_date or "").strip() or db.local_date()
    try:
        parsed = datetime.strptime(raw_day, "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(400, "记录日期格式应为 YYYY-MM-DD") from exc
    day = parsed.strftime("%Y-%m-%d")
    if day != raw_day:
        raise HTTPException(400, "记录日期格式应为 YYYY-MM-DD（月、日需补零）")
    if day > db.local_date():
        raise HTTPException(400, "记录日期不能晚于今天")
    qtype = body.qtype.strip()
    if not qtype:
        raise HTTPException(400, "请填写题型")
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO exams(exam_date, paper, qtype, total, correct, causes,
                                 note, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (day, body.paper.strip()[:80], qtype[:30], body.total, body.correct,
             ",".join(c.strip()[:20] for c in body.causes if c.strip())[:200],
             body.note.strip()[:500], db.utcnow()),
        )
    return {"ok": True}


@api.get("/exams")
def get_exams():
    return analytics.exam_stats(365)


@api.delete("/exams/{exam_id}")
def remove_exam(exam_id: int):
    with db.get_db() as conn:
        cur = conn.execute("DELETE FROM exams WHERE id = ?", (exam_id,))
    if not cur.rowcount:
        raise HTTPException(404, "记录不存在")
    return {"ok": True}


# ---------------- 统计与复盘 ----------------

@api.get("/stats")
def get_stats(wordbook_id: str | None = None, days: int = 14):
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    return {
        "overview": analytics.overview(wb),
        "daily": analytics.daily_activity(min(max(days, 1), 90), wb),
        "modes": analytics.mode_breakdown(30, wb),
        "hardest": analytics.hardest_words(15, wb),
        "error_tags": analytics.error_tags(30),
        "exams": analytics.exam_stats(90),
        "translation": analytics.translation_stats(30),
        "projection": analytics.projected_finish(wb),
        "diagnosis": diagnosis.rule_diagnosis(wb),
    }


@api.get("/report")
def get_report(wordbook_id: str | None = None, with_ai: bool = False):
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    data = diagnosis.weekly_report_data(wb)
    md = analytics.weekly_report_markdown(wb)
    diag = diagnosis.rule_diagnosis(wb)
    ai_text = None
    if with_ai:
        res = prompts.weekly_report(data)
        if res:
            ai_text = res["text"]
    return {
        "data": data, "markdown": md, "ai": ai_text,
        "diagnosis": diag,
        "diagnosis_markdown": diagnosis.rule_report_markdown(diag),
    }


@api.get("/report/export")
def export_report(wordbook_id: str | None = None):
    wb = wordbook_id or db.get_setting("active_wordbook", "kaoyan-5500")
    md = diagnosis.export_learning_report(wb)
    return {"markdown": md, "filename": f"english-report-{db.local_date()}.md"}


# ---------------- 单词 AI 精讲缓存 ----------------

class WordCardIn(BaseModel):
    word_id: int
    force: bool = False
    wordbook_id: str | None = Field(default=None, max_length=64)


@api.post("/ai/word-card")
def word_ai_card(body: WordCardIn):
    w = vocab.get_word(body.word_id, body.wordbook_id)
    if not w:
        raise HTTPException(404, "词条不存在")
    model_key = _role_model_key("explain")
    pver = prompts.PROMPT_VERSION

    if not body.force:
        with db.get_db() as conn:
            row = conn.execute(
                "SELECT payload_json FROM ai_word_cards "
                "WHERE word_id = ? AND model_key = ? AND prompt_version = ?",
                (body.word_id, model_key, pver),
            ).fetchone()
        if row:
            try:
                cached = json.loads(row["payload_json"])
                cached["cached"] = True
                return cached
            except json.JSONDecodeError:
                pass

    trans = [str(t)[:500] for t in (w.get("trans") or [])][:8]
    pos = [str(p)[:20] for p in (w.get("pos") or [])][:12]
    res = prompts.word_detail(w["headword"], trans, pos)
    if res is None:
        return {
            "engine": "rule",
            "degraded": True,
            "word_id": body.word_id,
            "headword": w["headword"],
            "local": _local_word_card(w),
        }
    res["word_id"] = body.word_id
    res["headword"] = w["headword"]
    res["prompt_version"] = pver
    res["model_key"] = model_key
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO ai_word_cards(word_id, model_key, prompt_version, payload_json, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(word_id, model_key, prompt_version) DO UPDATE SET
                 payload_json = excluded.payload_json, created_at = excluded.created_at""",
            (body.word_id, model_key, pver, json.dumps(res, ensure_ascii=False), db.utcnow()),
        )
    return res


def _role_model_key(role: str) -> str:
    active = ai_router.active_provider_summary().get(role) or {}
    provider = active.get("provider") or "none"
    model = active.get("model") or "none"
    return f"{provider}:{model}"[:120]


def _local_word_card(w: dict) -> dict:
    """无 AI 时的本地词卡：只展示词库已有字段，不伪造内容。"""
    trans = w.get("trans") or []
    exchange = w.get("exchange") or ""
    forms = []
    for part in exchange.split("/"):
        if ":" in part:
            tag, _, form = part.partition(":")
            if form:
                forms.append({"tag": tag, "form": form})
    return {
        "core_sense": trans[0] if trans else "",
        "all_senses": trans,
        "ipa_uk": w.get("ipa_uk"),
        "ipa_us": w.get("ipa_us"),
        "def_en": w.get("def_en") or "",
        "forms": forms,
        "freq_rank": w.get("freq_rank"),
    }


# ---------------- 设置 ----------------

@api.get("/settings")
def get_settings():
    # 语音状态由 /api/tts/status 单独提供；这里不重复触发语音枚举
    return db.all_settings()


class SettingsIn(BaseModel):
    values: dict[str, str]


@api.post("/settings")
def save_settings(body: SettingsIn):
    allowed = config.public_settings()
    updates: dict[str, str] = {}
    try:
        for k, v in body.values.items():
            if k not in allowed:
                continue
            updates[k] = config.normalize_setting_value(k, str(v))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    for k, v in updates.items():
        db.set_setting(k, v)
    if any(k in updates for k in (
        "new_per_day", "review_per_day", "daily_minutes", "plan_focus",
        "plan_pause_new", "active_wordbook", "skip_below_rank",
    )):
        plan_adjust.invalidate_today_plan()
    return db.all_settings()


# ---------------- 备份 ----------------

@api.get("/backup")
def get_backup():
    return backup.backup_payload()


@api.post("/backup/restore")
def restore_backup(payload: dict):
    tables = payload.get("tables") if isinstance(payload, dict) else None
    if isinstance(tables, dict):
        total_rows = sum(len(v) for v in tables.values() if isinstance(v, list))
        if total_rows > 2_000_000:
            raise HTTPException(413, "备份文件行数超过上限，无法恢复")
    try:
        return backup.restore_payload(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ---------------- 系统状态 ----------------

@api.get("/system/status")
def system_status():
    wb = db.get_setting("active_wordbook", "kaoyan-5500")
    from ..core import security as _security

    store = _security.get_key_store()
    return {
        "version": config.APP_VERSION,
        "frozen": config.is_frozen(),
        "data_dir": str(config.ROOT),
        "wordbooks": len(vocab.list_wordbooks()),
        "active_wordbook": wb,
        "active_exists": vocab.get_wordbook(wb) is not None,
        "tts": tts.engine_status(),
        "key_store": getattr(store, "name", "unknown"),
        "key_store_secure": getattr(store, "name", "") == "dpapi",
        "ai": {
            "active": ai_router.active_provider_summary(),
            "budget": ai_router.budget_state(),
            "has_cloud": _has_enabled_cloud(),
            "cloud_share_consent": db.get_setting("cloud_share_consent", "0") == "1",
        },
        "build": wordbook_builder.status(),
    }
