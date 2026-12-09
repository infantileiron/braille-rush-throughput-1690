# 点阅制版·盲文清样承印商推荐

七人无障碍出版工作室需把多版本清样在截止前交师傅触读。承印商分别具备中文、英文及双面码点设备，历史履约和班日产能随合同变化，需要给打样员备选名单与可锁定产量。

## 本地运行

运行环境为 Python 3.11.2。只使用标准库，SQLite 以 WAL 模式保存状态。

```sh
python3 -m app seed
python3 -m app demo
python3 -m app deltas --limit 4
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app operate examples/production-run.json --key sample-production
python3 -m app operate examples/production-segment.json --key sample-segment
python3 -m app details bench --rows 200000
python3 -m unittest
```

正常样例首条结果为 `VN-101`。异常样例命令报告结构化输入错误。

## 下午加急与同段补录

13:20 的 72 页中文双面加急清样最迟 14:20（minute 800→860）交触读组。上午同一段
240 页 / 120 分钟（池化速率 120 页/小时）的生产记录无论整段一条补录，还是拆成任意
两批（如 1/2 分钟与 239/118 分钟）或更多批次、按任意顺序补录，`record_production_run`
与 `backfill_production_segment` 都按各批 `pages/minutes` 的**总量池化**估算速率，
因此重排给出的承印商名单、排序代价和预计出样时刻完全一致（VN-101 均为 14:08 出样）。
下午加急查询样例见 `examples/afternoon-rush.json`（13:20 录入、14:20 截止）。

- 批次以稳定的 `run_id` 幂等：同一批重试只计一次页数/用时；同一 `run_id` 换内容会被拒绝。
- 整段多批在同一领域折叠、同一 SQLite 事务内提交并发布一个新 generation；补录与名单
  回读并发时，回读只能看到完整的旧发布或完整的新发布，不会混入半批。
- 名单回读始终取已发布快照（带 checksum）；已交给触读组的 generation 保持原样，后续
  补录与承诺只产生新 generation。
- 二十万笔明细的重排回读由 `app/details.py` 承担：排序下推 SQLite 索引，流式 `fetchmany`
  回读，`python3 -m app details bench --rows 200000` 在本机约 2 秒、峰值 RSS 约 26 MiB
  （验收线 5 秒 / 32 MiB）。可用 `details load|reorder|read|export` 操作，HTTP 对应
  `/v1/details/load`、`/v1/details/reorder`、`GET /v1/details/read`。

## 业务流程

- 08:45 为中文双面 30 页触读清样录入最迟出样时间。
- 08:50 初排采用预计出样与供方履约率，自动排除设备和当天页量不足。
- 08:55 值班员查看不同合同归属的备选名单，比较关闭多样性重排的结果。
- 09:10 为 PRF-11 承诺 VN-101 的 30 页，记录预计出样时间。
- 09:15 新单再次重排，已承诺页数实时扣减。
- 09:20 若稿号退回，按工单号释放承诺，再将名单交给触读组。
- 13:20 下午加急清样按上午生产记录估算出样时刻；同一段生产分段补录后按总量池化视为同一段产能，拆批与顺序不改变名单和出样，批次重试不重复计页。

## HTTP 服务

设置三个不同的 CATALOG_*_TOKEN 后运行 `python3 -m app serve --seed`。使用 Docker 时，也可运行 `docker compose up --build`。默认绑定同机的 8000 端口。

可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。
