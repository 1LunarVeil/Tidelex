"""一键构建桌面客户端：前端构建 -> 图标生成 -> PyInstaller 打包 -> 安装器/便携包。

用法：
    .venv/Scripts/python.exe scripts/build_desktop.py
    .venv/Scripts/python.exe scripts/build_desktop.py --skip-web
    .venv/Scripts/python.exe scripts/build_desktop.py --no-installer

产物：
    dist/Tidelex/Tidelex.exe
    dist/installer/Tidelex-Setup-<version>-x64.exe
    dist/Tidelex-Portable-<version>-x64.zip
    dist/SHA256SUMS.txt
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 不得进入发行产物的包前缀（测试框架与开发期依赖）
FORBIDDEN_PYZ_PREFIXES = (
    "_pytest", "pluggy", "iniconfig", "pygments", "httpx", "httpcore", "h11",
    "setuptools", "pkg_resources", "dotenv", "colorama", "PyInstaller",
    "altgraph", "pefile", "win32ctypes", "packaging", "ordlookup",
    "pytest", "tkinter", "matplotlib", "numpy", "PIL", "IPython", "sounddevice",
    "scipy", "pandas", "watchfiles", "yaml", "edge_tts", "aiohttp",
    "webview.platforms.android", "webview.platforms.cocoa",
    "webview.platforms.gtk", "webview.platforms.qt",
    "webview.platforms.cef", "webview.platforms.mshtml",
)


def get_version() -> str:
    """从 config.py 读取 APP_VERSION，保证打包版本与代码一致。"""
    text = (ROOT / "app" / "core" / "config.py").read_text(encoding="utf-8")
    m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("无法从 app/core/config.py 读取 APP_VERSION")
    return m.group(1)


def version_numeric(version: str) -> str:
    """语义化版本转 Windows 文件版本号：0.1.0-alpha.1 -> 0.1.0.0。"""
    nums = [int(x) for x in re.findall(r"\d+", version)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return ".".join(str(x) for x in nums + [0])


def generate_version_info(version: str) -> Path:
    """按当前版本生成 version_info.txt，避免 exe 属性与安装器版本漂移。"""
    numeric = version_numeric(version)
    nums = tuple(int(x) for x in numeric.split("."))
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={nums},
    prodvers={nums},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('080404b0', [
        StringStruct('CompanyName', 'Tidelex'),
        StringStruct('FileDescription', 'Tidelex English Learning Station'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', 'Tidelex'),
        StringStruct('OriginalFilename', 'Tidelex.exe'),
        StringStruct('ProductName', 'Tidelex English Learning Station'),
        StringStruct('ProductVersion', '{version}')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    out = ROOT / "version_info.txt"
    out.write_text(content, encoding="utf-8", newline="\n")
    return out


def clean_old_artifacts() -> None:
    """构建前清理旧安装器/便携包/校验文件与工具状态目录，避免失败时残留旧版本产物。"""
    for pattern in ("Tidelex-Portable-*.zip", "SHA256SUMS.txt"):
        for p in (ROOT / "dist").glob(pattern):
            p.unlink(missing_ok=True)
    installer_dir = ROOT / "dist" / "installer"
    if installer_dir.exists():
        for p in installer_dir.glob("Tidelex-Setup-*.exe"):
            p.unlink(missing_ok=True)
    # 外部工具可能在本机 dist/ 下留下状态目录，不应出现在发布产物里
    for tool_dir in (ROOT / "dist" / ".mimosa",):
        if tool_dir.is_dir():
            shutil.rmtree(tool_dir, ignore_errors=True)


def prune_non_windows_assets() -> None:
    """移除 PyInstaller 从 pywebview 带入的非 Windows 资源（如 android jar）。"""
    internal = ROOT / "dist" / "Tidelex" / "_internal" / "webview" / "lib"
    for name in ("pywebview-android.jar",):
        p = internal / name
        if p.exists():
            p.unlink(missing_ok=True)


def build_web() -> None:
    """固定命令与固定参数调用前端构建（不拼接任何外部输入，不使用 shell）。

    干净检出时 web/node_modules 不存在，先按 package-lock.json 安装依赖。
    """
    web = ROOT / "web"
    # 始终按 package-lock.json 重新安装，避免 lockfile 变更后沿用旧 node_modules
    if sys.platform == "win32":
        subprocess.run(["npm.cmd", "ci"], cwd=str(web), check=True, shell=False)
        subprocess.run(["npm.cmd", "run", "build"], cwd=str(web), check=True, shell=False)
    else:
        subprocess.run(["npm", "ci"], cwd=str(web), check=True, shell=False)
        subprocess.run(["npm", "run", "build"], cwd=str(web), check=True, shell=False)


def build_icon() -> None:
    logo = ROOT / "logo.png"
    if not logo.exists():
        print("缺少 logo.png，跳过图标生成")
        return
    try:
        from PIL import Image
    except ImportError:
        print("未安装 Pillow，跳过图标生成（保留已有 app.ico）")
        return
    im = Image.open(logo).convert("RGBA")
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    im.save(ROOT / "app.ico", format="ICO", sizes=sizes)
    pub = ROOT / "web" / "public"
    pub.mkdir(parents=True, exist_ok=True)
    im.resize((64, 64), Image.LANCZOS).save(pub / "favicon.png")
    print("图标已生成：app.ico、web/public/favicon.png")


def verify_pyz_clean() -> None:
    """检查 PyInstaller PYZ 归档不含测试/开发期依赖。"""
    toc = ROOT / "build" / "Tidelex" / "PYZ-00.toc"
    if not toc.is_file():
        raise SystemExit("打包校验失败：缺少 build/Tidelex/PYZ-00.toc")
    text = toc.read_text(encoding="utf-8", errors="ignore")
    names = set(re.findall(r"'([A-Za-z_][A-Za-z0-9_.]*)'", text))
    found: dict[str, int] = {}
    for prefix in FORBIDDEN_PYZ_PREFIXES:
        n = sum(1 for x in names if x == prefix or x.startswith(prefix + "."))
        if n:
            found[prefix] = n
    if found:
        raise SystemExit(f"打包校验失败：exe 仍包含不应分发的依赖 {found}")
    print("打包校验通过：未包含测试框架/开发期依赖")


def _latest_mtime(root: Path, skip_names: tuple[str, ...] = ()) -> float:
    latest = 0.0
    for p in root.rglob("*"):
        if p.is_file() and p.name not in skip_names:
            try:
                latest = max(latest, p.stat().st_mtime)
            except OSError:
                continue
    return latest


def build_exe() -> None:
    """固定参数调用 PyInstaller 模块（不拼接外部输入）。"""
    if not (ROOT / "Tidelex.spec").is_file():
        raise SystemExit("缺少 Tidelex.spec")
    web_index = ROOT / "web" / "dist" / "index.html"
    if not web_index.is_file():
        raise SystemExit("缺少前端产物 web/dist/index.html；请先执行 npm run build（不要使用 --skip-web）")
    # web/public/favicon.png 由 build_icon() 在构建时自动生成，不参与陈旧判断
    src_dirs = [d for d in (ROOT / "web" / "src", ROOT / "web" / "public") if d.is_dir()]
    if src_dirs:
        try:
            newest_src = max(_latest_mtime(d, skip_names=("favicon.png",)) for d in src_dirs)
            if web_index.stat().st_mtime < newest_src:
                raise SystemExit(
                    "前端产物 web/dist 早于 web/src 最新修改，已过期；请重新执行 npm run build"
                    "（或去掉 --skip-web）"
                )
        except OSError:
            pass
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "Tidelex.spec", "--noconfirm", "--clean"],
        cwd=str(ROOT), check=True, shell=False,
    )
    out = ROOT / "dist" / "Tidelex" / "Tidelex.exe"
    if not out.exists():
        raise SystemExit("打包失败：没有找到 dist/Tidelex/Tidelex.exe")
    verify_pyz_clean()
    prune_non_windows_assets()
    total = sum(p.stat().st_size for p in (ROOT / "dist" / "Tidelex").rglob("*") if p.is_file())
    print(f"完成：{out}")
    print(f"目录大小：{total / 1e6:.1f} MB")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_iscc() -> Path | None:
    """定位 Inno Setup 编译器（ISCC.exe）。可用 ET_ISCC 覆盖。"""
    env = Path(os.environ.get("ET_ISCC", ""))
    if str(env) not in ("", ".") and env.is_file():
        return env
    candidates = [
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        Path.home() / "AppData" / "Local" / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ]
    for c in candidates:
        if c.is_file():
            return c
    found = shutil.which("iscc") or shutil.which("ISCC")
    return Path(found) if found else None


def build_installer(version: str, numeric: str) -> Path:
    """调用 Inno Setup 生成 per-user 安装器（固定参数、不使用 shell）。"""
    iscc = find_iscc()
    if iscc is None:
        raise SystemExit(
            "未找到 Inno Setup 编译器 ISCC.exe；请安装 Inno Setup 6 或设置 ET_ISCC，"
            "或使用 --no-installer（只生成 exe 与便携包）"
        )
    script = ROOT / "scripts" / "installer" / "Tidelex.iss"
    out_dir = ROOT / "dist" / "installer"
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(iscc),
            f"/DAppVersion={version}",
            f"/DAppVersionNumeric={numeric}",
            f"/DProjectRoot={ROOT}",
            str(script),
        ],
        cwd=str(ROOT), check=True, shell=False,
    )
    out = out_dir / f"Tidelex-Setup-{version}-x64.exe"
    if not out.exists():
        raise SystemExit(f"安装器构建失败：没有找到 {out}")
    print(f"安装器：{out}（{out.stat().st_size / 1e6:.1f} MB）")
    return out


def build_portable(version: str) -> Path:
    """把 dist/Tidelex 打成带顶层 Tidelex/ 目录的便携 ZIP（含许可证与快捷方式脚本）。"""
    src = ROOT / "dist" / "Tidelex"
    if not (src / "Tidelex.exe").is_file():
        raise SystemExit("缺少 dist/Tidelex/Tidelex.exe")
    out = ROOT / "dist" / f"Tidelex-Portable-{version}-x64.zip"
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                zf.write(p, Path("Tidelex") / p.relative_to(src))
        for rel in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            f = ROOT / rel
            if not f.is_file():
                raise SystemExit(f"缺少 {rel}，无法生成便携包")
            zf.write(f, Path("Tidelex") / rel)
        shortcut = ROOT / "scripts" / "create_shortcut.ps1"
        if shortcut.is_file():
            zf.write(shortcut, Path("Tidelex") / "scripts" / "create_shortcut.ps1")
        readme = (
            "Tidelex英语学习站 便携版\n"
            "1. 请先把整个压缩包解压到一个文件夹，再双击 Tidelex\\Tidelex.exe。\n"
            "2. 不要直接在压缩包里运行，也不要把 exe 单独复制出去。\n"
            "3. 个人数据默认保存在 %LOCALAPPDATA%\\Tidelex，升级或切换安装版/便携版不会丢失。\n"
            "4. 需要桌面快捷方式时，可运行 Tidelex\\scripts\\create_shortcut.ps1，"
            "或右键 Tidelex.exe -> 发送到 -> 桌面快捷方式。\n"
            "5. 首次运行未签名程序时，Windows SmartScreen 可能提示：更多信息 -> 仍要运行。\n"
            "6. 许可证：MIT（见 Tidelex\\LICENSE）；第三方组件声明见 Tidelex\\THIRD_PARTY_NOTICES.md。\n"
        )
        zf.writestr("Tidelex/使用说明.txt", readme)
    print(f"便携包：{out}（{out.stat().st_size / 1e6:.1f} MB）")
    return out


def write_checksums(files: list[Path]) -> Path:
    out = ROOT / "dist" / "SHA256SUMS.txt"
    dist = (ROOT / "dist").resolve()
    lines = []
    for p in files:
        p = p.resolve()
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(dist).as_posix()
        except ValueError:
            rel = p.name
        lines.append(f"{_sha256_file(p)}  {rel}")
    # 固定 LF，保证 Git Bash / Linux 的 sha256sum -c 可直接使用
    out.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    print(f"校验文件：{out}")
    return out


def _ensure_utf8_stdout() -> None:
    """Windows 英文版 CI 默认 cp1252，中文日志会直接抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main() -> None:
    _ensure_utf8_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-web", action="store_true", help="跳过前端构建（仍要求 web/dist 存在）")
    ap.add_argument("--skip-icon", action="store_true", help="跳过图标生成")
    ap.add_argument("--no-installer", action="store_true", help="不生成 Setup 安装器")
    ap.add_argument("--no-portable", action="store_true", help="不生成便携 ZIP")
    args = ap.parse_args()
    version = get_version()
    numeric = version_numeric(version)
    print(f"版本：{version}（文件版本 {numeric}）")
    clean_old_artifacts()
    generate_version_info(version)
    if not args.skip_icon:
        build_icon()
    if not args.skip_web:
        build_web()
    build_exe()
    artifacts: list[Path] = []
    if not args.no_installer:
        artifacts.append(build_installer(version, numeric))
    if not args.no_portable:
        artifacts.append(build_portable(version))
    if artifacts:
        write_checksums(artifacts)
    # 打包结束后再清理一次，避免构建期间外部工具写回 dist/.mimosa
    for tool_dir in (ROOT / "dist" / ".mimosa",):
        if tool_dir.is_dir():
            shutil.rmtree(tool_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
