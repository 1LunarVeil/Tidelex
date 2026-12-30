"""下载并解压 ECDICT 词典数据库。

ECDICT (https://github.com/skywind3000/ECDICT, MIT) 提供 76 万词条的
音标、中文释义、词性分布、词频排名和词形变化，是这个软件的词库底座。

用法：
    python scripts/fetch_ecdict.py
    python scripts/fetch_ecdict.py --manual   # 只打印手工下载地址

安全说明：
- 下载地址是代码里的常量，并且在请求前校验协议与主机名，只允许
  https + github.com / objects.githubusercontent.com
- 解压前逐个校验成员路径，拒绝任何跳出目标目录的条目（zip slip）
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET_DIR = ROOT / "data" / "ecdict"
ZIP_PATH = TARGET_DIR / "ecdict-sqlite-28.zip"
DB_PATH = TARGET_DIR / "stardict.db"

VERSION = "1.0.28"
URL = (
    f"https://github.com/skywind3000/ECDICT/releases/download/{VERSION}/"
    "ecdict-sqlite-28.zip"
)
EXPECTED_SIZE = 216_765_132   # 发布包准确字节数，用于防止下载被截断
EXPECTED_SHA256 = "ea01f76a3b3351021ce47077e89234465cc9441c8793054495320d06c0c3f3f6"

# 只允许从这些主机下载（GitHub release 会 302 到 objects.githubusercontent.com）
ALLOWED_DOWNLOAD_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}


def human(n: float) -> str:
    return f"{n / 1e6:.1f} MB"


def assert_safe_url(url: str) -> None:
    """校验下载地址：必须 https，主机必须在白名单里。"""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise SystemExit(f"拒绝非 https 地址：{url}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_DOWNLOAD_HOSTS:
        raise SystemExit(f"拒绝不在白名单里的主机：{host}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """跟随重定向时逐跳校验协议与主机白名单。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        assert_safe_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_file(path: Path) -> bool:
    if not path.exists() or path.stat().st_size != EXPECTED_SIZE:
        return False
    digest = _sha256_file(path)
    if digest.lower() != EXPECTED_SHA256.lower():
        print("[错误] SHA-256 校验失败，已删除损坏文件，请重新下载。")
        path.unlink(missing_ok=True)
        return False
    return True


def download(dest: Path) -> bool:
    """带断点续传的下载，完成后校验大小与 SHA-256。

    GitHub 的 release CDN 偶尔提前断开，只信 Content-Length 不可靠，
    所以下完必须核对文件大小，不够就续传；校验失败删除文件。
    """
    assert_safe_url(URL)
    opener = urllib.request.build_opener(_SafeRedirect())

    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:
        print(f"代理：{proxy}")

    for attempt in range(1, 6):
        have = dest.stat().st_size if dest.exists() else 0
        if have == EXPECTED_SIZE:
            if _verify_file(dest):
                print(f"已下载完整：{human(have)}")
                return True
            have = 0
        if have > EXPECTED_SIZE:
            dest.unlink(missing_ok=True)
            have = 0

        headers = {"User-Agent": "Mozilla/5.0 (Tidelex)"}
        if have:
            headers["Range"] = f"bytes={have}-"
            print(f"续传（已有 {human(have)}）…")
        else:
            print(f"下载 {URL}")

        req = urllib.request.Request(URL, headers=headers)
        started = time.time()
        try:
            with opener.open(req, timeout=900) as resp:
                mode = "ab" if have and resp.status == 206 else "wb"
                if mode == "wb":
                    have = 0
                with dest.open(mode) as fh:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        fh.write(chunk)
                        have += len(chunk)
                        if have % (20 << 20) < (1 << 20):
                            speed = have / max(time.time() - started, 1) / 1e6
                            print(f"  {human(have)} / {human(EXPECTED_SIZE)}  {speed:.1f} MB/s",
                                  flush=True)
        except Exception as exc:
            print(f"  第 {attempt} 次失败：{exc}")

        if dest.exists() and dest.stat().st_size == EXPECTED_SIZE:
            if _verify_file(dest):
                print(f"下载完成：{human(dest.stat().st_size)}")
                return True

    return False


def _safe_extract(zf: zipfile.ZipFile, target: Path) -> list[str]:
    """解压到 target，拒绝任何越界的成员路径（zip slip）。

    逐条校验 + 逐条解压，只接受"纯文件名、无目录、无 .."的成员——
    ECDICT 的包里只有一个 stardict.db，用它来卡住全部边界。
    """
    base = target.resolve()
    members: list[str] = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename
        # 拒绝绝对路径、盘符、任何目录分隔符与 ..
        if name.startswith(("/", "\\")) or ".." in name:
            raise SystemExit(f"压缩包里有可疑路径，已中止：{name}")
        if "/" in name or "\\" in name or ":" in name:
            raise SystemExit(f"压缩包里有多层目录，已中止：{name}")
        dest = (base / name).resolve()
        try:
            dest.relative_to(base)
        except ValueError:
            raise SystemExit(f"压缩包里有越界路径，已中止：{name}")
        with zf.open(info) as src, dest.open("wb") as out:
            out.write(src.read())
        members.append(name)
    return members


def extract() -> bool:
    if DB_PATH.exists():
        print(f"数据库已存在：{DB_PATH}")
        return True
    if not ZIP_PATH.exists():
        print("没有可解压的 zip")
        return False
    print("解压中（约 850MB，需要一点时间）…")
    try:
        with zipfile.ZipFile(ZIP_PATH) as zf:
            names = _safe_extract(zf, TARGET_DIR)
            print(f"  解出：{', '.join(names)}")
    except zipfile.BadZipFile:
        print("[错误] zip 损坏（可能是下载被截断）。删掉后重跑本脚本。")
        return False
    print(f"完成：{DB_PATH}")
    return True


def _ensure_utf8_stdout() -> None:
    """Windows 英文版控制台默认 cp1252，中文日志会直接抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def main() -> None:
    _ensure_utf8_stdout()
    ap = argparse.ArgumentParser()
    ap.add_argument("--manual", action="store_true", help="只打印手工下载说明")
    args = ap.parse_args()

    TARGET_DIR.mkdir(parents=True, exist_ok=True)

    if args.manual:
        print("手工下载步骤：")
        print(f"  1. 浏览器打开 {URL}")
        print(f"  2. 把 ecdict-sqlite-28.zip 放到 {TARGET_DIR}")
        print("  3. 重新运行：python scripts/fetch_ecdict.py")
        return

    if DB_PATH.exists():
        print(f"已经准备好：{DB_PATH}")
        print("如果词本还没构建，运行：python scripts/build_wordbooks.py")
        return

    if not download(ZIP_PATH):
        print("\n下载失败。可以试试：")
        print("  - 打开代理后再运行")
        print("  - 手工下载（python scripts/fetch_ecdict.py --manual）")
        sys.exit(1)

    if not extract():
        sys.exit(1)

    print("\n下一步：python scripts/build_wordbooks.py")


if __name__ == "__main__":
    main()
