"""桌面客户端入口（PyInstaller 与源码运行共用）。

职责：
1. 启动早期容错：数据目录不可写、数据库损坏、ET_PORT 非法时给中文提示与日志。
2. 单实例：Windows 命名互斥量；已有实例时通过控制端口发「聚焦」消息，
   调用其 pywebview 窗口还原并置顶，随后退出本进程（不打开数据库）。
3. 启动服务：uvicorn.Server 在后台线程监听 127.0.0.1 的随机空闲端口；
   每次启动生成随机会话令牌（ET_SESSION_TOKEN）与一次性登录码。
4. 打开窗口：pywebview 原生窗口（WebView2，用户数据落在数据目录）→
   Edge --app 独立窗口 → 默认浏览器。窗口首次打开 /?token=... 换取
   HttpOnly 会话 cookie，之后所有 /api 请求自动携带；关闭窗口后应用自动退出。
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


class _NullWriter(io.TextIOBase):
    """窗口模式（console=False）下的占位输出流：丢弃一切写入，不抛 OSError。"""

    def write(self, s):  # noqa: D401
        return len(s or "")

    def flush(self):
        return None


def _ensure_streams() -> None:
    """窗口模式（console=False）下 stdout/stderr 可能是 None 或无效句柄。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        ok = stream is not None
        if ok:
            try:
                stream.write("")
                stream.flush()
            except Exception:
                ok = False
        if not ok:
            setattr(sys, name, _NullWriter())


def _ensure_paths_on_sys_path() -> None:
    base = getattr(sys, "_MEIPASS", None)
    if base and base not in sys.path:
        sys.path.insert(0, base)
    if not getattr(sys, "frozen", False):
        root = str(Path(__file__).resolve().parent)
        if root not in sys.path:
            sys.path.insert(0, root)


_ensure_paths_on_sys_path()


def _setup_logging_fallback() -> None:
    """数据目录日志不可写时，退回 %TEMP% 或内存日志，避免裸崩溃。"""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    candidates: list[Path] = []
    try:
        from app.core import config

        candidates.append(config.LOG_DIR / "app.log")
    except Exception:
        pass
    temp = os.environ.get("TEMP") or os.environ.get("TMP")
    if temp:
        candidates.append(Path(temp) / "Tidelex" / "app.log")
    for log_file in candidates:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(
                log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            handler.setFormatter(logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
            ))
            root.addHandler(handler)
            return
        except Exception:
            continue
    root.addHandler(logging.NullHandler())


def setup_logging() -> None:
    _setup_logging_fallback()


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
    """创建命名互斥量。返回句柄；已存在时返回 None（ERROR_ALREADY_EXISTS）。"""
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
    """通知已存在的实例聚焦窗口；只连接 127.0.0.1 上记录的控制端口。"""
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
                # lifespan 关闭时会取消并 join 后台构建（stop_and_join 最多 9 秒），
                # 因此 uvicorn 等待在途请求结束的时间必须覆盖它，避免截断收尾。
                timeout_graceful_shutdown=15,
            )
            self.server = uvicorn.Server(cfg)
            self.server.install_signal_handlers = lambda: None  # 线程内不注册信号
            self.started.set()
            self.server.run()
        except Exception as exc:  # pragma: no cover - 启动失败路径
            self.error = exc
            self.started.set()
            log.exception("server thread failed")

    def shutdown(self, timeout: float = 5.0) -> None:
        """请求 uvicorn 优雅退出并等待线程结束。"""
        server = self.server
        if server is not None:
            try:
                server.should_exit = True
            except Exception:
                pass
        if self.is_alive():
            self.join(timeout=timeout)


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


def _clean_child_env() -> dict:
    """子进程环境：不传递本地会话令牌。"""
    env = dict(os.environ)
    env.pop("ET_SESSION_TOKEN", None)
    env.pop("ET_ALLOW_FIXED_TOKEN", None)
    return env


