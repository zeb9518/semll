# AI 分析 API

所有路径以 `/api/v1` 开头。ID 始终为十进制字符串，时间为带时区的 ISO 8601。
所有 POST 都要求 `X-Smell-Request: 1` 及允许的 Origin；错误使用
`{detail:{code,message}}`（字段验证错误有 `errors`），不会回显原始输入或供应商异常。
API 启动不建表；显式运行 `python -m smell.db` 创建新增表。

## 设置

`GET /settings/analysis` / `POST /settings/analysis`

POST 严格接受以下字段（profile ID 可省略，默认 null；screening_enabled 默认 false）：

```json
{"enabled":false,"daily_token_budget":30000,"notifications_enabled":true,"normal_profile_id":null,"urgent_profile_id":null,"screening_enabled":false,"screening_profile_id":null}
```

预算必须是 1000–1000000 整数，不接受 bool/浮点/字符串。normal_profile_id 为 null
使用默认配置；urgent_profile_id 为 null 跟随普通模型，否则显式选择紧急模型。
显式 ID 必须存在，启用分析时所选深度分析模型必须允许分析且配置完整。screening_enabled 开启时初筛模型也须可用；screening_profile_id 留空跟随普通深度分析模型。
GET 与 POST 返回上述字段及：

```json
{"timezone":"Asia/Shanghai","urgent_reserve_percent":20,"normal_interval_seconds":600,"low_interval_seconds":3600,"batch_size":5}
```

默认关闭自动分析。只有自动分析开启且 AI 配置允许模型分析时才发起请求。
每次由关闭变开启，持久化当时最大原文 ID，跳过之前历史/关闭期间积压。
关闭取消尚未发起的任务；已发送的请求仍记账并可能完成。
普通任务等 10 分钟，低影响等 60 分钟，最多 5 条合批；紧急单条独立并发，
不会等待正在执行的普通模型请求。全进程最多 2 个模型请求。

## 事件

`GET /analysis/events?cursor=<id>&limit=20&status=completed&urgency=urgent`

筛选均可省略，limit 为 1–100。按数据库 ID 降序；cursor 是上一页 next_cursor。
返回 `{items:Event[],total:number,next_cursor:string|null}`，total 不随 cursor 变化。

Event 字段：

- `id`: string
- `status`: pending / processing / completed / failed / budget_wait / cancelled
- `urgency`: urgent / normal / low
- `title`, `summary`: string
- `screening`: null 或 {event_id,priority:high|medium|low,escalate,uncertain,reason,profile_id,model_name,manual_override?}
- `result`: null 或下述结构化结果
- `input_truncated`: boolean
- `is_backfill`: boolean；旧的自动事件为 false，手动历史事件为 true，无数据库新增列
- `source_count`, `message_count`: number
- `created_at`: 入队时间；`published_at`: 原文发布时间
- `completed_at`, `error`: string 或 null

result：`title`, `summary`, `sentiment` (bullish/bearish/neutral/mixed/uncertain),
`importance` 与 `confidence` (0–100), `horizon` (short/medium/long/unknown),
`impacts: [{market:crypto|us_stock|market,symbol:string|null,name,sentiment,reason}]`,
`evidence:string[]`, `risks:string[]`, `source_status:"unverified"`,
`rule_version`, `skill_version`。

`GET /analysis/events/{id}` 返回 Event，加：

- `raw_text`: 代表原文，最多 20000 字符，仅详情返回
- `sources`: 最多 50 条 `{raw_message_id,chat_id,message_id,source,published_at}`
- `sources_has_more`: boolean；总关联数仍由 message_count 表示

`POST /analysis/events/{id}/retry`：无请求体，返回详情 Event。
仅 failed/cancelled/budget_wait、24 小时以内且两个开关已开启的任务可重试。
仍需重新预留预算。自动请求失败不会自动重试。

24 小时内精确/严格近重复复用同一事件，仅增加来源关联，无新请求/通知。
安全包装归一通过 canonical 指纹索引完成，数字/实体/否定变化不能合并。
消息超过 24 小时跳过；超过 2 小时的紧急原文降为普通，不作为即时危急消息通知。

## 手动分析已有消息

`POST /analysis/backfill`，请求体：

```json
{"hours":168,"cursor":null}
```

hours 可为 24 / 168 / 720 / null（全部历史），省略默认 168；按原文 published_at 筛选。
cursor 为正整数十进制字符串或 null，最大 9223372036854775807；不接受 JSON 数字以免
浏览器丢失精度。需开启自动分析并且普通所选模型配置完整、允许调用，不要求紧急模型或
分析进程在线。关闭/模型不可用返回 409。

返回：

```json
{"scanned":13,"queued":10,"duplicates":1,"already_linked":0,"filtered":2,"next_cursor":"6","has_more":true}
```

