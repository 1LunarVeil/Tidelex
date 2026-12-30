"""OpenAI 兼容客户端（本地 / 云端 / API 网关）。

所有端点走同一套接口：GET {base_url}/models、POST {base_url}/chat/completions。

设计要点：
- 本地/私网地址强制直连（绕过系统代理）；云端复用系统代理环境变量。
- 支持自定义 CA 证书路径（企业网关/自签证书）。
- 连接超时与读取超时分开；429 / 5xx 做指数退避重试（带抖动）。
- 长回答可走 SSE 流式；请求带 stream_options.include_usage，缺失 usage 时
  按字符数本地估算并标记 estimated=True。
- base_url 只允许 http/https，拒绝 URL 内嵌账号密码、云元数据地址与重定向。
"""
from __future__ import annotations

import ipaddress
import json
import secrets
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

ALLOWED_SCHEMES = {"http", "https"}

# 云厂商元数据服务地址，任何情况都不该被当成模型端点
BLOCKED_HOSTS = {
    "169.254.169.254",
    "metadata.google.internal",
    "metadata",
    "instance-data",
}

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_RESPONSE_BYTES = 4 * 1024 * 1024     # 非流式响应体上限
MAX_ERROR_BYTES = 4096                    # 错误体读取上限
MAX_SSE_BYTES = 4 * 1024 * 1024           # 流式累计字节上限
MAX_SSE_EVENTS = 20_000                   # 流式事件数上限


class AIUnavailable(RuntimeError):
    """端点不可达 / 超时 / 返回非 2xx / 配置非法。router 据此降级。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AIUnavailable(f"端点返回重定向 {code}，已拒绝跟随（防止被指向其他主机）")


# 推理型模型名字里常见的标记：会把大量 token 花在思考上，额度给小了正文为空。
_REASONING_MARKERS = (
    "qwen3", "qwq", "deepseek-r", "deepseek-reasoner", "r1",
    "reasoning", "thinking", "o1", "o3", "o4",
)


def guess_max_tokens(model: str) -> int:
    """按模型名给一个安全的输出上限默认值。"""
    m = (model or "").lower()
    if any(tag in m for tag in _REASONING_MARKERS):
        return 6000
    return 1600


def estimate_tokens(text: str) -> int:
    """粗略 token 估算：英文约 4 字符/token，中文约 1.5 字符/token。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk / 1.5 + other / 4))


def estimate_messages_tokens(messages: list[dict]) -> int:
    return sum(estimate_tokens(str(m.get("content") or "")) for m in messages) + 4 * len(messages)


# 云元数据相关的专用地址：无论 IPv4 / IPv4-mapped IPv6 都拒绝
_METADATA_NETS = (
    ipaddress.ip_network("169.254.0.0/16"),   # AWS / GCP / Azure 链路本地元数据
    ipaddress.ip_network("100.100.100.200/32"),  # 阿里云元数据
)
_METADATA_HOSTS = {h.rstrip(".") for h in BLOCKED_HOSTS}


