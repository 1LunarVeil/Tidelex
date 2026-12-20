# Third-Party Notices

本项目以 MIT 许可开源（见 [LICENSE](LICENSE)）。以下为运行时依赖、构建工具、前端依赖与数据来源的许可说明。
本仓库不包含、发行包也不内置任何第三方词本数据或 API Key。在线词本由用户主动从上游仓库下载到本机。

## 运行期 Python 依赖

| 组件 | 用途 | 许可 |
|---|---|---|
| FastAPI | HTTP API 框架 | MIT |
| Starlette | ASGI 工具集 | BSD-3-Clause |
| Uvicorn | ASGI 服务器（含 httptools / websockets / watchfiles / PyYAML） | BSD-3-Clause（httptools MIT、websockets BSD-3-Clause、watchfiles MIT、PyYAML MIT） |
| pydantic / pydantic-core / annotated-types / typing-inspection | 数据校验 | MIT |
| annotated-doc | FastAPI 依赖 | MIT |
| anyio / idna / typing_extensions | 异步与类型兼容依赖 | MIT / BSD-3-Clause / PSF-2.0 |
| opentelemetry-api | FastAPI 追踪接口依赖 | Apache-2.0 |
| click / h11 / colorama | Uvicorn 依赖 | BSD-3-Clause / MIT / BSD-3-Clause |
| python-multipart | 表单与上传解析 | Apache-2.0 |
| pywebview | 原生桌面窗口（WebView2 / EdgeChromium） | BSD-3-Clause |
| pythonnet / clr-loader / cffi / pycparser | pywebview 在 Windows 上的 .NET 互操作 | MIT / MIT / MIT-0 / BSD-3-Clause |
| proxy_tools / bottle | pywebview 内置轻量 HTTP 服务依赖 | MIT |
| fsrs (py-fsrs) | 间隔重复调度 | MIT |
| openpyxl / et-xmlfile | 读取 xlsx 词表 | MIT |
| httpx / httpcore / certifi | 测试客户端依赖（不进入 exe） | BSD-3-Clause / BSD-3-Clause / MPL-2.0 |

## 构建与开发工具

| 组件 | 用途 | 许可 |
|---|---|---|
| PyInstaller | 打包工具（仅构建期使用） | GPL-2.0-or-later with bootloader exception（其 bootloader 例外允许分发打包产物） |
| pyinstaller-hooks-contrib | PyInstaller 钩子 | Apache-2.0 / GPL-2.0 |
| altgraph / pefile / pywin32-ctypes / setuptools | PyInstaller 构建依赖 | MIT / MIT / BSD-3-Clause / MIT |
| packaging | 构建依赖 | Apache-2.0 OR BSD-2-Clause |
| Pillow | 构建期由 logo.png 生成 ico | MIT-CMU（HPND） |
| Inno Setup | 构建期生成 Windows 安装器（不随源码分发） | Inno Setup License（允许免费分发安装器产物） |
| Inno Setup ChineseSimplified 翻译 | 安装器简体中文界面 | 随 Inno Setup 翻译项目分发，见 `scripts/installer/ChineseSimplified.isl` 文件头 |
| pytest / pluggy / iniconfig / Pygments | 测试工具（不进入 exe） | MIT / MIT / MIT / BSD-2-Clause |

### 前端（打包进 web/dist）

| 组件 | 许可 |
|---|---|
| React / ReactDOM / scheduler | MIT |
| Vite / @vitejs/plugin-react | MIT |
| TypeScript | Apache-2.0 |
| @types/react / @types/react-dom | MIT |

`edge-tts` 为可选在线朗读依赖（LGPL-3.0-only AND MIT）。**首版 exe 不打包 edge-tts**；
如需使用，请自行安装并遵守其许可证，且该引擎需要联网。

## 数据来源

| 数据 | 许可 | 说明 |
|---|---|---|
| [ECDICT](https://github.com/skywind3000/ECDICT) | MIT | 词典数据（音标、释义、词性、词频、词形变化）。客户端可在用户主动操作下下载并据此构建词本，数据保存在用户本机。 |

[qwerty-learner](https://github.com/Kaiyiwing/qwerty-learner)（GPL-3.0）：客户端「在线词本」目录提供
固定链接（锁定上游 commit 并校验 SHA-256），由用户主动下载到本机；**本仓库与发行包均不包含、不再分发**
其词表文件与派生词本产物。
