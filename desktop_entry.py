"""桌面客户端入口（PyInstaller 与源码运行共用）。

职责：
1. 导入即自检：加载应用配置并初始化数据库（迁移）。
2. 单实例：Windows 命名互斥量；已有实例时通过控制端口发「聚焦」消息，
   调用其 pywebview 窗口还原并置顶，随后退出本进程。
3. 启动服务：uvicorn.Server 在后台线程监听 127.0.0.1 的随机空闲端口；
   每次启动生成随机会话令牌（ET_SESSION_TOKEN）。
4. 打开窗口：pywebview 原生窗口（WebView2，用户数据落在数据目录）→
   Edge --app 独立窗口 → 默认浏览器。窗口首次打开 /?token=... 换取
   HttpOnly 会话 cookie，之后所有 /api 请求自动携带。
5. 日志：数据目录 logs/app.log，按大小轮转保留 3 份。

可用环境变量：
  ET_HOME            覆盖数据目录
  ET_PORT            固定服务端口（默认 0 = 系统分配）
  ET_NO_WINDOW=1     只起服务不开窗口（调试/自动化测试）
  ET_SMOKE_TEST=1    启动后输出就绪信息并以 HTTP 探测，随后自动退出
"""
from __future__ import annotations

import ctypes
import http.client
import io
import json
import logging
import logging.handlers
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

APP_MUTEX = "Global\\TidelexSingleInstance_v1"
CTRL_MAGIC = "ET-FOCUS"

log = logging.getLogger("tidelex")


def _ensure_streams() -> None:
    """窗口模式（console=False）下 stdout/stderr 可能是 None，为依赖它们的库兜底。

    用内存流占位，不接触文件系统。
    """
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()


def _ensure_paths_on_sys_path() -> None:
    base = getattr(sys, "_MEIPASS", None)
    if base and base not in sys.path:
        sys.path.insert(0, base)
    if not getattr(sys, "frozen", False):
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)


_ensure_paths_on_sys_path()


def setup_logging() -> None:
    from app.core import config

    config.ensure_dirs()
    log_file = config.LOG_DIR / "app.log"
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    ))
    root.addHandler(handler)


# ---------------- Windows 进程/互斥量/控制端口 ----------------

def _kernel32():
    """带 argtypes 的 kernel32：句柄按 c_void_p 传递，避免 64 位 HANDLE 被截断。"""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.CloseHandle.restype = ctypes.c_bool
    return k


def _create_mutex() -> int | None:
    """创建命名互斥量。返回句柄；已存在时返回 None（ERROR_ALREADY_EXISTS）。

    使用 use_last_error=True + ctypes.get_last_error()，避免 GetLastError 被
    ctypes/Python 内部调用覆盖而误判。
    """
    if sys.platform != "win32":
        return None
    kernel32 = _kernel32()
    handle = kernel32.CreateMutexW(None, False, APP_MUTEX)
    if not handle:
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return int(handle)


def _close_mutex(handle: int | None) -> None:
    if handle is None or sys.platform != "win32":
        return
    try:
        _kernel32().CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


def _read_instance() -> dict | None:
    from app.core import config

    try:
        return json.loads(config.INSTANCE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_instance(data: dict) -> None:
    from app.core import config

    tmp = config.INSTANCE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(config.INSTANCE_FILE)


def _cleanup_instance(pid: int) -> None:
    from app.core import config

    cur = _read_instance()
    if cur and cur.get("pid") == pid:
        config.INSTANCE_FILE.unlink(missing_ok=True)


def _notify_existing() -> bool:
    """通知已存在的实例聚焦窗口；局域网不可达，仅连接 127.0.0.1 上记录的控制端口。"""
    data = _read_instance()
    if not data:
        return False
    port = int(data.get("ctrl_port", 0) or 0)
    token = str(data.get("ctrl_token", ""))
    if not port or not token:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.8) as s:
            s.sendall(f"{CTRL_MAGIC}|{token}|FOCUS".encode("utf-8"))
        return True
    except OSError:
        return False


def _start_ctrl_server(ctrl_token: str, on_focus) -> tuple[socket.socket, int]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def loop():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            try:
                conn.settimeout(1.5)
                data = conn.recv(256).decode("utf-8", "ignore")
                parts = data.split("|")
                if len(parts) >= 3 and parts[0] == CTRL_MAGIC and secrets.compare_digest(parts[1], ctrl_token):
                    if parts[2] == "FOCUS":
                        on_focus()
            except Exception:
                pass
            finally:
                conn.close()

    t = threading.Thread(target=loop, name="focus-listener", daemon=True)
    t.start()
    return srv, port


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------- 服务线程 ----------------

