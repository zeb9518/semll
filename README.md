# smell

[最新发布](https://github.com/zeb9518/semll/releases/latest) · [版本记录与发布步骤](CHANGELOG.md)

Telegram 多群财经情报项目。前端采用 Next.js + HeroUI，后端采用 FastAPI + LangChain + LangGraph。当前可通过本地页面登录 Telegram、选择多个群组或频道、启停监听并查看持久化原文。

界面提供「消息」「风向分析」「设置」三个顶部入口。「消息」分页展示采集原文，以 HeroUI Chip 显示股票/话题标签，长文可在 Modal 中阅读；「风向分析」是独立卡片页面，HeroUI 彩色标签区分利好、利空、中性、分歧与不确定；用量移到「设置 → 账号」；「设置」按 Telegram、AI、消息、账号分组，统一管理连接、监听、分析策略、多模型配置、用量、广告过滤和刷新间隔。组件采用原生 HeroUI 交互与黑白灰主题变量，操作图标采用项目已有的 Lucide。

## 当前完成的内容

- pnpm workspace、Python uv 项目、精确依赖版本和锁文件。
- 中文极简页面、Telegram API 凭据配置、手机号/验证码/两步验证登录及退出。
- 设置页统一管理 Telegram 与多模型配置；模型凭据保存在服务端，页面只显示是否已配置。普通与紧急分析可分别选择模型，账号用量按配置和密钥版本读取。
- 群组与频道列表、监听选择持久化、启停监听、原始消息按批加载与可配置的自动刷新。
- 本地规则识别疑似广告，在设置中开关过滤，消息页可单独查看疑似广告；保留原文，不调用模型。
- 每批 20 条，滚动到底自动加载更多，虚拟列表只渲染视野附近的行；长文限制预览并提供完整详情。
- FastAPI 健康检查、系统状态、原文与真实分析结果查询、SSE 状态/心跳端点。
- 实际编译运行的 LangGraph 工作流，节点内部使用 LangChain；默认离线演示，不调用模型。
- 单个 API 进程持有 Telethon 会话，Redis Streams 入队，Worker 幂等写入 PostgreSQL，错误数据进入死信队列。
- 独立 AI 分析模块：规则预筛选、重复复用、紧急优先及普通合批、历史消息手动补分析、分资产利好/利空判断、每日 Token 预算和站内通知。
- Docker Compose 开发基础设施与前后端镜像定义。

采集 Worker 只保存原文；独立分析 Worker 在启用自动分析后按规则和预算调用模型。未启用时不调用付费模型。定期综合报告、外部推送、完整语义事件聚合和 LangGraph 持久化检查点仍待开发。Telegram 账号登录已经接通，但应用本身没有多用户访问认证，仅供本机使用。离线演示结果不会混入真实分析结果。

## 版本

2026-12-07 查询官方 registry 的最新稳定版并精确锁定。核心版本为 Node.js 26.14.0、pnpm 12.26.0、Python 3.15.2、uv 0.13.13、Next.js 16.5.0、React 19.3.1、HeroUI 3.2.8、TypeScript 7.0.2、FastAPI 0.165.2、LangChain 1.5.2、LangGraph 1.2.25。

完整版本与核查来源见 [版本记录](docs/versions.md) 和 [机器可读依赖快照](docs/dependency-versions.json)。安装使用锁文件；后续升级应重新核对稳定版本并验证兼容性。

## 本地启动

先准备上面的 Node.js、pnpm 和 uv。Python 可由 uv 安装：

```bash
uv python install 3.15.2
pnpm install --frozen-lockfile
pnpm setup:api
cp .env.example .env
pnpm dev
```

在本次搭建的机器上，项目目录内已经准备了 Node.js/pnpm/uv 工具。若终端仍使用旧工具，可在项目根目录执行：

```bash
export PATH="$PWD/.tools/node/node_modules/.bin:$PWD/.tools/bootstrap/bin:$PATH"
pnpm dev
```

`.tools/` 是忽略提交的本机工具目录；其他机器按固定版本安装即可。`pnpm dev` 读取根 `.env`，同时启动前后端；Ctrl+C 停止这两个进程。

- 前端：http://127.0.0.1:3000
- API：http://127.0.0.1:8100/api/v1/health
- Swagger：http://127.0.0.1:8100/api/v1/docs

使用 8100 是为了避让本机已有的 8000 端口服务。单独运行可用 `pnpm dev:api` 和 `pnpm dev:web`；前端独立启动如需改代理地址，使用 `apps/web/.env.local` 设置 `API_BASE_URL`，默认是 `http://127.0.0.1:8100`。

## 基础设施与数据库

API 的离线预览无需数据库即可启动；消息源和原文功能需要数据库与队列：

```bash
pnpm infra:up
node scripts/backend.mjs run python -m smell.db
```

Compose 的 PostgreSQL 和 Redis 只绑定本机，分别使用 55432 和 56380。开发凭据见 `.env.example`；建表命令是显式的开发初始化，不是生产迁移系统。

```bash
# 停止服务，保留数据卷
pnpm infra:down
```

## AI 配置与工作流验证

打开 [账号设置](http://127.0.0.1:3000/settings?tab=account) 新增或编辑模型和接口配置；在 AI 设置中选择普通/紧急分析使用的配置。API Key 留在服务端私有文件中，读取设置不会返回密钥。保存配置本身不会连接模型服务、验证密钥或产生模型调用费用；页面显示“已配置”也不代表供应商已经验证通过。

同一接口地址下，密钥输入留空可保留已保存的密钥；修改接口地址时需要明确输入该地址对应的密钥，不会自动沿用旧密钥。后端另提供清除密钥接口，清除时会同时关闭真实分析。首次未保存页面配置时可以使用环境变量作为备用配置；一旦保存了页面配置，之后不会因留空或清除而重新启用环境变量中的旧密钥。

每个模型配置有独立启用状态，AI 设置中的自动分析开关控制消息调度。仅保存密钥不会开启调度；自动分析开启且选中的配置已启用时，新消息才进入模型调用流程。默认每日 30,000 个输入加输出 Token，20% 预留给紧急消息。

保存完整配置后，可点击「测试连接」检查模型与 API Key 是否可以调用。检测只使用服务端已保存的配置，未保存的编辑需先保存；它会显式发起一次极短模型请求，可能产生少量费用，不改变分析开关、不生成报告或分析记录。即使模型分析开关关闭，也可以单独检测连接。检测成功通过 Toast 显示模型与耗时；认证、权限、模型名称、限流/额度、超时及网络问题返回脱敏提示，不回显密钥或供应商原始错误。

启动 API 后，以下请求实际经过 LangGraph 清洗与路由、LangChain Runnable 和 Pydantic 结构化输出，但不会访问模型服务：

```bash
curl http://127.0.0.1:8100/api/v1/analysis/preview \
  -H 'Content-Type: application/json' \
  -d '{"text":"用于检查框架连接的测试消息。","source":"local-test","mode":"demo"}'
```

响应中 `mode=demo`、`model=null`、`persisted=false`，并明确说明没有分析原文内容。真实预览读取服务端保存的 AI 设置，要求启用真实分析并提供模型、密钥和所需接口地址。当前适配器使用 OpenAI-compatible chat/structured-output 接口；并不保证所有兼容服务支持同样的结构化输出能力。预览结果不保存为情报记录。

## 自动分析与紧急通知

在「设置 → AI」开启自动分析、设置日预算；在「风向分析」查看结果，在「设置 → 账号」查看当前模型配置/密钥版本的用量。紧急事件优先处理，普通消息等待约 10 分钟合批，低时效内容约 60 分钟。广告与无关消息跳过，相同内容及受支持格式变化的重复消息复用已有事件。启用只处理新到达的消息，不自动回填历史。

需要补分析已有消息时，在「风向分析」点击「手动分析」，选择最近 24 小时、7 天、30 天或全部历史。每次最多扫描 100 条原文、新增 10 个分析事件；可继续处理更早的消息。广告与无关内容在本地过滤，已关联或重复的消息复用原事件，重复点击不会重做已有分析。新事件立即进入普通队列，与自动分析共用日预算，保留 20% 紧急额度；预算不足时等待，不强行调用模型。历史补分析标注原文时间，不产生紧急通知。

分析会区分利好、利空、中性、分歧和不确定，并列出相关币种、美股或市场、传导理由和原文依据；来源均标为未独立核验。长文有限截断，原文仍完整保留。紧急通知只在站内展示，关闭页面后记录保留至下次查看，不发送外部消息。

请求前原子预留预算，失败不自动反复调用；用量缺失时保守估算。该预算覆盖本分析模块的自动分析、历史补分析及重试，不包含连接检测、旧预览或其他应用的消费。完整规则、skill、恢复策略和边界见 [AI 分析说明](docs/analysis.md)，多配置迁移与 Key 用量行为见 [多模型说明](docs/model-profiles.md)。

## Telegram 登录与采集

推荐使用下方完整 Docker 环境，然后打开 [设置 → Telegram](http://127.0.0.1:3000/settings?tab=telegram)：

1. 在 [my.telegram.org](https://my.telegram.org) 的 API development tools 创建应用，取得 API ID 和 API Hash。
2. 在 Telegram 设置标签填写凭据，再输入手机号、验证码，以及按需输入两步验证密码。
3. 选择已加入且有权限访问的群组或频道，开始监听。
4. 在 [消息](http://127.0.0.1:3000/feed) 查看之后收到的新文本消息。

凭据和 session 存在服务端私有文件或 Docker 命名卷中；验证码与两步验证密码不会保存到浏览器持久存储。当前单账号、单 API 进程持有会话，不自动加入群组、不发送群消息、不抓取历史记录。完整步骤和恢复边界见 [Telegram 接入说明](docs/telegram-setup.md)。

标签链接可以直接打开对应设置。切换标签不会退出 Telegram 或停止监听；未提交的密码、验证码等输入可能需要重新填写，返回后以服务端显示的登录步骤为准。

本地开发时，`pnpm dev` 启动 API（含 Telegram 监听）和前端；另开终端启动入库 Worker：

```bash
ENABLE_WORKER=true node scripts/backend.mjs run python -m smell.worker
```

原文 Worker 保存原文和本地规则分类，不运行演示分析或付费模型。独立分析 Worker 的本地启动命令是 `pnpm dev:analysis`。数据库提交后才 ACK；重复消息不会重复保存，编辑修订独立保留；无效入队数据转移到 `smell:messages:dead`。没有完整断线补采，服务中断期间的新消息不保证恢复。

### 消息广告过滤

在 [设置 → 消息](http://127.0.0.1:3000/settings?tab=messages) 管理「过滤广告」，默认开启；关闭后消息列表展示全部，也可通过消息页的「查看广告」单独阅读被规则标记的原文及原因。规则结合推广内容与引流动作识别疑似返佣推广、付费荐股群、营销联系方式等；单独的链接、股票名称或财经术语不会作为广告依据。分类不调用模型，不消耗模型 Token。

分类保存在独立数据表中，不删除或改写原始消息。显式执行 `python -m smell.db` 会创建缺失表并分批补齐已有消息的分类；新消息和编辑修订在入库时分类。规则存在漏判与误判，当前不支持图片广告识别或逐条人工纠正，疑似广告始终可以从页面找回查看。

### 消息阅读与刷新

消息设置同时保存刷新间隔，默认 20 秒，可设为 5–3600 秒的整数，0 表示手动刷新。停留在列表顶部时，新消息自动更新；向下阅读历史消息或打开详情时保持阅读位置，返回顶部且关闭详情后自动更新。标题下显示刷新间隔与上次成功刷新时间；失败不推进该时间。配置保存、登录、监听操作与请求错误统一通过底部 HeroUI Toast 反馈；重复的后台错误不会持续弹出，输入校验仍显示在字段旁。

每次请求最多 20 条，滚动到底自动加载下一批，失败可重试，到最后一条停止。使用 TanStack Virtual 渲染可见行，避免加载过的消息全部留在页面 DOM 中；已加载历史仍可以向上回看。手动刷新或在顶部自动更新会重新加载最新一批，后续按新游标连续获取，避免新旧批次之间漏掉消息。

`$NVDA`、`#比特币` 等文字标记以简洁标签显示，原文不变；列表只展示有限长度的预览，点击展开图标可在可滚动的详情弹窗查看全文。标签提取与预览截断都是本地显示逻辑，不代表 AI 摘要或证券识别结果。

旧命令行 collector 仍可用于独立集成调试，要求 `ENABLE_COLLECTOR=true`、环境变量凭据和 `TG_CHAT_IDS` 白名单。它不能与 API 共用同一 session；文件锁会阻止这种用法。

## Docker

本地前后端停止后，可构建完整容器环境：

```bash
docker compose --profile app up --build -d
docker compose --profile app ps
docker compose --profile app stop
```

镜像固定为 Node.js 26.14.0、Python 3.15.2、PostgreSQL 19.0、Redis 8.12.1。PostgreSQL 的持久化路径是 `/var/lib/postgresql`。Web 构建时 `API_BASE_URL` 固化为 `http://api:8000`；更换地址需要重建 Web 镜像。

`app` profile 会启动 API、Web、原文 Worker 和独立 `analysis-worker`，并先通过一次性 `migrate` 服务创建缺失的数据表。分析 Worker 只读挂载模型配置卷，按数据库中的开关与预算工作。已有表和数据不会删除；当前初始化不是完整的生产迁移系统。`telegram_session` 命名卷供 API 保存登录状态，`model_settings` 命名卷保存 AI 配置，重新构建容器会保留。`integration` profile 中旧 collector 供独立调试，不能同时占用 API 的 session。

旧单模型配置通过 `MODEL_SETTINGS_PATH` 指定，本地默认 `.data/model.credentials.json`，Docker 为 `/data/settings/model.credentials.json`。新多模型集合使用同目录的 `model-profiles.credentials.json`，首次自动无损迁移原配置。两类配置文件权限为 `0600`、父目录为 `0700`；包含模型密钥，不应提交或共享。

## 检查命令

```bash
pnpm typecheck
pnpm lint
pnpm build
pnpm check:api
pnpm test:api
docker compose config --quiet
```

最新 TypeScript 7 暂超出当前 Next.js ESLint 配套解析器的 peer 范围，因此使用最新稳定 Biome 进行代码检查，TypeScript 编译器负责类型检查。

## 目录

```text
smell/
├── apps/web/             # Next.js、HeroUI、TanStack Query
├── services/backend/    # FastAPI、LangChain、LangGraph、采集器、Worker
├── scripts/             # 本地启动与 Python 工具桥接
├── docs/                # 架构与版本依据
├── compose.yaml         # PostgreSQL、Redis、可选应用容器
├── pnpm-lock.yaml       # 前端依赖锁
└── .env.example         # 本地配置模板
```

具体接口和扩展边界见 [架构说明](docs/architecture.md)。

本次实际运行的检查和未验证范围见 [验证记录](docs/verification.md)。

### 历史数据清理

在「设置 → 数据清理」中选择保留最近 7 天或 15 天的数据（默认 15 天）。
自动清理默认关闭；开启后，API 服务每分钟检查一次，每次成功清理至少间隔 24 小时，
服务重启后会补执行到期任务。手动清理使用已保存的期限，并在页面确认后执行。

清理覆盖过期原始消息、广告分类、分析结果及其关联通知、过期用量明细。
近期收到的消息、近期创建或完成的分析、正在处理的分析及其关联消息会保留。
清理为数据库事务，失败会回滚；页面显示最近一次成功清理的时间及数量。
这是历史数据库数据清理，不是操作系统内存释放；PostgreSQL 会复用删除后空出的空间。
Redis 采集队列使用页面中的独立预览和清理入口。

已有环境需要执行 `node scripts/backend.mjs run python -m smell.db` 创建新增的
`retention_preferences` 表，再重启 API 和更新前端。默认配置不会自动删除历史。

清理页面支持按北京时间选择开始／结束日期（包含结束当天），日期范围只作用于手动清理，
且仍遵守已保存的 7／15 天保护期限。消息按发布时间、分析和用量记录按创建时间筛选；
关联通知随被删除的分析清理。操作前可预览消息、分析、通知和用量记录各自的数量，
修改范围或规则后必须重新预览。预览为只读快照，执行时重新核算，显示实际删除数量。
占用概览显示历史表及索引、数据库整体分配空间，以及 Linux 下当前 API 进程的驻留内存；
该内存指标不包含其他进程、PostgreSQL 或 Redis，不支持的平台显示不可用。


Redis 队列清理共用保留天数和手动日期范围，按 Stream ID 对应的入队时间筛选。
只有全部现存消费组都已读并确认（ACK）的历史记录可删除；待确认、未消费及死信记录保留。
分批 Lua 脚本在 Redis 内原子检查消费组水位和 pending 状态，并使用 Redis 8.2+ 的
`XDELEX ACKED` 再次保护消费者引用；采集消费组缺失时不删除，旧版本 Redis 不降级删除。
开启每日自动清理后，数据库和队列各自执行、各自记录结果；队列失败不阻止数据库清理。
队列内存通过 MEMORY USAGE 统计，Redis 总内存及 AOF 文件大小为整个实例的指标。
队列删除不会触发 AOF 重写或保证立即返还操作系统内存。分批清理可安全重试。
日期输入使用 HeroUI DatePicker / Calendar，提供中文日历、月份和年份选择及日期范围校验。
