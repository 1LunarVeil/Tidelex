"""FastAPI 应用入口。

- 生产/桌面模式：uvicorn 绑定 127.0.0.1 随机端口；每次启动生成会话令牌。
  窗口首次访问 `/?code=<一次性登录码>` -> 服务端设置 HttpOnly + SameSite=Strict
  cookie 并 302 到 `/`；之后同源静态资源与 `<audio>`/API 都自动携带 cookie。
  无有效令牌的 `/api/*` 请求返回 401。生产模式关闭 /docs 与 /openapi.json。
- 开发模式（未设置 ET_SESSION_TOKEN 且未设 ET_DESKTOP=1）：不校验令牌，
  方便 `uvicorn app.main:app --reload` + Vite dev server；但仍校验 Host/Origin
  与请求体大小，防止恶意网页跨站驱动本地 API。
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .api.routes import api
from .core import db, security
from .core.config import APP_TITLE, APP_VERSION, WEB_DIST, ensure_dirs, is_frozen

DEV_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
]
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
MAX_BODY_BYTES = 25 * 1024 * 1024  # 普通 JSON 请求体上限；上传路由单独按 20MB 流式限制


def _desktop_mode() -> bool:
    return is_frozen() or os.environ.get("ET_DESKTOP") == "1"


def _auth_required() -> bool:
    return bool(security.session_token()) or _desktop_mode()


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_dirs()
    db.init_db()
    yield
    # 应用关闭时取消后台 ECDICT 构建并等待 worker 收尾（线程为非 daemon，下载超时 2s）
    try:
        from .core import wordbook_builder

        wordbook_builder.stop_and_join(timeout=9.0)
    except Exception:
        pass


# 只要处于鉴权模式（冻结 / ET_DESKTOP=1 / 显式设置会话令牌），就按生产模式关闭 docs 与 CORS
_prod = _auth_required()
app = FastAPI(
    title=APP_TITLE,
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None if _prod else "/docs",
    redoc_url=None if _prod else "/redoc",
    openapi_url=None if _prod else "/openapi.json",
)

if not _prod:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=DEV_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*", "X-ET-Token"],
    )


def _host_ok(request: Request) -> bool:
    """Host 头必须是本机地址（防 DNS rebinding）。"""
    host = (request.headers.get("host") or "").strip().lower()
    if not host:
        return True
    if host.startswith("["):
        hostname = host[1:].split("]", 1)[0]
    else:
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return hostname in ALLOWED_HOSTS


def _origin_ok(request: Request) -> bool:
    """跨站写请求拒绝：Origin/Referer 必须是本机（与当前 Host 同源）或开发前端。"""
    from urllib.parse import urlsplit

    method = request.method.upper()
    if method in {"GET", "HEAD", "OPTIONS"}:
        return True
    origin = (request.headers.get("origin") or "").strip().lower()
    if not origin:
        referer = (request.headers.get("referer") or "").strip().lower()
        if not referer:
            return True  # 同源 fetch 可能不带 Origin（curl/测试客户端）
        try:
            parsed_ref = urlsplit(referer)
        except ValueError:
            return False
        if not parsed_ref.scheme or not parsed_ref.netloc:
            return False  # 畸形 Referer（如 "null"）按不可信处理
        origin = f"{parsed_ref.scheme}://{parsed_ref.netloc}"
    if origin in DEV_ORIGINS:
        return True
    try:
        parsed = urlsplit(origin)
        hostname = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not hostname or hostname not in ALLOWED_HOSTS:
        return False
    # 开发模式：仅允许与当前请求 Host 完全同源（含端口）；桌面模式允许本机任意端口（随机端口）
    if _auth_required():
        return True
    req_host = (request.headers.get("host") or "").strip().lower()
    if not req_host:
        return True
    origin_host = parsed.netloc.lower()
    return origin_host == req_host


class _BodyTooLarge(Exception):
    pass


async def _read_body_limited(receive, limit: int) -> bytes:
    """按实际字节读取 ASGI 请求体；超过 limit 抛 _BodyTooLarge。"""
    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message.get("type") != "http.request":
            if message.get("type") == "http.disconnect":
                break
            continue
        body = message.get("body") or b""
        total += len(body)
        if total > limit:
            raise _BodyTooLarge()
        chunks.append(body)
        if not message.get("more_body"):
            break
    return b"".join(chunks)


class SessionGuardMiddleware:
    """纯 ASGI 中间件：Host/Origin 校验 + 桌面令牌校验 + 请求体大小上限。

    用纯 ASGI 包装（而非 BaseHTTPMiddleware）以便在读取并缓存请求体后，
    把同一份 body 正确回放给下游应用（chunked 小请求不再丢 body）。
    """

    def __init__(self, app):
        self.app = app

    @staticmethod
    def _with_cors(scope, headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
        """开发模式：给中间件直接返回的错误响应补 CORS 头，让 Vite 5173 能读到 detail。"""
        if _prod:
            return headers
        origin = ""
        for k, v in scope.get("headers") or []:
            if k.lower() == b"origin":
                origin = v.decode("latin-1")
                break
        if origin in DEV_ORIGINS:
            headers = list(headers)
            headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
            headers.append((b"access-control-allow-credentials", b"true"))
            headers.append((b"vary", b"Origin"))
        return headers

    async def _send_error(self, scope, receive, send, body: dict, status: int) -> None:
        async def send_cors(message):
            if message["type"] == "http.response.start":
                headers = self._with_cors(scope, list(message.get("headers") or []))
                names = {k.lower() for k, _ in headers}
                for k, v in (
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                ):
                    if k not in names:
                        headers.append((k, v))
                message = {**message, "headers": headers}
            await send(message)
        await JSONResponse(body, status_code=status)(scope, receive, send_cors)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        if not _host_ok(request):
            await self._send_error(scope, receive, send, {"detail": "拒绝非本机 Host 的请求"}, 400)
            return
        if not _origin_ok(request):
            await self._send_error(scope, receive, send, {"detail": "拒绝跨站写请求"}, 403)
            return

        path = request.url.path
        # /api/health 只返回存活状态，允许无凭证探活；其余 /api 仍需鉴权
        if path.startswith("/api") and path != "/api/health" and _auth_required():
            token = security.session_token()
            cookie = request.cookies.get(security.SESSION_COOKIE, "")
            header = request.headers.get("X-ET-Token", "")
            if not (security.tokens_equal(cookie, token) or security.tokens_equal(header, token)):
                await self._send_error(scope, receive, send, {"detail": "未授权的本地请求"}, 401)
                return

        # 请求体大小上限：优先 Content-Length；chunked 或缺失时按实际读取字节计数
        length = request.headers.get("content-length")
        if length:
            try:
                if int(length) > MAX_BODY_BYTES:
                    await self._send_error(scope, receive, send, {"detail": "请求体超过 25MB 上限"}, 413)
                    return
            except ValueError:
                await self._send_error(scope, receive, send, {"detail": "Content-Length 不合法"}, 400)
                return
        elif request.method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            try:
                body = await _read_body_limited(receive, MAX_BODY_BYTES)
            except _BodyTooLarge:
                await self._send_error(scope, receive, send, {"detail": "请求体超过 25MB 上限"}, 413)
                return
            sent_body = False

            async def replay_receive():
                nonlocal sent_body
                if not sent_body:
                    sent_body = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            receive = replay_receive

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                names = {k.lower() for k, _ in headers}
                for k, v in (
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                ):
                    if k not in names:
                        headers.append((k, v))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(SessionGuardMiddleware)


app.include_router(api)


@app.get("/api/health")
def health():
    return {"ok": True, "version": app.version, "desktop": _desktop_mode(),
            "auth_required": _auth_required()}


@app.get("/auth/session")
def auth_session(request: Request, token: str = "", code: str = ""):
    """用一次性登录码（优先）或会话令牌换 HttpOnly cookie，然后 302 到首页。

    一次性登录码短时有效且只能消费一次；会话令牌不进入 URL 历史。
    """
    expected = security.session_token()
    if _auth_required():
        cookie = request.cookies.get(security.SESSION_COOKIE, "")
        has_session = security.tokens_equal(cookie, expected)
        ok = security.consume_login_code(code) or security.tokens_equal(token, expected)
        if not ok and not has_session:
            return JSONResponse({"detail": "会话令牌无效或登录码已过期"}, status_code=401)
        resp = RedirectResponse(url="/", status_code=302)
        resp.set_cookie(
            key=security.SESSION_COOKIE, value=expected,
            httponly=True, samesite="strict", path="/",
            secure=False,  # 本地 127.0.0.1 http
        )
        return resp
    return RedirectResponse(url="/", status_code=302)


if WEB_DIST.exists() and (WEB_DIST / "index.html").exists():
    if (WEB_DIST / "assets").exists():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/")
    def index(request: Request, token: str = "", code: str = ""):
        if (token or code) and _auth_required():
            # 兼容直接带 token / 一次性登录码打开首页：转去 /auth/session 种 cookie
            params = []
            if code:
                params.append("code=" + code)
            if token:
                params.append("token=" + token)
            return RedirectResponse(url="/auth/session?" + "&".join(params), status_code=302)
        return FileResponse(WEB_DIST / "index.html")

    @app.get("/{path:path}")
    def spa_fallback(path: str):
        if path.startswith("api/") or path.startswith("auth/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if path.startswith("assets/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if _prod and path in ("docs", "redoc", "openapi.json"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        candidate = (WEB_DIST / path).resolve()
        try:
            candidate.relative_to(WEB_DIST.resolve())
        except ValueError:
            return JSONResponse({"detail": "Forbidden"}, status_code=403)
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(WEB_DIST / "index.html")

else:

    @app.get("/")
    def index_missing():
        return JSONResponse({
            "detail": "前端静态资源未构建：请在 web/ 下执行 npm run build。",
            "api_docs": "/docs" if not _prod else "",
        })
