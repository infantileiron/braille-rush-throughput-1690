# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| POST | /v1/details/load | 1–2000 条明细 `{details:[{id,sort_key,...}]}`，按 id  upsert |
| POST | /v1/details/reorder | `{key:"sort_key"|"id", descending:false}`，建立排序索引并返回行数 |
| GET | /v1/details/read | key、descending、offset、limit，返回重排后的一页明细 |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |

`/v1/operate` 支持的业务命令见 `/v1/profile` 的 `operations`：`record_production_run`
（单批补录，payload 含 `id`、`run_id`、`pages`、`minutes`，可选 `segment_id`；同一
`run_id` 同内容重放只计一次）、`backfill_production_segment`（整段多批一次提交，
payload 含 `id`、`segment_id`、`batches:[{run_id,pages,minutes}]`，整段原子生效）、
`commit_proof`、`release_proof`、`record_delivery_metric`。

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。
