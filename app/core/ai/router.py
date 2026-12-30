"""角色 -> provider 路由，以及分级降级策略。

降级顺序：角色指定的端点 → 其他端点（本地优先）→ 返回 None 由上层规则兜底。
云端端点还受预算约束：超出每日 token / 估算费用上限时跳过并记录 fallback=budget。
每次尝试都写 ai_logs（脱敏，不含 Key）。Provider 的 api_key 只以密文存在库中；
对外返回的字典只带 has_key 与 key_masked，永不下发明文。
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass

from .. import config, db, security
from . import client


@dataclass
class Provider:
    name: str
    label: str
    kind: str
    base_url: str
    api_key: str          # 仅内部使用（已解密）；对外序列化时不输出
    model: str
    timeout: int
    enabled: int = 1
    max_tokens: int = 0
    connect_timeout: int = 10
    read_timeout: int = 180
    price_json: str = "{}"
    consent_at: str = ""
    key_state: str = "empty"

    def public(self) -> dict:
        price = _parse_price(self.price_json)
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind or "local",
            "base_url": self.base_url,
            "model": self.model,
            "timeout": self.timeout,
            "enabled": self.enabled,
            "max_tokens": self.max_tokens,
            "connect_timeout": self.connect_timeout,
            "read_timeout": self.read_timeout,
            "price": price,
            "consent_at": self.consent_at,
            "has_key": bool(self.api_key),
            "key_masked": security.mask_key(self.api_key) if self.api_key else "",
            "key_state": self.key_state,
        }


def _parse_price(raw: str) -> dict:
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _public(rows) -> list[Provider]:
    out = []
    for r in rows:
        d = dict(r)
        enc = d.get("api_key_enc") or ""
        key, key_state = security.stored_key(enc)
        out.append(Provider(
            name=d["name"], label=d.get("label", ""), kind=d.get("kind") or "local",
            base_url=d["base_url"], api_key=key, model=d.get("model", ""),
            timeout=int(d.get("timeout") or 180), enabled=int(d.get("enabled", 1)),
            max_tokens=int(d.get("max_tokens") or 0),
            connect_timeout=int(d.get("connect_timeout") or 10),
            read_timeout=int(d.get("read_timeout") or 180),
            price_json=d.get("price_json") or "{}",
            consent_at=d.get("consent_at") or "",
            key_state=key_state,
        ))
    return out


def list_providers() -> list[Provider]:
    with db.get_db() as conn:
        rows = conn.execute("SELECT * FROM providers ORDER BY kind, name").fetchall()
    return _public(rows)


def get_provider(name: str) -> Provider | None:
    for p in list_providers():
        if p.name == name:
            return p
    return None


def _normalize_base(url: str) -> str:
    return (url or "").strip().rstrip("/")


def save_provider(payload: dict) -> dict:
    """新增或更新端点。

    payload 里没有 api_key 字段（None）表示不改动已存密钥；
    传入空字符串表示清除密钥；传入明文表示加密后覆盖。
    若 base_url 或 kind 发生变化且本次未显式提交新密钥，则清空旧 Key，
    防止已存密钥被引向新主机外泄（与备份恢复逻辑一致）。
    返回 {"key_cleared": bool}。
    """
    name = payload["name"]
    existing = None
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM providers WHERE name = ?", (name,)).fetchone()
        if row:
            existing = dict(row)

    new_base = payload.get("base_url", existing.get("base_url", "") if existing else "")
    new_base = _normalize_base(str(new_base))
    new_kind = payload.get("kind", existing.get("kind", "local") if existing else "local")
    new_kind = "cloud" if new_kind == "cloud" else "local"
    if new_base:
        try:
            client.validate_base_url(new_base, resolve_dns=False)
        except client.AIUnavailable as exc:
            raise ValueError(str(exc)) from exc

    base_changed = bool(existing) and _normalize_base(existing.get("base_url") or "") != new_base
    kind_changed = bool(existing) and (existing.get("kind") or "local") != new_kind
    explicit_key = "api_key" in payload and payload.get("api_key") is not None
    key_cleared = False

    # 未传 api_key 字段：原有密文保持不变（编辑其他字段时不会清掉 Key）
    if explicit_key:
        plain = str(payload.get("api_key") or "").strip()
        if plain:
            key_enc = security.encrypt_key(plain)
        else:
            key_enc = ""
            if existing and existing.get("api_key_enc"):
                key_cleared = True
    elif existing:
        if base_changed or kind_changed:
            key_enc = ""
            key_cleared = bool(existing.get("api_key_enc"))
        else:
            key_enc = existing.get("api_key_enc") or ""
    else:
        key_enc = ""

    price_json = payload.get("price_json")
    if price_json is None:
        price_json = existing.get("price_json") if existing else "{}"
    if isinstance(price_json, (dict, list)):
        price_json = json.dumps(price_json, ensure_ascii=False)

    fields = {
        "name": name,
        "label": payload.get("label", existing.get("label", "") if existing else ""),
        "kind": new_kind,
        "base_url": new_base,
        "api_key": "",
        "api_key_enc": key_enc,
        "model": payload.get("model", existing.get("model", "") if existing else ""),
        "timeout": int(payload.get("timeout", existing.get("timeout", 180) if existing else 180)),
        "enabled": int(payload.get("enabled", existing.get("enabled", 1) if existing else 1)),
        "max_tokens": int(payload.get("max_tokens", existing.get("max_tokens", 0) if existing else 0)),
        "connect_timeout": int(payload.get("connect_timeout", existing.get("connect_timeout", 10) if existing else 10)),
        "read_timeout": int(payload.get("read_timeout", existing.get("read_timeout", 180) if existing else 180)),
        "price_json": price_json or "{}",
        "consent_at": payload.get("consent_at", existing.get("consent_at", "") if existing else ""),
    }
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO providers(name, label, kind, base_url, api_key, api_key_enc, model,
                                     timeout, enabled, max_tokens, connect_timeout, read_timeout,
                                     price_json, consent_at)
               VALUES (:name, :label, :kind, :base_url, :api_key, :api_key_enc, :model,
                       :timeout, :enabled, :max_tokens, :connect_timeout, :read_timeout,
                       :price_json, :consent_at)
               ON CONFLICT(name) DO UPDATE SET
                 label=excluded.label, kind=excluded.kind, base_url=excluded.base_url,
                 api_key='', api_key_enc=excluded.api_key_enc, model=excluded.model,
                 timeout=excluded.timeout, enabled=excluded.enabled,
                 max_tokens=excluded.max_tokens, connect_timeout=excluded.connect_timeout,
                 read_timeout=excluded.read_timeout, price_json=excluded.price_json,
                 consent_at=excluded.consent_at""",
            fields,
        )
    return {"key_cleared": key_cleared}


