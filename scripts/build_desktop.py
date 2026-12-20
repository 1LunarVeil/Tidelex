"""一键构建桌面客户端：前端构建 -> 图标生成 -> PyInstaller 打包。

用法：
    .venv/Scripts/python.exe scripts/build_desktop.py
    .venv/Scripts/python.exe scripts/build_desktop.py --skip-web
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-web", action="store_true", help="跳过前端构建")
    ap.add_argument("--skip-icon", action="store_true", help="跳过图标生成")
    args = ap.parse_args()
    if not args.skip_icon:
        build_icon()
    if not args.skip_web:
        build_web()
    build_exe()


if __name__ == "__main__":
    main()
