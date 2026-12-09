import math


def _summary(vendor):
    value = vendor.get("production")
    return value if isinstance(value, dict) else None


def estimate(vendor):
    summary = _summary(vendor)
    if summary:
        count = summary.get("rate_count", 0)
        total = summary.get("rate_sum", 0.0)
        if count > 0:
            return round(total / count, 6)
        pages = summary.get("pages", 0)
        minutes = summary.get("minutes", 0)
        if minutes > 0:
            return round(60.0 * pages / minutes, 6)
    return vendor["pages_per_hour"]


def record(vendor, run_id, pages, minutes):
    summary = dict(_summary(vendor) or {
        "pages": 0, "minutes": 0, "runs": 0, "rate_sum": 0.0, "rate_count": 0,
    })
    rate = 60.0 * pages / minutes
    summary["pages"] = summary.get("pages", 0) + pages
    summary["minutes"] = summary.get("minutes", 0) + minutes
    summary["runs"] = summary.get("runs", 0) + 1
    summary["rate_sum"] = round(summary.get("rate_sum", 0.0) + rate, 6)
    summary["rate_count"] = summary.get("rate_count", 0) + 1
    summary["last_run"] = run_id
    return summary
