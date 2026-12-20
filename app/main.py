"""FastAPI 应用入口。

- 生产/桌面模式：uvicorn 绑定 127.0.0.1 随机端口；每次启动生成会话令牌。
  窗口首次访问 `/?token=...` -> 服务端设置 HttpOnly + SameSite=Strict cookie
  并 302 到 `/`；之后同源静态资源与 `<audio>`/API 都自动携带 cookie。
  无有效令牌的 `/api/*` 请求返回 401。生产模式关闭 /docs 与 /openapi.json。
- 开发模式（未设置 ET_SESSION_TOKEN 且未设 ET_DESKTOP=1）：不校验令牌，
  方便 `uvicorn app.main:app --reload` + Vite dev server。
"""
from __future__ import annotations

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


def _desktop_mode() -> bool:
    return is_frozen() or os.environ.get("ET_DESKTOP") == "1"


def _auth_required() -> bool:
    return bool(security.session_token()) or _desktop_mode()


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_dirs()
    db.init_db()
    yield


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


@app.middleware("http")
async def session_guard(request: Request, call_next):
    """桌面模式下保护所有 /api 请求；静态页本身不含敏感数据。"""
    path = request.url.path
    if path.startswith("/api") and _auth_required():
        token = security.session_token()
        cookie = request.cookies.get(security.SESSION_COOKIE, "")
        header = request.headers.get("X-ET-Token", "")
        if not (security.tokens_equal(cookie, token) or security.tokens_equal(header, token)):
            return JSONResponse({"detail": "未授权的本地请求"}, status_code=401)
    response = await call_next(request)
    # 安全响应头
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


app.include_router(api)


@app.get("/api/health")
def health():
    return {"ok": True, "version": app.version, "desktop": _desktop_mode(),
            "auth_required": _auth_required()}


@app.get("/auth/session")
def auth_session(request: Request, token: str = ""):
    """用一次性 URL 中的 token 换会话 cookie，然后 302 到首页。

    token 只在 URL 上出现这一次：响应立即重定向，页面内容不再带 token。
    """
    expected = security.session_token()
    if _auth_required():
        if not security.tokens_equal(token, expected):
            return JSONResponse({"detail": "会话令牌无效"}, status_code=401)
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
    def index(request: Request, token: str = ""):
        if token and _auth_required():
            # 兼容直接带 token 打开首页：转去 /auth/session 种 cookie
            return RedirectResponse(url=f"/auth/session?token={token}", status_code=302)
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