def delete_provider(name: str) -> None:
    with db.get_db() as conn:
        conn.execute("DELETE FROM providers WHERE name = ?", (name,))
        conn.execute("DELETE FROM role_map WHERE provider = ?", (name,))


def role_map() -> dict[str, str]:
    with db.get_db() as conn:
        rows = conn.execute("SELECT role, provider FROM role_map").fetchall()
    return {r["role"]: r["provider"] for r in rows}


def role_models() -> dict[str, str]:
    with db.get_db() as conn:
        rows = conn.execute("SELECT role, model FROM role_map").fetchall()
    return {r["role"]: (r["model"] or "") for r in rows}


def set_role(role: str, provider: str, model: str | None = None) -> None:
    known_roles = {r["key"] for r in config.ROLES}
    if role not in known_roles:
        raise ValueError("未知角色")
    with db.get_db() as conn:
        if provider:
            exists = conn.execute(
                "SELECT 1 FROM providers WHERE name = ?", (provider,)
            ).fetchone()
            if not exists:
                raise ValueError("端点不存在")
        if model is None:
            row = conn.execute(
                "SELECT model FROM role_map WHERE role = ?", (role,)
            ).fetchone()
            keep_model = row["model"] if row else ""
        else:
            keep_model = model.strip()[:200]
        conn.execute(
            "INSERT INTO role_map(role, provider, model) VALUES (?, ?, ?) "
            "ON CONFLICT(role) DO UPDATE SET provider = excluded.provider, "
            "model = excluded.model",
            (role, provider, keep_model),
        )


def _candidates(role: str) -> list[Provider]:
    """候选顺序：角色指定端点 → 本地 → 云端；保持表内顺序。

    云端端点优先于没选模型的端点吗？不：没选模型的端点会在下面被跳过，
    这里只是给出顺序，真正的不可用判断在 ask/health 里做。
    """
    all_p = [p for p in list_providers() if p.enabled]
    preferred = role_map().get(role, "")
    head = [p for p in all_p if p.name == preferred]
    local = [p for p in all_p if p.name != preferred and (p.kind or "local") == "local"]
    cloud = [p for p in all_p if p.name != preferred and (p.kind or "local") != "local"]
    return head + local + cloud


# ---- 预算与并发预留 ----

_budget_lock = threading.Lock()
_reserved_tokens = 0
_reserved_cost = 0.0


def _price_for_model(p: Provider, model: str) -> tuple[float, float]:
    """返回 (输入价, 输出价)，单位：每百万 token。允许按模型覆盖。"""
    price = _parse_price(p.price_json)
    if not price:
        return 0.0, 0.0
    entry = price.get(model) if isinstance(price.get(model), dict) else None
    if entry is None:
        entry = price if ("input" in price or "output" in price) else {}
    try:
        return float(entry.get("input", 0) or 0), float(entry.get("output", 0) or 0)
    except (TypeError, ValueError):
        return 0.0, 0.0