class ServerThread(threading.Thread):
    def __init__(self, port: int):
        super().__init__(name="uvicorn", daemon=True)
        self.port = port
        self.server = None
        self.started = threading.Event()
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            import uvicorn
            from app.main import app

            cfg = uvicorn.Config(
                app, host="127.0.0.1", port=self.port,
                log_level="warning", access_log=False,
                log_config=None,
            )
            self.server = uvicorn.Server(cfg)
            self.server.install_signal_handlers = lambda: None  # 线程内不注册信号
            self.started.set()
            self.server.run()
        except Exception as exc:  # pragma: no cover - 启动失败路径
            self.error = exc
            self.started.set()
            log.exception("server thread failed")


def _health_ok(port: int, token: str, timeout: float = 1.5) -> bool:
    """对固定回环地址 127.0.0.1 做一次健康检查（不跟随重定向）。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/api/health", headers={"X-ET-Token": token})
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    except OSError:
        return False
    finally:
        conn.close()


def _wait_health(port: int, token: str, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _health_ok(port, token):
            return True
        time.sleep(0.15)
    return False


def _fetch_session_cookie(port: int, token: str) -> str:
    """冒烟辅助：用 /auth/session 换会话 cookie（不跟随重定向）。"""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", f"/auth/session?token={token}")
        resp = conn.getresponse()
        resp.read()
        return resp.getheader("Set-Cookie") or ""
    finally:
        conn.close()


# ---------------- 窗口 ----------------

def _webview2_installed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        keys = [
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_CURRENT_USER, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"),
        ]
        for root, sub in keys:
            try:
                with winreg.OpenKey(root, sub) as k:
                    val, _ = winreg.QueryValueEx(k, "pv")
                    if val and val != "0.0.0.0":
                        return True
            except OSError:
                continue
    except Exception:
        return False
    return False


def _find_edge() -> Path | None:
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for exe in candidates:
        if exe.exists():
            return exe
    return None


def _open_edge_app(url: str) -> bool:
    exe = _find_edge()
    if not exe:
        return False
    from app.core import config

    profile = config.DATA_DIR / "edge-profile"
    profile.mkdir(parents=True, exist_ok=True)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [
            str(exe), f"--app={url}", f"--user-data-dir={profile}",
            "--window-size=1180,860", "--no-first-run", "--no-default-browser-check",
        ],
        creationflags=creationflags,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return True


class WindowHandle:
    """保存 pywebview 窗口引用，供聚焦消息调用。"""

    def __init__(self) -> None:
        self.window = None

    def focus(self) -> None:
        w = self.window
        if w is None:
            return
        try:
            w.restore()
            w.show()
            w.on_top = True
            time.sleep(0.15)
            w.on_top = False
        except Exception:
            log.exception("focus window failed")


def _run_webview(url: str, handle: WindowHandle) -> bool:
    if sys.platform == "win32" and not _webview2_installed():
        log.warning("WebView2 Runtime 未安装，改用 Edge/默认浏览器")
        return False
    try:
        import webview
    except Exception as exc:
        log.warning("pywebview 不可用：%s", exc)
        return False
    try:
        from app.core import config
        from app.core.config import APP_TITLE

        window = webview.create_window(
            APP_TITLE, url,
            width=1380, height=880, min_size=(960, 600),
            background_color="#fbfaf7",
            text_select=True,
        )
        handle.window = window

        def on_loaded():
            # 首次带 token 的 URL 换完 cookie 后，把地址里的 token 去掉
            try:
                if "token=" in (window.get_current_url() or ""):
                    window.load_url(url.split("?")[0])
            except Exception:
                pass

        try:
            window.events.loaded += on_loaded
        except Exception:
            pass
        webview.start(
            gui="edgechromium" if sys.platform == "win32" else None,
            private_mode=False,
            storage_path=str(config.WEBVIEW_DIR),
        )
        return True
    except Exception as exc:
        log.exception("pywebview 启动失败：%s", exc)
        try:
            print(f"[窗口] pywebview 启动失败：{exc}")
        except Exception:
            pass
        return False


def _show_message(title: str, text: str) -> None:
    try:
        print(f"[{title}] {text}")
    except Exception:
        pass
    if sys.platform == "win32" and os.environ.get("ET_NO_DIALOG") != "1":
        try:
            ctypes.windll.user32.MessageBoxW(0, text, title, 0x40)
        except Exception:
            pass


# ---------------- 主流程 ----------------

def run_desktop(argv: list[str] | None = None) -> int:
    _ensure_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    setup_logging()

    no_window = "--no-window" in argv or os.environ.get("ET_NO_WINDOW") == "1"
    smoke = os.environ.get("ET_SMOKE_TEST") == "1" or "--smoke" in argv

    # 会话令牌只由本次启动生成；仅烟雾测试/自动化可用 ET_SESSION_TOKEN 预置，
    # 避免外部环境变量把可预测的令牌带进桌面运行。
    from app.core import security

    if smoke or os.environ.get("ET_ALLOW_FIXED_TOKEN") == "1":
        token = os.environ.get(security.SESSION_ENV) or security.new_token()
    else:
        token = security.new_token()
    os.environ[security.SESSION_ENV] = token
    os.environ["ET_DESKTOP"] = "1"

    from app.core import config, db

    config.ensure_dirs()
    db.init_db()

    # 单实例：先通知旧实例聚焦，再用互斥量判重
    mutex = _create_mutex()
    if mutex is None and sys.platform == "win32":
        if _notify_existing():
            log.info("已有实例在运行，已通知其聚焦窗口")
            return 0
        time.sleep(0.6)
        mutex = _create_mutex()
        if mutex is None and _notify_existing():
            return 0

    fixed_port = int(os.environ.get("ET_PORT", "0") or 0)
    port = fixed_port if fixed_port > 0 else _find_free_port()
    if not smoke and os.environ.get("ET_NO_WINDOW") != "1":
        time.sleep(0.05)

    handle = WindowHandle()
    ctrl_token = secrets.token_urlsafe(16)
    instance = {
        "pid": os.getpid(),
        "port": port,
        "ctrl_host": "127.0.0.1",
        "ctrl_port": 0,
        "ctrl_token": ctrl_token,
        "started_at": time.time(),
    }
    ctrl_srv = None
    try:
        def _on_focus():
            handle.focus()

        ctrl_srv, ctrl_port = _start_ctrl_server(ctrl_token, _on_focus)
        instance["ctrl_port"] = ctrl_port
        _write_instance(instance)

        server = ServerThread(port)
        server.start()
        server.started.wait(10)
        if server.error is not None or not _wait_health(port, token):
            msg = f"本地服务启动失败：{server.error or '健康检查超时'}"
            log.error(msg)
            _show_message("Tidelex英语学习站", msg)
            return 1

        base = f"http://127.0.0.1:{port}"
        auth_url = f"{base}/?token={token}"
        log.info("桌面服务就绪：%s", base)

        if smoke or no_window:
            cookie = _fetch_session_cookie(port, token)
            ready = {
                "ready": True, "port": port,
                "session_cookie": bool(cookie), "pid": os.getpid(),
                "data_dir": str(config.DATA_DIR),
            }
            ready_file = os.environ.get("ET_READY_FILE", "")
            if smoke:
                # 仅自动化冒烟时把 token 写到调用方指定文件或 stdout
                ready["token"] = token
                if ready_file:
                    Path(ready_file).write_text(json.dumps(ready, ensure_ascii=False), encoding="utf-8")
                print(json.dumps(ready, ensure_ascii=False), flush=True)
                return 0
            if ready_file:
                Path(ready_file).write_text(json.dumps(ready, ensure_ascii=False), encoding="utf-8")
            print(json.dumps(ready, ensure_ascii=False), flush=True)
            try:
                while True:
                    time.sleep(0.5)
            except KeyboardInterrupt:
                return 0

        opened = _run_webview(auth_url, handle)
        if not opened:
            if not _open_edge_app(auth_url):
                webbrowser.open(auth_url)
                _show_message(
                    "Tidelex英语学习站",
                    "未能创建原生窗口，已在默认浏览器中打开。\n关闭此提示后程序继续在后台提供服务，可按 Ctrl+C 退出。",
                )
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                return 0
        return 0
    finally:
        try:
            _cleanup_instance(os.getpid())
        finally:
            if ctrl_srv is not None:
                try:
                    ctrl_srv.close()
                except Exception:
                    pass
            _close_mutex(mutex)


if __name__ == "__main__":
    raise SystemExit(run_desktop())