每次从最新原文 ID 向更早处理，最多扫描 100 条、最多新建 10 个事件。创建到 10 个事件
立即停下；next_cursor 是实际处理的最后 ID，仍有更早内容时 has_more 为 true。
scanned = queued + duplicates + already_linked + filtered。filtered 包含广告和不相关消息。
完成时 next_cursor 为 null。每次点击仅安排一批，前端不自动循环补全部历史。

该接口只操作自动流程已扫描的水位以前（含启用前历史）的原文，不抢走尚待自动分类的
新消息。自动 watermark 和原始消息表不变。所有新事件为普通通道、立即到期排队，标记
“手动历史补分析”；不产生紧急提醒。历史消息不受原文 24 小时年龄限制，但新队列事件
仍有 24 小时有效期。模型输入包含原文发布时间和当前分析时间，旧消息不能当即时新闻。

已关联原文直接跳过；所有历史中同指纹事件都会复用，包括失败/取消事件，不隐式重试。
重复/并发点击不会为同一原文或事件重复调用模型；同一 cursor 重发可能继续安排后续
尚未关联的新事件，不提供整次 HTTP 请求结果缓存。前端应阻止请求进行时重复点击。
自动近 24 小时去重另外要求代表原文也在 24 小时内，旧手动事件不会吞掉今天同文新线索。

API 不调用模型、不预支额度。独立 worker 依旧使用普通通道、最多 5 条模型合批和共享
日预算；普通任务不能使用最后 20% 紧急预留。预算不足会进入 budget_wait，不返回预算类
HTTP 错误。queued 只表示已排队，不表示模型分析已完成。

## 今日用量

`GET /analysis/usage?profile_id=<id>&credential_version=<opaque>`

返回：`day` (YYYY-MM-DD), `timezone:"Asia/Shanghai"`,
`budget_tokens`, `urgent_reserve_tokens`, `consumed_tokens`, `reserved_tokens`,
`total_accounted_tokens`, `remaining_tokens`, `regular_remaining_tokens`,
`calls_completed`, `calls_failed`, `input_tokens`, `output_tokens`,
`estimated_tokens`, `duplicate_messages`, `skipped_messages`，以及
`profile_id`, `credential_version`（筛选回显，未传为 null）、
`global_consumed_tokens`, `global_reserved_tokens`。

profile/version 筛选仅影响 consumed/reserved/input/output/estimated 与 calls 统计；
budget/urgent_reserve/total_accounted/remaining/regular_remaining/global 字段始终是全部
配置和历史 Key 版本的共享日预算。换 Key、删配置不会清空历史账本或恢复全局额度。
duplicate/skipped 是全局消息处理统计，不按 profile 分组。

数字均为 number。input/output 仅累计供应商已知 usage；失败或未知 usage 按预约保守计入
estimated_tokens。consumed 包含保守记账，不等于已知 input+output。
事务内预留输入上界+输出上限，常规不能动用总预算最后 20%，紧急也不能超过总预算。
处理中崩溃会在重启时标失败并消耗预约额度，需手动重试，避免自动重复收费。
此用量仅覆盖独立分析调度与手动重试，不包含连接检测 ping 和旧的分析预览接口。

## 状态

`GET /analysis/status` 返回：

```json
{"enabled":false,"model_ready":false,"worker_state":"offline","worker_last_seen_at":null,"queue":{"pending":0,"processing":0,"budget_wait":0,"failed":0},"message":"自动分析尚未开启。"}
```

worker_state 为 running/offline；超过 20 秒无心跳视为 offline。message 可为 null。
另有 `normal_model_ready`, `urgent_model_ready` 两个 boolean；model_ready 表示二者均就绪。

## 站内通知

`GET /analysis/notifications?after_id=0&limit=50&unread_only=false`

返回 `{items:[{id,event_id,title,message,created_at,read_at}],next_cursor,unread_count}`。
按 ID 升序，after_id 严格大于。每轮以已见最大 ID 继续；next_cursor 非空表示有更多页。
初次加载只恢复历史，不必弹出历史提醒。未读状态以 read_at 为准，游标不代表已读。

`POST /analysis/notifications/{id}/read` 返回 `{id,read_at}`，可重复调用。

非历史补分析结果 importance >= 70 时通知；紧急任务预算不足/配置不可用/失败也可通知。每事件最多一条。
失败后重试成功，更新原通知内容，保持 ID/已读状态，不重复弹出。
仅站内通知，不发送 Telegram、不触发系统浏览器通知权限。

## 初筛阶段与用量

开启初筛后，普通/紧急通道各自依次初筛、深度分析。未通过初筛的事件为 cancelled；
高优先级或规则紧急事件保留升级机会。初筛失败为 failed，支持显式重试，不静默放行。
`GET /analysis/usage` 新增 `screening_calls`、`analysis_calls`、`screening_tokens`，
与其他调用指标使用相同账号/密钥版本筛选；两阶段占用同一预算。
`GET /analysis/status` 在启用初筛时额外返回 `screening_model_ready`。
