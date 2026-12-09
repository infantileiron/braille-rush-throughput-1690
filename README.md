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
python3 -m unittest
```

正常样例首条结果为 `VN-101`。异常样例命令报告结构化输入错误。

## 业务流程

- 08:45 为中文双面 30 页触读清样录入最迟出样时间。
- 08:50 初排采用预计出样与供方履约率，自动排除设备和当天页量不足。
- 08:55 值班员查看不同合同归属的备选名单，比较关闭多样性重排的结果。
- 09:10 为 PRF-11 承诺 VN-101 的 30 页，记录预计出样时间。
- 09:15 新单再次重排，已承诺页数实时扣减。
- 09:20 若稿号退回，按工单号释放承诺，再将名单交给触读组。
- 13:20 下午加急清样按上午生产记录估算出样时刻；同一段生产分段补录后仍应被视为同一段产能。

## HTTP 服务

设置三个不同的 CATALOG_*_TOKEN 后运行 `python3 -m app serve --seed`。使用 Docker 时，也可运行 `docker compose up --build`。默认绑定同机的 8000 端口。

可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。
