import re

from .capacity import minute_for, forecast, integer, requirements, settings
from . import throughput


TICKET = re.compile(r"[A-Z0-9-]{3,40}")


def _vendor(records, identity):
    row = next((vendor for vendor in records if vendor["id"] == identity), None)
    if row is None:
        raise ValueError("unknown proof vendor")
    return row


def apply(command, payload, records, policy, context):
    config = settings(policy)
    if command == "record_production_run":
        vendor = _vendor(records, payload.get("id"))
        run_id = payload.get("run_id")
        if not isinstance(run_id, str) or not TICKET.fullmatch(run_id):
            raise ValueError("invalid production run id")
        pages = integer(payload.get("pages"), 1, 2000, "pages")
        minutes = integer(payload.get("minutes"), 1, 1440, "minutes")
        summary = throughput.record(vendor, run_id, pages, minutes)
        updated = {**vendor, "production": summary}
        return {"changes": [updated],
                "response": {"id": vendor["id"], "run_id": run_id, "pages": pages,
                             "minutes": minutes, "pages_per_hour": throughput.estimate(updated)}}
    if command == "record_delivery_metric":
        vendor = _vendor(records, payload.get("id"))
        sample = integer(payload.get("sample_size"), 10, 10000, "sample_size")
        ontime = integer(payload.get("on_time_count"), 0, sample, "on_time_count")
        ratio = round(ontime / sample, 6)
        return {"changes": [{**vendor, "on_time_ratio": ratio}],
                "response": {"id": vendor["id"], "on_time_ratio": ratio, "sample_size": sample}}
    if command not in ("commit_proof", "release_proof"):
        raise ValueError("unknown proof command")
    ticket = payload.get("ticket")
    if not isinstance(ticket, str) or not TICKET.fullmatch(ticket):
        raise ValueError("invalid proof ticket")
    owners = [(vendor, commitment) for vendor in records for commitment in vendor["commitments"]
              if commitment["ticket"] == ticket]
    if len(owners) > 1:
        raise ValueError("proof ticket has conflicting owners")
    if command == "commit_proof":
        vendor = _vendor(records, payload.get("id"))
        language, duplex, pages, now, deadline = requirements(payload, context)
        order = {"ticket": ticket, "language": language, "duplex": duplex, "pages": pages, "deadline": deadline}
        if owners:
            owner, saved = owners[0]
            if owner["id"] == vendor["id"] and all(saved[key] == value for key, value in order.items()):
                return {"response": {"id": vendor["id"], "status": "already_committed", **saved}}
            raise ValueError("proof ticket already has a different commitment")
        result = forecast(vendor, (language, duplex, pages, now, deadline), config)
        if result is None:
            raise ValueError("selected vendor cannot meet capability, available capacity, or deadline")
        order.update(start=result["start"], ready=result["ready"])
        return {"changes": [{**vendor, "commitments": [*vendor["commitments"], order]}],
                "response": {"id": vendor["id"], "status": "committed", **order}}
    if not owners:
        raise ValueError("unknown proof commitment")
    vendor, saved = owners[0]
    now = minute_for(payload, context)
    if now >= saved["start"]:
        raise ValueError("started proof cannot be released")
    return {"changes": [{**vendor, "commitments": [row for row in vendor["commitments"] if row["ticket"] != ticket]}],
            "response": {"id": vendor["id"], "ticket": ticket, "status": "released", "returned_pages": saved["pages"]}}