def _estimate_cost(p: Provider, model: str, pt: int, ot: int) -> float:
    if (p.kind or "local") == "local":
        return 0.0
    pin, pout = _price_for_model(p, model)
    return round((pt * pin + ot * pout) / 1_000_000, 6)


def usage_today() -> dict:
    day = db.local_date()
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT COALESCE(SUM(prompt_tokens + out_tokens), 0) AS tokens,
                      COALESCE(SUM(est_cost), 0) AS cost,
                      COUNT(*) AS calls,
                      SUM(CASE WHEN ok = 1 THEN 1 ELSE 0 END) AS ok_calls,
                      SUM(elapsed_ms) AS total_ms
               FROM ai_logs WHERE date(created_at, 'localtime') = ?""",
            (day,),
        ).fetchone()
    return {
        "date": day,
        "tokens": int(row["tokens"] or 0),
        "cost": round(float(row["cost"] or 0), 6),
        "calls": int(row["calls"] or 0),
        "ok": int(row["ok_calls"] or 0),
        "failed": int(row["calls"] or 0) - int(row["ok_calls"] or 0),
        "total_seconds": round((row["total_ms"] or 0) / 1000, 1),
    }


def budget_state() -> dict:
    """今日用量 + 限额 + 是否超限。预算设置存 settings 表。"""
    usage = usage_today()
    token_limit = db.get_int_setting("budget_daily_tokens", 0)
    cost_limit = db.get_float_setting("budget_daily_cost", 0.0)
    currency = db.get_setting("price_currency", "CNY")
    over_tokens = token_limit > 0 and (usage["tokens"] + _reserved_tokens) >= token_limit
    over_cost = cost_limit > 0 and (usage["cost"] + _reserved_cost) >= cost_limit
    return {
        **usage,
        "token_limit": token_limit,
        "cost_limit": cost_limit,
        "currency": currency,
        "reserved_tokens": _reserved_tokens,
        "reserved_cost": round(_reserved_cost, 6),
        "exceeded": bool(over_tokens or over_cost),
        "reason": "tokens" if over_tokens else ("cost" if over_cost else ""),
    }


def _would_exceed_cost(budget: dict, extra: float) -> bool:
    limit = float(budget.get("cost_limit") or 0)
    if limit <= 0:
        return False
    return (float(budget.get("cost") or 0) + float(budget.get("reserved_cost") or 0) + extra) >= limit


def _reserve(tokens: int, cost: float = 0.0) -> None:
    global _reserved_tokens, _reserved_cost
    with _budget_lock:
        _reserved_tokens += max(0, tokens)
        _reserved_cost += max(0.0, cost)


def _release(tokens: int, cost: float = 0.0) -> None:
    global _reserved_tokens, _reserved_cost
    with _budget_lock:
        _reserved_tokens = max(0, _reserved_tokens - max(0, tokens))
        _reserved_cost = max(0.0, round(_reserved_cost - max(0.0, cost), 6))


def _log(
    role: str, p: Provider | None, ok: bool, elapsed: int, fallback: str,
    error: str = "", pt: int = 0, ot: int = 0,
    estimated: bool = False, est_cost: float = 0.0,
) -> None:
    with db.get_db() as conn:
        conn.execute(
            """INSERT INTO ai_logs(role, provider, model, ok, elapsed_ms,
                                   prompt_tokens, out_tokens, fallback, error, created_at,
                                   estimated, est_cost)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                role, p.name if p else "", p.model if p else "",
                1 if ok else 0, elapsed, pt, ot, fallback,
                security.redact(error, 400), db.utcnow(),
                1 if estimated else 0, est_cost,
            ),
        )


