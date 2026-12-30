# Tidelex英语学习站（Tidelex）

> 当前版本：`v0.1.0-alpha.1`（首个公开测试版）

一个**本地优先、离线可用**的 Windows 桌面端英语学习工具（词库覆盖四六级、考研英语、高考、雅思、托福、GRE 等）。不靠付费会员的单词卡模式，
而是把「认得」练成「写得出、译得出」：客观判分 + FSRS 间隔重复 + 长难句 + 翻译批改，
可选接入本地模型或 API 网关，让 AI 做批改、讲解、出题、诊断与计划调整。

> **MIT 开源，不内置任何 API Key，不强制联网，不收集任何数据。**

## 功能

- **今日 / 练习**：到期复习 + 新词三连（认词 → 拼写 → 释义回忆），客观判分（编辑距离、词形变化、义项覆盖），FSRS 调度。
- **每日计划**：可手动制定每天新词/复习上限、可用时长与学习重点；也可按考试日期、剩余词量、到期量、最近正确率与每日可用分钟自动生成任务卡，支持签到反馈生成调整建议（确认后生效、可撤销）。
- **反馈驱动的计划调整**：填写今日状态/可用时间/备注，AI（或规则引擎）给出调整建议，展示前后对比与理由，**确认后生效、可一键撤销**，每日限次防止抖动。
- **错题本**：自动聚合错词、不熟词、漏义项、低分句；专项重练；AI 或规则生成 3 道同类题。
- **词库**：在线词本目录（四六级 / 考研 / 高考 / 雅思 / 托福 / GRE，一键下载并校验 SHA-256）；下载后进入本地词本并从在线列表移除，删除本地词本后重新出现下载入口；支持粘贴/上传 txt、csv、xlsx、json；或下载 ECDICT（MIT）本地构建；词本不随包分发。
- **长难句**：粘贴真题原文自动切句，或从翻译页存入单句，亦可一键加载内置示例句；支持难度分级、去重、收藏、编辑译文/笔记、批量补译文、结构讲解（无 AI 时给本地连接词/从句信号）。
- **翻译**：中英互译；AI 四维评分（忠实/通顺/语法/用词）与逐处错误；无 AI 时给规则参考分（标注仅作参考）。
- **朗读与听写**：默认 Windows 离线系统语音（SAPI，无需联网）；听写模式听音写词；拼写题不自动朗读避免泄露答案。
- **AI 助教**：常驻右侧第三栏（可作为网格列收起/展开，不遮挡页面），全局随当前页面更新上下文；支持「和 AI 聊聊计划」。
- **在线词本**：词库页「在线词本」内置四级/六级/考研/高考/雅思/托福/GRE 目录，一键下载（已锁定上游 commit，文件大小与 SHA-256 已核对）；下载后保存在本机，离线可用。
- **复盘**：今日作答/时长、14 天热力图、分题型正确率、翻译批改统计（AI 与规则分别给均分）、真题/套卷成绩与错因记录、瓶颈诊断、规则版/AI 版周报、Markdown 导出、JSON 备份与恢复。
- **设置**：本地模型 / 云端与 API 网关分栏管理、模板、模型读取与切换、角色分工（五个角色可各选端点与模型）、预算与用量、自定义 CA、日志、朗读、节奏、备份、内置使用教程。

## 下载与运行

### 方式一：直接安装（Windows 10/11 x64，推荐）

1. 从 Release 下载 `Tidelex-Setup-0.1.0-alpha.1-x64.exe` 并双击运行。
2. 安装到当前用户目录 `%LOCALAPPDATA%\Programs\Tidelex`，**不需要管理员权限**；会自动创建开始菜单与桌面快捷方式。
3. 卸载入口在 Windows「设置 → 应用」中；卸载时默认保留个人学习数据。
4. 首次启动为空词库：可在「词库」页的「在线词本」一键下载四级 / 六级 / 考研 / 高考 / 雅思 / 托福 / GRE 词本（联网，校验 SHA-256）；也可以「导入词表」或「下载 ECDICT 并构建词本（MIT）」（约 200MB）。
5. 未签名安装器/程序首次运行时 Windows 可能弹出 SmartScreen：点「更多信息 → 仍要运行」。
   程序仅监听 `127.0.0.1` 的随机端口，如防火墙弹窗可拒绝公网访问，不影响本机使用。
6. 数据保存在 `%LOCALAPPDATA%\Tidelex`（可用环境变量 `ET_HOME` 覆盖），升级、重装、卸载（默认）均不会丢失，换机时通过「设置 → 数据与备份」迁移。

> 便携 ZIP 为备选方案，适合无安装权限环境；请完整解压后再运行，不要只拷走 exe。

### 方式二：便携 ZIP（免安装）

