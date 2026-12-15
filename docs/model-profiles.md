# 多模型配置与账号用量

在「设置 → 账号」保存多个配置，每项包含名称、模型 ID、兼容 OpenAI 的接口地址、API Key 和启用状态。最多 20 项。普通分析和紧急分析分别在「设置 → AI」选择模型，紧急模型留空时跟随普通模型；普通模型留空时使用配置列表首项。禁用或删除所选模型不会静默切换到其他供应商。

首次升级由 API 进程把旧单模型配置复制为「默认模型」（ID `legacy`），保留原密钥，不需要重新输入。新配置文件位于原 `MODEL_SETTINGS_PATH` 所在目录下的 `model-profiles.credentials.json`。目录 `0700`、文件 `0600`，原子替换；列表读取只返回密钥是否存在的标记。分析进程只读挂载此目录。

保存时留空 Key 表示保留当前密钥；换接口地址必须重新输入对应的 Key，避免误发旧密钥。同一个配置下，仅改名称、模型 ID、启用开关或重复保存相同 Key，不改变密钥版本。实际 Key 或有效接口地址变化时生成新的不透明 `credential_version`，它不是 Key 的片段或散列，不会泄露原值。

「账号」中的用量是本项目当前配置与当前 Key 版本的分析用量。切换配置或换 Key 会重新请求对应记录；旧记录继续保存在服务端，不混入新 Key 的当前计数。所有配置和所有版本共同受每天 30,000 Token 的总预算限制，切换模型或 Key 不能重置预算。已有成功结果仍复用，不因换模型自动重跑历史消息。

这不是供应商账户的余额查询，不表示 OpenAI 组织剩余额度，也不包含其他应用、连接测试或旧预览调用。供应商余额以其账单页面为准。

## 接口

路径前缀 `/api/v1/settings/models`。所有写操作要求 `X-Smell-Request: 1` 和允许的 Origin。

| 接口 | 行为 |
| --- | --- |
| `GET /settings/models` | `{items: Profile[], default_profile_id: string|null}` |
| `POST /settings/models` | 创建配置，返回 Profile |
| `POST /settings/models/{id}` | 更新配置，返回 Profile |
| `POST /settings/models/{id}/ping` | 无请求体，使用该配置的已保存密钥执行一次短检测 |
| `POST /settings/models/{id}/delete` | 无请求体，删除配置，返回 `{deleted:true}` |

创建及更新请求：`{name,model_name,base_url,enabled,api_key?}`。Profile 返回：`id`、`name`、`model_name`、`base_url`、`enabled`、`configured`、`api_key_configured`、`credential_version`。API Key 永不返回。

检测使用已有的超时、短输出、错误脱敏和并发保护；不同模型的检测共用一把锁。保存不会执行检测。正在自动分析中被选择的模型不能直接删除，需要先切换选择或关闭自动分析；已经在途的调用仍按发出时的配置和密钥版本记账。请求预留后、尚未发出时如果配置发生变化，则取消本次调用，不收费、不误记版本。

用量查询：`GET /api/v1/analysis/usage?profile_id=...&credential_version=...`。筛选影响账号消耗和调用统计；共享预算字段仍来自全部配置的总账。完整字段见 [分析 API](analysis-api.md)。

早期 `/settings/ai` 单模型及 `/analysis/preview` 接口保留为兼容诊断接口，使用旧配置文件；新界面和自动分析使用本页的多模型接口。修改旧配置不会覆盖已迁移的多模型集合。
