# Smell 版本记录

使用 `v主版本.次版本.修订号` 标签。修复递增修订号，兼容的新功能递增次版本，不兼容变更递增主版本。已发布标签保持不变。

发布前同步根目录和前端 package.json、后端 pyproject.toml 与 FastAPI 版本，更新 uv.lock。在下方最前面添加以 `## vX.Y.Z` 开头的发布说明，写明功能、修复和升级步骤。测试通过并推送 main 后，在对应提交上执行 `git tag -a vX.Y.Z -m "Smell vX.Y.Z"` 和 `git push origin vX.Y.Z`。GitHub Actions 校验版本并发布对应章节。普通提交不会发版。

## v0.1.0

首次发布，支持从 Telegram 多个群组和频道采集财经消息，并在本地查看原文和分析结果。

- 本地过滤广告和重复转发，合并短时间内同主题的报道。
- 可单独配置初筛和深度分析模型，按资产展示影响方向、原文证据、风险与置信度。
- 分阶段记录 Token 用量，共用每日预算。重要度达到 70 分时发送站内结果提醒。

### 安装与升级

按仓库 README 配置环境并启动 PostgreSQL 和 Redis。运行 `node scripts/backend.mjs run python -m smell.db` 初始化或升级数据库，再启动 API、前端及分析 Worker。模型初筛默认关闭，可在「设置 → AI」开启。
