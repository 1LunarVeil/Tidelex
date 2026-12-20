# Contributing

欢迎提交 Issue / PR。提交前请确认：

## 开发环境

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt -r requirements-dev.txt
cd web && npm install && npm run build && cd ..
.venv/Scripts/python -m pytest tests/ -q
```

## 约定

- **不提交个人数据**：`data/`、词本产物、ECDICT 数据、数据库、日志、`.venv`、`node_modules`、`dist/`、`build/` 均已被 `.gitignore` 忽略。
- **不提交任何 API Key 或密文**；测试与示例中只使用占位值。
- **不把个人化说明写进界面**：面向用户的产品文案统一放 `web/src/copy.ts` 或页面内简短标签；`tests/test_features.py::TestCopyGuard` 会扫描禁用词。
- **AI 结果必须可降级**：所有 AI 调用经 `app.core.ai.router.ask`，失败返回 `None` 由上层走规则兜底，不因端点离线而报错卡住。
- **数据库变更**：在 `app/core/schema.sql` 更新最新结构，同时在 `app/core/db.py` 增加迁移（递增 `SCHEMA_VERSION` 与 `_set_user_version` 分支），保证旧库/旧备份可升级。
- **新增接口**：同步 `web/src/api.ts` 与 `web/src/types.ts`，并为规则降级路径写测试。
- **Windows 打包**：修改打包相关文件后运行 `scripts/build_desktop.py`，并用 `ET_HOME=<临时目录> ET_NO_WINDOW=1 ET_SMOKE_TEST=1 dist/Tidelex/Tidelex.exe` 做冒烟。

## 测试

```bash
.venv/Scripts/python -m pytest tests/ -q
```

覆盖：判分规则、队列调度、句子切分、TTS、会话鉴权、DPAPI 抽象与脱敏、迁移与旧备份恢复、
计划调整（确认/撤销/限额/规则分支）、AI 降级与预算、错题本、禁用词扫描等。

## 提交 PR

1. 说明改动目的与用户可见影响；
2. 附上测试运行结果；
3. 界面改动请附截图或录屏描述。