1. 下载并解压 `Tidelex-Portable-0.1.0-alpha.1-x64.zip` 到任意文件夹。
2. 双击 `Tidelex\Tidelex.exe`。
3. 运行 `Tidelex\scripts\create_shortcut.ps1` 可生成桌面快捷方式（或手动右键 exe → 发送到 → 桌面快捷方式）。

每个 Release 同时提供 `SHA256SUMS.txt`，可在 PowerShell 中用 `Get-FileHash <文件> -Algorithm SHA256` 核对。

### 方式三：从源码运行

需要 Python 3.11+、Node.js 20+。

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
cd web && npm install && npm run build && cd ..
.venv/Scripts/python desktop_entry.py            # 桌面客户端（原生窗口）
.venv/Scripts/python app/desktop.py --no-window  # 仅本地服务（开发/调试）
```

开发前端（Vite 热更新）：

```bash
.venv/Scripts/python -m uvicorn app.main:app --reload --port 8765
cd web && npm run dev   # 代理 /api 到 8765
```

### 构建 Windows 客户端

```bash
.venv/Scripts/pip install -r requirements-dev.txt
.venv/Scripts/python scripts/build_desktop.py
# 产物：
#   dist/Tidelex/Tidelex.exe
#   dist/installer/Tidelex-Setup-<version>-x64.exe
#   dist/Tidelex-Portable-<version>-x64.zip
#   dist/SHA256SUMS.txt
```

`scripts/build_desktop.py` 会依次生成图标（从 `logo.png`）、构建前端、运行 PyInstaller（配置见 `Tidelex.spec`），再调用 Inno Setup 生成安装器并打包便携 ZIP。
生成安装器需要安装 [Inno Setup 6](https://jrsoftware.org/isdl.php)（或用 `ET_ISCC` 指向 `ISCC.exe`）；没有 Inno Setup 时可加 `--no-installer` 只生成 exe 与便携包。

## 首次启动与词库

- 仓库与安装包都**不包含**词本数据。
- 推荐方式：在「词库」页的「**在线词本**」中选择四级 / 六级 / 考研 / 高考 / 雅思 / 托福 / GRE，联网下载到本机（文件大小与 SHA-256 已在目录中核对，校验失败会中止）。
- 空词库时，「今日」页也会直接提供两个入口：
  1. **导入词表**：粘贴 `word|释义` 每行一个，或上传 txt / csv / xlsx / json（字段 `headword` + `trans`）。
  2. **下载 ECDICT 并构建词本（MIT）**：客户端内下载并校验 ECDICT 压缩包，生成本地词本（四级、六级、考研大纲 5500、英一/英二重点、熟词僻义），保存于本机数据目录，之后可离线使用。
- 在线词本数据来源 qwerty-learner（GPL-3.0），由用户主动下载，本软件不再分发；详见 `THIRD_PARTY_NOTICES.md`。
- 同名单词更新释义但保留学习进度。

## 接入 AI（可选）

不配置 AI 也能完整使用全部学习功能；配置后解锁 AI 批改、精讲、提示、出题、周报、助教对话与反馈分析。

### 本地模型（推荐，数据不出本机）

1. 启动 **LM Studio** 并加载模型、开启本地服务（默认 `http://127.0.0.1:1234/v1`），或 **llama.cpp server**（`http://127.0.0.1:8080/v1`）、**Ollama**（`http://127.0.0.1:11434/v1`）。
2. 「设置 → 本地模型」选择对应端点 → **读取模型** → 选择模型并保存。
3. 点 **测试全部** 确认在线；在「角色分工」中分配：批改、讲解、周报与诊断、对话助教、批量翻译。
4. 可点 **一键分配** 把全部角色指向当前端点；也可在角色行里填写「模型覆盖」为单个角色指定不同模型。

### 云端 / API 网关（OpenAI 兼容）

支持任意提供 `/v1/chat/completions` 与 `/v1/models` 的服务：One-API、New-API、LiteLLM、OpenRouter、各厂商官方接口或自建网关。

1. 「设置 → 云端 / API 网关」点模板或 **添加云端端点**。
2. 填写 Base URL（以 `/v1` 结尾）与 API Key；点 **读取模型**（失败可直接手填模型名）。
3. 点 **测试全部**：失败原因会区分 DNS 解析失败、证书错误、401 鉴权失败、429 限流、模型不存在、超时、连接被拒绝。
4. 分配角色后即可使用。
5. 可选设置每日 token 上限或估算费用上限，以及按模型填写的价格 JSON（每百万 token，标注为估算）。
6. 企业网关/自签证书可在「预算与用量」里填写自定义 CA 证书路径；程序会沿用系统代理环境变量。

### 安全与隐私

