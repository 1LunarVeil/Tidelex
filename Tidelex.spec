# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onedir）。

产物：dist/Tidelex/Tidelex.exe
- 只读资源：web/dist（前端）、app/core/schema.sql、内置教程（前端打包）、logo
- 可写数据：默认 %LOCALAPPDATA%/Tidelex（数据库、词本、缓存、WebView2 用户数据）
- 不打包：edge-tts、用户词本、ECDICT、data/、.venv、测试
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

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

# pywebview 整包收集（含 winforms 宿主与 edgechromium）
for pkg in ("webview",):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# uvicorn / fastapi 子模块
hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("fastapi")
hiddenimports += collect_submodules("starlette")
hiddenimports += collect_submodules("anyio")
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
        "tkinter", "matplotlib", "numpy", "PIL", "pytest", "IPython",
        "sounddevice", "scipy", "pandas",
        "edge_tts", "aiohttp",  # 首版 exe 不打包 edge-tts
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
