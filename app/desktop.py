"""开发态桌面入口（兼容旧命令 `python app/desktop.py`）。

桌面客户端的真正入口是根目录 `desktop_entry.py`（PyInstaller 也打包它）。
这里直接把参数转交过去，保持旧用法可用。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> None:
    from desktop_entry import run_desktop

    raise SystemExit(run_desktop(sys.argv[1:]))


if __name__ == "__main__":
    main()
