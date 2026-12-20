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
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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


def build_web() -> None:
    """固定命令与固定参数调用前端构建（不拼接任何外部输入，不使用 shell）。

    干净检出时 web/node_modules 不存在，先按 package-lock.json 安装依赖。
    """
    web = ROOT / "web"
    need_install = not (web / "node_modules").exists()
    if sys.platform == "win32":
        if need_install:
            subprocess.run(["npm.cmd", "ci"], cwd=str(web), check=True, shell=False)
        subprocess.run(["npm.cmd", "run", "build"], cwd=str(web), check=True, shell=False)
    else:
        if need_install:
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


def build_exe() -> None:
    """固定参数调用 PyInstaller 模块（不拼接外部输入）。"""
    if not (ROOT / "Tidelex.spec").is_file():
        raise SystemExit("缺少 Tidelex.spec")
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "Tidelex.spec", "--noconfirm", "--clean"],
        cwd=str(ROOT), check=True, shell=False,
    )
    out = ROOT / "dist" / "Tidelex" / "Tidelex.exe"
    if not out.exists():
        raise SystemExit("打包失败：没有找到 dist/Tidelex/Tidelex.exe")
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
    env = Path(__import__("os").environ.get("ET_ISCC", ""))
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
        raise SystemExit("未找到 Inno Setup 编译器 ISCC.exe；请安装 Inno Setup 6 或设置 ET_ISCC，或使用 --no-installer")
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
    """把 dist/Tidelex 打成带顶层 Tidelex/ 目录的便携 ZIP。"""
    src = ROOT / "dist" / "Tidelex"
    if not (src / "Tidelex.exe").is_file():
        raise SystemExit("缺少 dist/Tidelex/Tidelex.exe")
    out = ROOT / "dist" / f"Tidelex-Portable-{version}-x64.zip"
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                zf.write(p, Path("Tidelex") / p.relative_to(src))
        readme = (
            "Tidelex英语学习站 便携版\n"
            "1. 请先把整个压缩包解压到一个文件夹，再双击 Tidelex\\Tidelex.exe。\n"
            "2. 不要直接在压缩包里运行，也不要把 exe 单独复制出去。\n"
            "3. 个人数据默认保存在 %LOCALAPPDATA%\\Tidelex，升级或切换安装版/便携版不会丢失。\n"
            "4. 首次运行未签名程序时，Windows SmartScreen 可能提示：更多信息 -> 仍要运行。\n"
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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-web", action="store_true", help="跳过前端构建")
    ap.add_argument("--skip-icon", action="store_true", help="跳过图标生成")
    ap.add_argument("--no-installer", action="store_true", help="不生成 Setup 安装器")
    ap.add_argument("--no-portable", action="store_true", help="不生成便携 ZIP")
    args = ap.parse_args()
    version = get_version()
    numeric = version_numeric(version)
    print(f"版本：{version}（文件版本 {numeric}）")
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


if __name__ == "__main__":
    main()
