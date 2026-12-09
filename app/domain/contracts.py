PROFILE = {
    "title": "点阅制版·盲文清样承印商推荐",
    "summary": "七人无障碍出版工作室需把多版本清样在截止前交师傅触读。承印商分别具备中文、英文及双面码点设备，历史履约和班日产能随合同变化，需要给打样员备选名单与可锁定产量。",
    "direction": "履约特征重排、合同多样性与产能承诺",
    "object": "盲文触读清样承印工单",
    "outcome": "含承印商、合同来源、最早出样和已锁定页数的交版单",
    "workflow": [
        "08:45 为中文双面 30 页触读清样录入最迟出样时间。",
        "08:50 初排采用预计出样与供方履约率，自动排除设备和当天页量不足。",
        "08:55 值班员查看不同合同归属的备选名单，比较关闭多样性重排的结果。",
        "09:10 为 PRF-11 承诺 VN-101 的 30 页，记录预计出样时间。",
        "09:15 新单再次重排，已承诺页数实时扣减。",
        "09:20 若稿号退回，按工单号释放承诺，再将名单交给触读组。",
    ],
}


def vendor(identity, contract, languages, duplex, ready, pages, speed, quality, jobs=()):
    return {"id": identity, "contract": contract, "languages": list(languages), "duplex": duplex,
            "ready_minute": ready, "daily_pages": pages, "pages_per_hour": speed,
            "on_time_ratio": quality, "commitments": list(jobs)}


RECORDS = [
    vendor("VN-101", "consortium-a", ["zh", "en"], True, 545, 80, 120, .97),
    vendor("VN-102", "consortium-a", ["zh"], True, 548, 85, 120, .96),
    vendor("VN-201", "independent-b", ["zh", "en"], True, 565, 75, 120, .94),
    vendor("VN-301", "independent-c", ["en"], True, 540, 80, 120, .94),
    vendor("VN-401", "independent-d", ["zh"], False, 542, 100, 120, .98),
]
POLICY = {"time_weight": 1, "on_time_weight": 25, "repeat_contract_penalty": 35, "setup_minutes": 12}
OTHER_POLICY = {**POLICY, "repeat_contract_penalty": 0}
QUERY = {"text": "触读清样", "language": "zh", "duplex": True, "pages": 30,
         "minute": 540, "deadline": 675}
DEMOS = [
    (QUERY, "VN-101"),
    ({**QUERY, "language": "en", "deadline": 570}, "VN-301"),
    ({**QUERY, "pages": 120}, None),
    ({**QUERY, "deadline": 558}, None),
]
COMMANDS = {
    "record_production_run": "补录一段已完成生产的页数和实际用时，用于重排下午的预计出样；同一 run_id 重试只计一次。",
    "backfill_production_segment": "把同一段生产拆成的多批明细一次性整段补录，按总页数/总用时池化估算，拆批与顺序不改变名单和出样。",
    "record_production_segment": "backfill_production_segment 的别名。",
    "commit_proof": "为指定承印商锁定实际页数，按已有排队重算出样。",
    "release_proof": "释放本班可撤销工单，保留其他承诺排队顺位。",
    "record_delivery_metric": "从整批复盘汇总更新承印商的履约比例。",
}
