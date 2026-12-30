# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onedir）。

产物：dist/Tidelex/Tidelex.exe
- 只读资源：web/dist（前端）、app/core/schema.sql、内置教程（前端打包）、logo
- 可写数据：默认 %LOCALAPPDATA%/Tidelex（数据库、词本、缓存、WebView2 用户数据）
- 不打包：edge-tts、用户词本、ECDICT、data/、.venv、测试
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "web" / "dist"), "web/dist"),
    (str(ROOT / "app" / "core" / "schema.sql"), "app/core"),
    (str(ROOT / "logo.png"), "."),
]

binaries = []
hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "app.main",
    "app.api.routes",
    "app.core.ai.client",
    "app.core.ai.router",
    "app.core.ai.prompts",
    "app.core.wordbook_builder",
    "app.core.online_wordbooks",
    "app.core.plan_adjust",
    "app.core.mistakes",
    "app.core.diagnosis",
    "app.core.security",
    "app.core.vocab",
    "app.core.grading",
    "python_multipart",
    "python_multipart.multipart",
    "clr",
    "openpyxl",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "pythonnet",
    "clr_loader",
]

# pywebview：只收集 Windows 运行所需资源（lib 原生库 + js），不打包其它平台源码
datas += collect_data_files("webview", subdir="lib")
datas += collect_data_files("webview", subdir="js")
binaries += collect_dynamic_libs("webview")
hiddenimports += [
    "webview",
    "webview.util",
    "webview.window",
    "webview.event",
    "webview.guilib",
    "webview.http",
    "webview.menu",
    "webview.screen",
    "webview.state",
    "webview.localization",
    "webview.dom",
    "webview.dom.dom",
    "webview.dom.element",
    "webview.dom.event",
    "webview.dom.propsdict",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
]

# uvicorn / fastapi 子模块（排除测试客户端与 pytest 插件）
hiddenimports += collect_submodules(
    "uvicorn", filter=lambda name: "test" not in name
)
hiddenimports += collect_submodules(
    "fastapi", filter=lambda name: "test" not in name
)
hiddenimports += collect_submodules(
    "starlette", filter=lambda name: "test" not in name
)
hiddenimports += collect_submodules(
    "anyio", filter=lambda name: "pytest" not in name
)
hiddenimports += collect_submodules("clr_loader")
hiddenimports += collect_submodules("pythonnet")

a = Analysis(
    [str(ROOT / "desktop_entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "matplotlib", "numpy", "PIL", "pytest", "_pytest", "pluggy",
        "iniconfig", "pygments", "httpx", "httpcore", "h11", "setuptools",
        "pkg_resources", "IPython", "sounddevice", "scipy", "pandas",
        "watchfiles", "yaml", "dotenv", "colorama",
        "PyInstaller", "altgraph", "pefile", "win32ctypes", "packaging", "ordlookup",
        "edge_tts", "aiohttp",  # 首版 exe 不打包 edge-tts
        # pywebview 非 Windows 平台模块（guilib 按平台分支导入，Windows 不需要）
        "webview.platforms.android", "webview.platforms.cocoa",
        "webview.platforms.gtk", "webview.platforms.qt",
        "webview.platforms.cef", "webview.platforms.mshtml",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Tidelex",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "app.ico"),
    version=str(ROOT / "version_info.txt") if (ROOT / "version_info.txt").exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Tidelex",
)
