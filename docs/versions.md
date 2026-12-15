# 稳定版本记录

核对日期：2026-12-07（Asia/Shanghai）。npm 使用 `dist-tags.latest` 并排除预发布；Python 依赖按 PyPI 最新稳定发行固定。直接依赖都写入精确版本，完整解析结果分别锁定在 `pnpm-lock.yaml` 和 `services/backend/uv.lock`。

| 技术 | 版本 | 依据 |
| --- | --- | --- |
| Node.js | 26.14.0 | https://nodejs.org/en/blog/release/v26.14.0 |
| pnpm | 12.26.0 | https://registry.npmjs.org/pnpm/latest |
| Python | 3.15.2 | https://www.python.org/downloads/ |
| uv | 0.13.13 | https://pypi.org/pypi/uv/json |
| Next.js | 16.5.0 | https://registry.npmjs.org/next/latest |
| React / React DOM | 19.3.1 | https://registry.npmjs.org/react/latest |
| HeroUI React / Styles | 3.2.8 | https://heroui.com/en/docs/react/getting-started/quick-start |
| Tailwind CSS | 4.3.5 | https://registry.npmjs.org/tailwindcss/latest |
| TypeScript | 7.0.2 | https://registry.npmjs.org/typescript/latest |
| TanStack Query | 5.108.6 | https://registry.npmjs.org/@tanstack%2Freact-query/latest |
| Biome | 2.6.10 | https://registry.npmjs.org/@biomejs%2Fbiome/latest |
| FastAPI | 0.165.2 | https://pypi.org/pypi/fastapi/json |
| LangChain | 1.5.2 | https://pypi.org/pypi/langchain/json |
| LangGraph | 1.2.25 | https://pypi.org/pypi/langgraph/json |
| PostgreSQL | 19.0 | https://www.postgresql.org/support/versioning/ |
| Redis 服务端 | 8.12.1 | https://github.com/redis/redis/releases/tag/8.12.1 |

38 项直接依赖/工具的 registry 对比结果见 [dependency-versions.json](dependency-versions.json)。每项包含固定版本、查询到的最新版本、来源 URL 和匹配结果。Python Redis 客户端与 Redis 服务端采用各自版本编号。

2026-12-08 为消息虚拟列表新增 `@tanstack/react-virtual` **3.14.32**，通过 [npm 官方 latest](https://registry.npmjs.org/@tanstack/react-virtual/latest) 当日核对并精确锁定，声明支持 React 19；其 `@tanstack/virtual-core` 依赖为 3.19.17。该新增项不改变上方 2026-12-07 的历史依赖快照。

## 兼容性处理

- HeroUI v3 使用 React 19+、Tailwind 4 和 `@heroui/styles`；样式先导入 Tailwind，再导入 HeroUI。无需 v2 的 HeroUIProvider 和 Tailwind 插件配置。
- 当前 `eslint-config-next` 配套 TypeScript 解析器的 peer 范围不包含 TypeScript 7。保持最新 TypeScript，使用 Biome 检查 TS/TSX，另用 `tsc --noEmit` 验证类型。
- Node 27 的 alpha 标签不纳入稳定选择。Python 3.15.2 已通过当前依赖安装与后端测试验证。
- PostgreSQL 19 镜像使用 `/var/lib/postgresql` 持久化挂载点。
- 不使用 `latest` Docker 标签，避免重建时无意跨版本升级。

未来更新版本需要重新查询 registry、更新精确版本与锁文件，并重新运行 README 中的验证命令。本记录不会自动跟随远程版本变化。