def _open_edge_app(url: str) -> subprocess.Popen | None:
    """用 Edge --app 打开；返回子进程句柄供退出/聚焦使用。"""
    exe = _find_edge()
    if not exe:
        return None
    from app.core import config

    profile = config.DATA_DIR / "edge-profile"
    profile.mkdir(parents=True, exist_ok=True)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.Popen(
            [
                str(exe), f"--app={url}", f"--user-data-dir={profile}",
                "--window-size=1180,860", "--no-first-run", "--no-default-browser-check",
            ],
            creationflags=creationflags,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=_clean_child_env(),
        )
    except OSError:
        log.exception("launch Edge app failed")
        return None


def _focus_edge_window(proc: subprocess.Popen | None) -> bool:
    """把回退模式的 Edge 窗口置前；失败返回 False。"""
    if proc is None or proc.poll() is not None or sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        target_pid = proc.pid
        found: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_proc(hwnd, _lparam):
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == target_pid and user32.IsWindowVisible(hwnd):
                found.append(int(hwnd))
            return True

        user32.EnumWindows(enum_proc, 0)
        if not found:
            return False
        hwnd = found[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        log.exception("focus edge window failed")
        return False


def _terminate_proc(proc: subprocess.Popen, timeout: float = 3.0) -> None:
    """终止子进程：先 terminate，超时再 kill。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=timeout)
        except Exception:
            pass


class WindowHandle:
    """保存 pywebview 窗口引用与回退进程句柄，供聚焦消息调用。"""

    def __init__(self) -> None:
        self.window = None
        self.fallback_proc: subprocess.Popen | None = None
        self.fallback_base = ""
        self.used_webbrowser = False
        # 用独立 Event 让主循环线程无需抢 _fallback_lock 就能看到“正在重开”，
        # 避免 focus() 持锁期间主循环被阻塞、拿到锁时标志已复位。
        self._reopening = threading.Event()
        self._ready = threading.Event()
        self._fallback_lock = threading.RLock()

    def _fresh_fallback_url(self) -> str:
        if not self.fallback_base:
            return ""
        return f"{self.fallback_base}/?code={_issue_login_code()}"

    def set_fallback(self, proc: subprocess.Popen, base: str) -> None:
        with self._fallback_lock:
            self.fallback_proc = proc
            self.fallback_base = base
            self.used_webbrowser = False
            self._ready.set()

    def set_webbrowser(self, base: str) -> None:
        with self._fallback_lock:
            self.fallback_proc = None
            self.fallback_base = base
            self.used_webbrowser = True
            self._ready.set()

    def mark_ready(self) -> None:
        """窗口/回退句柄已就绪；此前到达的聚焦请求直接忽略，避免启动期重复开窗。"""
        self._ready.set()

    def _open_default_browser(self, url: str) -> bool:
        try:
            webbrowser.open(url)
            return True
        except Exception:
            log.exception("open default browser failed")
            return False

    def focus(self) -> None:
        w = self.window
        if w is not None:
            try:
                # restore/show 内部通过 WinForms Invoke 切回 UI 线程（线程安全）；
                # 不再从 socket 线程直接改 on_top，避免跨线程属性写入。
                w.restore()
                w.show()
                return
            except Exception:
                log.exception("focus window failed")
        if not self._ready.is_set():
            return
        # 默认浏览器调用可能阻塞（系统对话框/无响应），在锁外执行，
        # 避免阻塞主循环的 fallback_running() 与 current_fallback()。
        browser_url = ""
        with self._fallback_lock:
            proc = self.fallback_proc
            if proc is not None and proc.poll() is None:
                if _focus_edge_window(proc):
                    return
                # Edge 窗口无法置前时重开：同一 --user-data-dir 下必须先结束旧 Edge
                # （否则新 msedge 会把任务转交给旧进程后立刻退出）。重开期间置
                # _reopening 事件，让主循环不因旧进程退出而关停服务。
                url = self._fresh_fallback_url()
                if not url:
                    return
                self._reopening.set()
                try:
                    _terminate_proc(proc)
                    self.fallback_proc = None
                    new_proc = _open_edge_app(url)
                    if new_proc is not None:
                        self.fallback_proc = new_proc
                        self.used_webbrowser = False
                    else:
                        # Edge 启动失败：退回默认浏览器，保证应用仍可访问且服务不退出
                        self.used_webbrowser = True
                        browser_url = url
                finally:
                    self._reopening.clear()
            else:
                url = self._fresh_fallback_url()
                if not url:
                    return
                if proc is None and self.used_webbrowser:
                    browser_url = url
                else:
                    new_proc = _open_edge_app(url)
                    if new_proc is not None:
                        self.fallback_proc = new_proc
                        self.used_webbrowser = False
                    else:
                        self.used_webbrowser = True
                        browser_url = url
        if browser_url:
            self._open_default_browser(browser_url)

    def fallback_running(self) -> bool:
        # 先读 Event，不抢锁：focus() 重开期间主循环必须立即看到 True
        if self._reopening.is_set():
            return True
        with self._fallback_lock:
            if self._reopening.is_set():
                return True
            if self.used_webbrowser:
                # 默认浏览器标签页无法可靠追踪，保持服务直到进程被结束
                return True
            proc = self.fallback_proc
            return proc is not None and proc.poll() is None

    def current_fallback(self) -> subprocess.Popen | None:
        with self._fallback_lock:
            return self.fallback_proc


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
            width=1380, height=880, min_size=(1000, 640),
            background_color="#fbfaf7",
            text_select=True,
        )
        handle.window = window

        def on_loaded():
            # 首次带一次性登录码的 URL 换完 cookie 后，把地址里的登录码去掉
            try:
                cur = window.get_current_url() or ""
                if "token=" in cur or "code=" in cur:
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


def _parse_port() -> int:
    raw = (os.environ.get("ET_PORT") or "").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
    except ValueError:
        log.warning("ET_PORT=%r 不是数字，已改用自动端口", raw)
        return 0
    if not 0 <= value <= 65535:
        log.warning("ET_PORT=%r 超出范围，已改用自动端口", raw)
        return 0
    return value


def _prepare_data_dir() -> tuple[bool, str]:
    """确保数据目录可写并初始化数据库；失败返回中文说明。"""
    from app.core import config, db

    try:
        config.ensure_dirs()
    except OSError as exc:
        return False, (
            f"数据目录不可写：{config.DATA_DIR}\n{exc}\n"
            "请检查 ET_HOME 或磁盘权限后重试。"
        )
    try:
        db.init_db()
    except Exception as exc:
        log.exception("database init failed")
        return False, (
            f"数据库初始化失败：{config.DB_PATH}\n{exc}\n"
            "请先备份该文件，或将其重命名后重新启动以重建数据库。"
        )
    return True, ""


# ---------------- 一次性登录码 ----------------
# 会话令牌不进入 URL/命令行/浏览器历史：前端拿到一次性码后换 HttpOnly cookie。
# 码短时有效、单次消费，并在兑换后立即失效（存储位于 app.core.security，主进程与服务线程共用）。
def _issue_login_code() -> str:
    from app.core import security

    return security.issue_login_code()


# ---------------- 主流程 ----------------

def run_desktop(argv: list[str] | None = None) -> int:
    _ensure_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    smoke = os.environ.get("ET_SMOKE_TEST") == "1" or "--smoke" in argv
    no_window = "--no-window" in argv or os.environ.get("ET_NO_WINDOW") == "1"

    # 冒烟测试每次都独立启动，不参与单实例判定（避免干扰已安装实例）
    mutex: int | None = None
    if not smoke:
        # 单实例判定尽量提前：已有实例时只通知聚焦并退出，不打开数据库
        mutex = _create_mutex()
        if mutex is None and sys.platform == "win32":
            for _ in range(3):
                if _notify_existing():
                    log.info("已有实例在运行，已通知其聚焦窗口")
                    return 0
                time.sleep(0.4)
            _show_message(
                "Tidelex英语学习站",
                "检测到 Tidelex 已在运行，但无法唤起已有窗口。\n"
                "请在任务管理器中结束残留的 Tidelex.exe 后重新打开。",
            )
            return 0

    setup_logging()
    ok, msg = _prepare_data_dir()
    if not ok:
        log.error(msg)
        _show_message("Tidelex英语学习站", msg)
        _close_mutex(mutex)
        return 1

    # 会话令牌只由本次启动生成；仅烟雾测试/自动化可用 ET_SESSION_TOKEN 预置，
    # 避免外部环境变量把可预测的令牌带进桌面运行。
    from app.core import config, security

    if smoke or os.environ.get("ET_ALLOW_FIXED_TOKEN") == "1":
        token = os.environ.get(security.SESSION_ENV) or security.new_token()
    else:
        token = security.new_token()
    os.environ[security.SESSION_ENV] = token
    os.environ["ET_DESKTOP"] = "1"

    fixed_port = _parse_port()
    port = fixed_port if fixed_port > 0 else _find_free_port()

    handle = WindowHandle()
    handle.fallback_base = f"http://127.0.0.1:{port}"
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
    server: ServerThread | None = None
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
        # 窗口/浏览器只拿一次性登录码（短 TTL、单次消费），会话令牌不进入 URL
        auth_url = f"{base}/?code={_issue_login_code()}"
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
                ready["token"] = token
                if ready_file:
                    Path(ready_file).write_text(json.dumps(ready, ensure_ascii=False), encoding="utf-8")
                print(json.dumps(ready, ensure_ascii=False), flush=True)
                return 0
            if ready_file:
                Path(ready_file).write_text(json.dumps(ready, ensure_ascii=False), encoding="utf-8")
            print(json.dumps(ready, ensure_ascii=False), flush=True)
            while server.is_alive() and server.error is None:
                time.sleep(0.5)
            return 0 if server.error is None else 1

        opened = _run_webview(auth_url, handle)
        if not opened:
            # 回退到 Edge --app 或默认浏览器：记录进程/URL，并在窗口关闭后自动退出
            proc = _open_edge_app(auth_url)
            if proc is not None:
                handle.set_fallback(proc, base)
                _show_message(
                    "Tidelex英语学习站",
                    "未检测到可用的 WebView2 原生窗口，已改用 Microsoft Edge 应用窗口打开。\n"
                    "关闭该窗口后程序会自动退出。",
                )
                # 主循环始终跟随 handle.fallback_proc（focus 重开新窗口会替换该句柄）
                while True:
                    if not handle.fallback_running():
                        break
                    if not server.is_alive():
                        break
                    time.sleep(0.5)
                current = handle.current_fallback()
                _terminate_proc(current)
            else:
                handle.set_webbrowser(base)
                handle._open_default_browser(auth_url)
                _show_message(
                    "Tidelex英语学习站",
                    "未能创建原生窗口，已在默认浏览器中打开。\n"
                    "用完后请在任务管理器中结束 Tidelex.exe（再次双击桌面图标可重新唤起页面）。",
                )
                while server.is_alive() and server.error is None:
                    time.sleep(0.5)
        else:
            handle.mark_ready()
        return 0
    finally:
        if server is not None:
            # 关闭时 lifespan 会取消并 join 后台构建（最多约 9 秒），等待时间要覆盖它
            server.shutdown(timeout=15)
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
    try:
        raise SystemExit(run_desktop())
    except SystemExit:
        raise
    except BaseException as exc:  # 窗口模式最后的兜底，避免裸英文 traceback
        try:
            _ensure_streams()
            log.exception("unhandled desktop error")
        except Exception:
            pass
        try:
            _show_message("Tidelex英语学习站", f"启动失败：{exc}\n请查看数据目录 logs/app.log。")
        except Exception:
            pass
        raise SystemExit(1)