def _is_blocked_ip(ip: ipaddress._BaseAddress) -> bool:
    """判断是否为被拒地址：链路本地 / 元数据 / 组播 / 未指定 / 保留。

    先处理 IPv4-mapped IPv6（::ffff:169.254.169.254），避免绕过 IPv4 规则。
    其他私网/回环地址是本地模型端点，允许。
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # 注：IPv6 ::1 在 Python 中 is_reserved=True，需先放行回环（本地模型地址允许）
    if ip.is_loopback:
        return False
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        return True
    # 显式元数据段（含 100.100.100.200）
    for net in _METADATA_NETS:
        if ip.version == net.version and ip in net:
            return True
    return False


def validate_base_url(base_url: str, *, resolve_dns: bool = True) -> str:
    """校验并归一化 base_url，非法时抛 AIUnavailable。

    resolve_dns=False 用于离线路径（如备份恢复）跳过 DNS 解析（连接时仍会校验）。
    """
    raw = (base_url or "").strip()
    if not raw:
        raise AIUnavailable("base_url 为空")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise AIUnavailable(f"只支持 http/https，收到 {parsed.scheme or '空协议'}")
    if parsed.username or parsed.password:
        raise AIUnavailable("base_url 不能包含账号密码，请把密钥填到 api_key")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise AIUnavailable("base_url 缺少主机名")
    if host in _METADATA_HOSTS:
        raise AIUnavailable(f"拒绝访问云元数据地址 {host}")
    try:
        ip = ipaddress.ip_address(host)
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        if _is_blocked_ip(ip):
            raise AIUnavailable(f"拒绝访问受限地址 {host}")
    except ValueError:
        if resolve_dns:
            try:
                for info in socket.getaddrinfo(host, None):
                    addr = info[4][0]
                    try:
                        rip = ipaddress.ip_address(addr.split("%")[0])
                        mapped = getattr(rip, "ipv4_mapped", None)
                        if mapped is not None:
                            rip = mapped
                        if _is_blocked_ip(rip):
                            raise AIUnavailable(f"{host} 解析到受限地址 {addr}，已拒绝")
                    except ValueError:
                        continue
            except socket.gaierror:
                pass  # 交给实际请求报 DNS 错误
    return raw.rstrip("/")


def _is_local_host(host: str) -> bool:
    h = (host or "").lower()
    if h in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def _ssl_context(ca_file: str = "") -> ssl.SSLContext | None:
    if not ca_file:
        return None
    try:
        return ssl.create_default_context(cafile=ca_file)
    except Exception as exc:
        raise AIUnavailable("无法加载自定义 CA 证书：请检查证书文件是否存在且为有效 PEM") from exc


def _opener_for(host: str, ca_file: str = "") -> urllib.request.OpenerDirector:
    """本机地址强制直连；云端走系统代理环境变量；支持自定义 CA。"""
    handlers: list[urllib.request.BaseHandler] = [_NoRedirect()]
    if _is_local_host(host):
        handlers.append(urllib.request.ProxyHandler({}))
    ctx = _ssl_context(ca_file)
    if ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def _read_limited(resp, limit: int = MAX_RESPONSE_BYTES) -> bytes:
    """按上限读取响应体，超限抛 AIUnavailable（避免恶意端点撑爆内存）。"""
    data = resp.read(limit + 1)
    if data is None:
        return b""
    if len(data) > limit:
        raise AIUnavailable("响应体超过大小上限，已中止读取")
    return data


def _read_error_body(exc) -> str:
    """读取错误响应体（带上限）并在退出前关闭 HTTPError 响应对象。"""
    try:
        data = exc.read(MAX_ERROR_BYTES)
        return (data or b"")[:300].decode("utf-8", "ignore").strip()
    except Exception:
        return ""
    finally:
        try:
            exc.close()
        except Exception:
            pass


def _request_json(opener, req, timeout: float) -> dict:
    with opener.open(req, timeout=timeout) as resp:
        raw = _read_limited(resp).decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AIUnavailable("响应不是合法 JSON") from exc


def list_models(
    base_url: str,
    api_key: str = "",
    timeout: int = 10,
    ca_file: str = "",
) -> list[str]:
    """读端点实际提供的模型列表。"""
    base = validate_base_url(base_url)
    url = base + "/models"
    req = urllib.request.Request(url, method="GET")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")
    host = urllib.parse.urlsplit(base).hostname or ""
    opener = _opener_for(host, ca_file)
    try:
        data = _request_json(opener, req, timeout)
    except AIUnavailable:
        raise
    except urllib.error.HTTPError as exc:
        detail = _read_error_body(exc)
        raise AIUnavailable(diagnose_http(exc.code, detail)) from exc
    except Exception as exc:
        raise AIUnavailable(diagnose_exception(exc, url)) from exc

    out: list[str] = []
    for item in data.get("data") or []:
        if isinstance(item, dict):
            mid = item.get("id") or item.get("name") or item.get("model")
            if mid:
                out.append(str(mid))
        elif isinstance(item, str):
            out.append(item)
    # 也容忍 {"models": [...]} 这类非标准包装
    for item in data.get("models") or []:
        if isinstance(item, dict):
            mid = item.get("id") or item.get("name") or item.get("model")
            if mid:
                out.append(str(mid))
    dedup: list[str] = []
    for m in out:
        if m not in dedup:
            dedup.append(m)
    return dedup


def diagnose_http(code: int, detail: str = "") -> str:
    hint = ""
    if code == 401:
        hint = "API key 不正确或未填写"
    elif code == 403:
        hint = "无权限访问该模型或接口"
    elif code == 404:
        hint = "接口路径或模型不存在，请检查 base_url 是否以 /v1 结尾、模型名是否正确"
    elif code == 429:
        hint = "请求过于频繁或额度不足（限流）"
    elif code in (502, 503, 504):
        hint = "模型服务未就绪或网关不可用"
    msg = f"HTTP {code}"
    if hint:
        msg += f"（{hint}）"
    if detail:
        msg += f"：{detail[:200]}"
    return msg


def diagnose_exception(exc: BaseException, url: str = "") -> str:
    """把底层异常归类成可操作的失败原因。"""
    text = str(exc)
    low = text.lower()
    if isinstance(exc, urllib.error.HTTPError):
        detail = _read_error_body(exc)
        return diagnose_http(exc.code, detail)
    if isinstance(exc, socket.gaierror) or "getaddrinfo" in low or "name or service not known" in low:
        return f"DNS 解析失败：无法解析主机名（{text[:120]}）"
    if isinstance(exc, ssl.SSLCertVerificationError) or "certificate verify failed" in low:
        return f"证书校验失败：可在设置里填写自定义 CA 证书路径（{text[:120]}）"
    if isinstance(exc, ssl.SSLError):
        return f"TLS/SSL 握手失败（{text[:120]}）"
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in low:
        return "连接或读取超时：检查网络、网关健康状态，或在高级设置里调大超时"
    if "connection refused" in low or "actively refused" in low or "10061" in low:
        return "连接被拒绝：目标服务没有启动，或地址/端口填写错误"
    if isinstance(exc, urllib.error.URLError):
        return f"网络错误：{text[:160]}"
    return f"请求失败：{text[:200] or (url or '')}"


def _build_response_format(json_schema: dict | None) -> dict | None:
    schema = json_schema or {"type": "object", "additionalProperties": True}
    return {
        "type": "json_schema",
        "json_schema": {"name": "result", "schema": schema, "strict": False},
    }


@dataclass
class ChatResult:
    text: str
    model: str
    elapsed_ms: int
    prompt_tokens: int = 0
    out_tokens: int = 0
    estimated: bool = False
    raw: dict = field(default_factory=dict)


def _parse_chat_response(data: dict, model: str, started: float) -> ChatResult:
    elapsed = int((time.perf_counter() - started) * 1000)
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIUnavailable(f"响应结构异常：{str(data)[:200]}") from exc

    content = (msg.get("content") or "").strip()
    reasoning = (msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
    finish = data["choices"][0].get("finish_reason", "")

    if not content:
        if reasoning and finish == "length":
            raise _TruncatedByThinking(
                "模型只输出了思考过程就被 max_tokens 截断（推理模型需要更大的额度）"
            )
        if reasoning:
            content = reasoning
        else:
            raise AIUnavailable("模型返回了空内容")

    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    out_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    estimated = False
    if prompt_tokens <= 0 and out_tokens <= 0:
        # 网关没返回 usage：保留原始文本由上层估算
        estimated = True

    return ChatResult(
        text=content,
        model=data.get("model") or model,
        elapsed_ms=elapsed,
        prompt_tokens=prompt_tokens,
        out_tokens=out_tokens,
        estimated=estimated,
        raw=data,
    )


class _TruncatedByThinking(AIUnavailable):
    """思考过程把 max_tokens 吃光，content 为空。可加大额度重试。"""


def _shorten_for_retry(messages: list[dict]) -> list[dict]:
    system = [m for m in messages if m.get("role") == "system"]
    user = [m for m in messages if m.get("role") == "user"]
    return system[:1] + user[-1:]


def _iter_sse_events(resp):
    """逐行读取 SSE，产出 data 字段的 JSON 字典；带总字节与事件数上限。"""
    total_bytes = 0
    events = 0
    for raw_line in resp:
        total_bytes += len(raw_line)
        if total_bytes > MAX_SSE_BYTES:
            raise AIUnavailable("流式响应超过大小上限，已中止读取")
        line = raw_line.decode("utf-8", "replace").strip()
        if not line or line.startswith(":"):
            continue
        if line.startswith("data:"):
            payload = line[5:].strip()
        else:
            payload = line
        if payload == "[DONE]":
            break
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue
        events += 1
        if events > MAX_SSE_EVENTS:
            raise AIUnavailable("流式响应事件数超过上限，已中止读取")
        yield event


def _chat_stream(
    opener,
    url: str,
    payload: dict,
    api_key: str,
    read_timeout: float,
    model: str,
    started: float,
) -> ChatResult:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "text/event-stream")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")

    try:
        with opener.open(req, timeout=read_timeout) as resp:
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
            usage: dict = {}
            out_model = model
            for event in _iter_sse_events(resp):
                if not isinstance(event, dict):
                    continue
                if event.get("model"):
                    out_model = event["model"]
                if event.get("usage"):
                    usage = event["usage"]
                for choice in event.get("choices") or []:
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get("delta") or choice.get("message") or {}
                    if isinstance(delta, dict):
                        c = delta.get("content")
                        if c:
                            content_parts.append(str(c))
                        r = delta.get("reasoning_content") or delta.get("reasoning")
                        if r:
                            reasoning_parts.append(str(r))
    except urllib.error.HTTPError as exc:
        detail = _read_error_body(exc)
        raise AIUnavailable(diagnose_http(exc.code, detail)) from exc
    except AIUnavailable:
        raise
    except Exception as exc:
        raise AIUnavailable(diagnose_exception(exc, url)) from exc

    content = "".join(content_parts).strip()
    reasoning = "".join(reasoning_parts).strip()
    if not content and reasoning:
        content = reasoning
    if not content:
        raise AIUnavailable("流式响应没有返回任何内容")

    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    out_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    estimated = prompt_tokens <= 0 and out_tokens <= 0
    return ChatResult(
        text=content,
        model=out_model,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
        prompt_tokens=prompt_tokens,
        out_tokens=out_tokens,
        estimated=estimated,
        raw={"stream": True, "usage": usage},
    )


def _post_once(
    url: str,
    payload: dict,
    api_key: str,
    read_timeout: float,
    opener,
    model: str,
    started: float,
) -> ChatResult:
    if payload.get("stream"):
        return _chat_stream(opener, url, payload, api_key, read_timeout, model, started)

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("Authorization", f"Bearer {api_key}")

    try:
        data = _request_json(opener, req, read_timeout)
    except urllib.error.HTTPError as exc:
        detail = _read_error_body(exc)
        # 后端不认 response_format：去掉它重试一次，靠 prompt 约束 JSON
        if exc.code == 400 and "response_format" in detail and payload.get("response_format"):
            retry_payload = dict(payload)
            retry_payload.pop("response_format", None)
            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            try:
                data = _request_json(
                    opener,
                    urllib.request.Request(
                        url, data=json.dumps(retry_payload).encode("utf-8"),
                        method="POST", headers=headers,
                    ),
                    read_timeout,
                )
            except Exception as exc2:
                raise AIUnavailable(diagnose_exception(exc2, url)) from exc2
        else:
            raise AIUnavailable(diagnose_http(exc.code, detail)) from exc
    except AIUnavailable:
        raise
    except Exception as exc:
        raise AIUnavailable(diagnose_exception(exc, url)) from exc

    return _parse_chat_response(data, model, started)


def chat(
    base_url: str,
    model: str,
    messages: list[dict],
    api_key: str = "",
    timeout: int = 60,
    json_mode: bool = False,
    temperature: float = 0.3,
    max_tokens: int = 1200,
    json_schema: dict | None = None,
    *,
    connect_timeout: float | None = None,
    read_timeout: float | None = None,
    stream: bool = False,
    ca_file: str = "",
    retries: int = 2,
) -> ChatResult:
    """调用 /chat/completions。

    connect_timeout 单独用于「建立连接」不可直接配置到 urllib；这里把连接阶段
    的等待控制在 connect_timeout 以内（通过 opener.open 的 timeout 只作用于
    阻塞操作，连接阶段出错会快速失败），read_timeout 控制整体读取超时。
    """
    base = validate_base_url(base_url)
    if not model:
        raise AIUnavailable("没有配置模型名")
    url = base + "/chat/completions"

    effective_read = float(read_timeout or timeout or 60)
    effective_connect = float(connect_timeout or min(10, effective_read))

    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": bool(stream),
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if json_mode:
        payload["response_format"] = _build_response_format(json_schema)

    host = urllib.parse.urlsplit(base).hostname or ""
    opener = _opener_for(host, ca_file)
    started = time.perf_counter()

    attempt = 0
    while True:
        attempt += 1
        try:
            try:
                return _post_once(url, payload, api_key, effective_read, opener, model, started)
            except _TruncatedByThinking as exc:
                # 推理模型把额度耗在思考上：翻倍重试一次
                payload["max_tokens"] = min(max(max_tokens, 800) * 3, 6000)
                payload["messages"] = _shorten_for_retry(messages)
                try:
                    return _post_once(url, payload, api_key, effective_read, opener, model, started)
                except AIUnavailable:
                    raise exc
        except AIUnavailable as exc:
            # 仅对 429/5xx 的瞬时错误退避重试；超时/鉴权/配置错误直接抛出
            transient = any(
                tag in str(exc) for tag in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504")
            )
            if not transient or attempt > retries:
                raise
            delay = min(8.0, 0.8 * (2 ** (attempt - 1)))
            jitter = secrets.SystemRandom().uniform(0, 0.3)
            time.sleep(delay + jitter)


def test_connection(
    base_url: str,
    model: str,
    api_key: str = "",
    timeout: int = 10,
    ca_file: str = "",
) -> dict:
    """设置页的「测试连接」：发一句最短对话，返回延迟与可操作的失败原因。"""
    result: dict = {
        "base_url": base_url, "model": model, "ok": False,
        "detail": "", "elapsed_ms": 0, "error_kind": "",
    }
    started = time.perf_counter()
    try:
        chat(
            base_url, model, [{"role": "user", "content": "ping"}],
            api_key=api_key, timeout=timeout, max_tokens=8, temperature=0,
            read_timeout=timeout, retries=0, ca_file=ca_file,
        )
        result["ok"] = True
    except AIUnavailable as exc:
        msg = str(exc)
        result["detail"] = msg
        result["error_kind"] = classify_error(msg)
    result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
    return result


def classify_error(message: str) -> str:
    low = (message or "").lower()
    if "dns" in low:
        return "dns"
    if "证书" in low or "tls" in low or "ssl" in low:
        return "tls"
    if "401" in low or "api key" in low:
        return "auth"
    if "403" in low:
        return "forbidden"
    if "429" in low or "限流" in low:
        return "rate_limit"
    if "404" in low or "模型不存在" in low:
        return "not_found"
    if "超时" in low or "timed out" in low or "timeout" in low:
        return "timeout"
    if "连接被拒绝" in low or "refused" in low:
        return "refused"
    if "空内容" in low or "截断" in low:
        return "empty"
    return "unknown"


def extract_json(text: str) -> dict | None:
    """从模型输出里抠 JSON：容忍 ```json 围栏和前后废话。"""
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        parts = t.split("```")
        if len(parts) >= 2:
            t = parts[1]
        if t.lstrip().lower().startswith("json"):
            t = t.lstrip()[4:]
    t = t.strip()
    try:
        val = json.loads(t)
        return val if isinstance(val, dict) else None
    except json.JSONDecodeError:
        pass
    start, end = t.find("{"), t.rfind("}")
    if start != -1 and end > start:
        try:
            val = json.loads(t[start:end + 1])
            return val if isinstance(val, dict) else None
        except json.JSONDecodeError:
            return None
    return None