def ask(
    role: str,
    messages: list[dict],
    json_mode: bool = False,
    temperature: float = 0.3,
    max_tokens: int = 0,
    json_schema: dict | None = None,
    stream: bool = False,
    allow_cloud: bool = False,
    timeout: float | None = None,
) -> client.ChatResult | None:
    """按角色调用 AI。全部端点失败返回 None，由调用方走规则兜底。

    隐私边界：云端端点仅在「已记录用户同意（cloud_share_consent=1）或调用方
    显式传入 allow_cloud=True」时才会被调用。本地端点失败不会自动把数据
    发往未授权的云端端点——一律跳过并记录 fallback=consent。
    """
    errors: list[str] = []
    budget = budget_state()
    candidates = _candidates(role)
    preferred = role_map().get(role, "")
    fallback_chain: list[str] = []
    cloud_allowed = allow_cloud or db.get_setting("cloud_share_consent", "0") == "1"

    rmodels = role_models()
    for p in candidates:
        model = rmodels.get(role, "") if p.name == preferred else ""
        if not model:
            model = p.model
        if not model:
            errors.append(f"{p.name}: 未选择模型")
            _log(role, p, False, 0, "no_model", "provider.model 为空")
            continue
        is_cloud = (p.kind or "local") != "local"
        if is_cloud and not cloud_allowed:
            errors.append(f"{p.name}: 尚未允许云端外发")
            _log(role, p, False, 0, "consent", "云端未授权：未同意外发学习数据")
            continue

        out_budget = max_tokens or p.max_tokens or client.guess_max_tokens(model)
        reservation = 0
        reservation_cost = 0.0
        if is_cloud:
            reservation = client.estimate_messages_tokens(messages) + out_budget
            reservation_cost = _estimate_cost(p, model, reservation, 0)
            if budget["exceeded"] or _would_exceed_cost(budget, reservation_cost):
                fallback_chain.append("budget")
                _log(role, p, False, 0, "budget", f"每日预算已用完（{budget['reason'] or 'cost'}）")
                continue
            _reserve(reservation, reservation_cost)
        try:
            effective_timeout = float(timeout) if timeout else float(p.read_timeout or p.timeout)
            res = client.chat(
                p.base_url, model, messages,
                api_key=p.api_key, timeout=effective_timeout,
                json_mode=json_mode, temperature=temperature,
                max_tokens=out_budget, json_schema=json_schema,
                connect_timeout=p.connect_timeout, read_timeout=effective_timeout,
                stream=stream, ca_file=db.get_setting("custom_ca_file", ""),
            )
            pt = res.prompt_tokens
            ot = res.out_tokens
            estimated = res.estimated
            if estimated:
                pt = client.estimate_messages_tokens(messages)
                ot = client.estimate_tokens(res.text)
            cost = _estimate_cost(p, res.model or model, pt, ot)
            fallback = ""
            if preferred and p.name != preferred and fallback_chain:
                fallback = "cloud->local" if is_cloud is False else "fallback"
            elif preferred and p.name != preferred:
                fallback = "fallback"
            _log(role, p, True, res.elapsed_ms, fallback, "", pt, ot, estimated, cost)
            return res
        except client.AIUnavailable as exc:
            msg = security.redact(str(exc), 400)
            errors.append(f"{p.name}: {msg}")
            _log(role, p, False, 0, "degraded", msg)
            fallback_chain.append(p.kind or "local")
        finally:
            if reservation or reservation_cost:
                _release(reservation, reservation_cost)

    _log(role, None, False, 0, "none", "；".join(errors)[:400])
    return None


def health() -> list[dict]:
    """设置页指示灯：对每个端点做一次短测，返回可操作的错误分类。"""
    out = []
    ca_file = db.get_setting("custom_ca_file", "")
    for p in list_providers():
        base = {
            "name": p.name, "label": p.label, "base_url": p.base_url,
            "kind": p.kind or "local", "model": p.model,
            "enabled": p.enabled, "has_key": bool(p.api_key),
        }
        if not p.model:
            out.append({
                **base, "ok": False, "elapsed_ms": 0, "error_kind": "no_model",
                "detail": "未选择模型：读取模型后从列表中选择",
            })
            continue
        r = client.test_connection(
            p.base_url, p.model, p.api_key,
            timeout=min(p.connect_timeout + 5, 15), ca_file=ca_file,
        )
        # 失败详情可能回显远端响应体/请求头，返回前统一脱敏
        r["detail"] = security.redact(str(r.get("detail") or ""), 300)
        r.update(base)
        out.append(r)
    return out


def recent_logs(limit: int = 40) -> list[dict]:
    limit = max(1, min(int(limit), 200))
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM ai_logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def clear_logs() -> int:
    with db.get_db() as conn:
        cur = conn.execute("DELETE FROM ai_logs")
        return cur.rowcount


def today_stats() -> dict:
    usage = usage_today()
    return {
        "date": usage["date"],
        "calls": usage["calls"],
        "ok": usage["ok"],
        "failed": usage["failed"],
        "total_seconds": usage["total_seconds"],
        "tokens": usage["tokens"],
        "cost": usage["cost"],
    }


def active_provider_summary() -> dict:
    """当前每个角色实际命中的第一个可用端点（不做网络请求）。"""
    out: dict[str, dict] = {}
    for role in config.ROLES:
        key = role["key"]
        chosen = None
        for p in _candidates(key):
            if p.enabled and p.model:
                chosen = p
                break
        rmodel = role_models().get(key, "")
        out[key] = {
            "provider": chosen.name if chosen else "",
            "label": chosen.label if chosen else "",
            "kind": (chosen.kind or "local") if chosen else "",
            "model": (rmodel or chosen.model) if chosen else "",
        }
    return out