- **API Key 在 Windows 上使用 DPAPI 加密保存**，界面只显示掩码；日志、审计、备份中均不包含 Key，也不会通过 API 下发（非 Windows 源码运行仅做编码存储，界面会提示）。
- 首次启用云端或在 AI 助教里发送页面上下文前，会请求外发确认；拒绝后仅使用本地/规则模式。
- 预算用尽、401/429/超时/网络错误时，自动按「角色指定 → 本地 → 云端」或规则引擎降级，界面标注结果来源。
- 生产/桌面模式关闭 `/docs` 与 `/openapi.json`；所有 `/api` 请求需会话令牌（HttpOnly SameSite=Strict cookie），窗口通过一次性登录码换取会话，令牌不进入 URL 历史；外部网页无法读写本地 API。

## 没有 AI 时能做什么

- 客观判分、FSRS 调度、到期队列、新词三连。
- 智能每日计划（规则版）与反馈调整建议（确认/撤销流程同样可用）。
- 错题本与本地题库出题（基于词形变化/释义）。
- 学习卡分级提示（首字母、词缀、释义首字），不直接给答案。
- 离线听写与朗读（Windows SAPI；中文系统无英语语音时给出安装语言包指引）。
- 长难句本地连接词/从句提示、参考译文（仅句库已有内容，不伪造译文）。
- 翻译规则参考分（英译中术语覆盖 / 中译英词数与长度比例）。
- 规则版学习诊断与周报、Markdown 导出、备份恢复。

## 数据与目录

| 内容 | 位置 |
|---|---|
| 数据库（SQLite，含迁移版本） | `<数据目录>/english.db` |
| 词本 JSON | `<数据目录>/wordbooks/` |
| ECDICT 原始数据（仅构建词本时下载） | `<数据目录>/ecdict/` |
| 朗读缓存 | `<数据目录>/tts/` |
| 日志（按大小轮转，保留 3 份） | `<数据目录>/logs/app.log` |
| 自定义 CA 证书校验 | 设置页仅接受本地盘符绝对路径、.pem/.crt/.cer、≤1MB |
| WebView2 用户数据 | `<数据目录>/webview2/` |
| 单实例状态 | `<数据目录>/instance.json` |

- 开发态数据目录为项目根；打包态默认 `%LOCALAPPDATA%\Tidelex`，可用 `ET_HOME` 覆盖。
- 环境变量：`ET_HOME`（数据目录）、`ET_PORT`（固定端口，默认 0 自动选择）、`ET_NO_WINDOW=1`（只起服务不开窗）、`ET_SMOKE_TEST=1`（冒烟后退出）、`ET_NO_DIALOG=1`（不弹系统对话框）、`ET_EXAM_DATE=YYYY-MM-DD`（可选默认考试日期；留空不启用倒计时）。
- 测试使用临时数据库，不会触碰真实学习数据。运行：`.venv/Scripts/python -m pytest tests/ -q`。

## 项目结构

```
app/
  main.py                  FastAPI 入口、会话鉴权、SPA 托管
  api/routes.py            REST 端点
  core/
    config.py              路径（资源/数据分离）、默认设置、端点模板
    db.py                  SQLite 与 PRAGMA user_version 顺序迁移
    schema.sql             建表语句
    security.py            DPAPI KeyStore、会话令牌、脱敏
    scheduler.py           FSRS 与队列编排（到期/错题/听写）
    grading.py             拼写/回忆/翻译规则判分
    vocab.py               词本导入查询
    online_wordbooks.py    在线词本目录（固定上游 commit + SHA-256 校验）
    wordbook_builder.py    ECDICT 下载校验与本地词本构建
    sentences.py           切句/难度/练习/收藏/本地结构提示
    analytics.py           统计聚合
    diagnosis.py           规则诊断与报告
    plan_adjust.py         每日计划、反馈与计划调整（确认/撤销）
    mistakes.py            错题本
    backup.py              备份 v2 与兼容恢复
    ai/client.py           OpenAI 兼容客户端（超时/重试/SSE/计费）
    ai/router.py           角色路由、预算、降级、审计
    ai/prompts.py          提示词与结构化输出
    speech/tts.py          SAPI 离线优先 + 可选 edge-tts
web/src/
  App.tsx  api.ts  types.ts  lib.ts  copy.ts
  pages/   Today Plan Study Wordbank Mistakes Sentences Translate Review Settings Help Chat
  content/help.ts          内置离线使用教程
desktop_entry.py           PyInstaller/源码共用的桌面客户端入口
Tidelex.spec              PyInstaller 打包配置
scripts/
  build_desktop.py         一键构建（图标+前端+exe）
  create_shortcut.ps1      生成桌面快捷方式
  fetch_ecdict.py          单独下载 ECDICT（可选）
  build_wordbooks.py       单独构建旧版词本（开发用，依赖本地 ECDICT）
tests/                     单元/接口/安全/迁移/文案守卫测试
```

## 许可证

代码以 [MIT](LICENSE) 开源。第三方组件与数据许可详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
