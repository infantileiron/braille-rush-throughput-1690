import math

from . import throughput


LANGUAGES = {"zh", "en"}


def integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")
    return value


def minute_for(query, context, default=0):
    inherited = context.get("minute")
    minute = query.get("minute", inherited if inherited is not None else default)
    return integer(minute, 0, 1439, "minute")


def numeric(value, low, high, name):
    if type(value) not in (float, int) or not low <= value <= high or not math.isfinite(value):
        raise ValueError(f"{name} outside the supported range")
    return value


def requirements(query, context):
    language, duplex = query.get("language"), query.get("duplex")
    if language not in LANGUAGES or type(duplex) is not bool:
        raise ValueError("language must be zh or en; duplex must be boolean")
    pages = integer(query.get("pages"), 1, 500, "pages")
    now = minute_for(query, context)
    deadline = integer(query.get("deadline"), now + 1, 1440, "deadline")
    return language, duplex, pages, now, deadline


def settings(policy):
    return {
        "time_weight": numeric(policy.get("time_weight"), .001, 10, "time_weight"),
        "on_time_weight": numeric(policy.get("on_time_weight"), 0, 1000, "on_time_weight"),
        "repeat_contract_penalty": numeric(policy.get("repeat_contract_penalty"), 0, 1000, "repeat_contract_penalty"),
        "setup_minutes": integer(policy.get("setup_minutes"), 0, 180, "setup_minutes"),
    }


def forecast(vendor, requirement, config):
    language, duplex, pages, now, deadline = requirement
    remaining = vendor["daily_pages"] - sum(job["pages"] for job in vendor["commitments"])
    if language not in vendor["languages"] or (duplex and not vendor["duplex"]) or pages > remaining:
        return None
    start = max([now, vendor["ready_minute"], *(job["ready"] for job in vendor["commitments"])])
    speed = throughput.estimate(vendor)
    ready = start + config["setup_minutes"] + math.ceil(60 * pages / speed)
    if ready > deadline:
        return None
    cost = (ready - now) * config["time_weight"] + (1 - vendor["on_time_ratio"]) * config["on_time_weight"]
    return {"id": vendor["id"], "contract": vendor["contract"], "start": start, "ready": ready, "capacity_pages": remaining,
            "pages_requested": pages, "on_time_ratio": vendor["on_time_ratio"],
            "pages_per_hour": speed, "base_cost": round(cost, 6)}
