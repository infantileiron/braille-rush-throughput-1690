from collections import Counter

from .capacity import forecast, integer, requirements, settings


def evaluate(query, records, policy, context):
    request = requirements(query, context)
    config = settings(policy)
    limit = integer(query.get("limit", 5), 1, 20, "limit")
    remaining = []
    for vendor in records:
        option = forecast(vendor, request, config)
        if option is not None:
            remaining.append(option)
    eligible = len(remaining)
    seen = Counter()
    ranked = []
    while remaining and len(ranked) < limit:
        selected = min(remaining, key=lambda item: (
            item["base_cost"] + config["repeat_contract_penalty"] * seen[item["contract"]],
            item["ready"],
            item["id"],
        ))
        remaining.remove(selected)
        penalty = config["repeat_contract_penalty"] * seen[selected["contract"]]
        ranked.append({**selected, "same_contract_penalty": penalty,
                       "rank_cost": round(selected["base_cost"] + penalty, 6)})
        seen[selected["contract"]] += 1
    return {"items": ranked, "metadata": {"eligible": eligible, "distinct_contracts": len(seen)}}
