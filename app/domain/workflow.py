import re

from .capacity import minute_for, forecast, integer, requirements, settings
from . import throughput


TICKET = re.compile(r"[A-Z0-9-]{3,40}")
BATCH_ID = throughput.BATCH_ID
MAX_SEGMENT_BATCHES = 500


def _vendor(records, identity):
    row = next((vendor for vendor in records if vendor["id"] == identity), None)
    if row is None:
        raise ValueError("unknown proof vendor")
    return row


def _batch_identity(value, field="run_id"):
    if not isinstance(value, str) or not BATCH_ID.fullmatch(value):
        raise ValueError(f"invalid production {field}")
    return value


def _segment_identity(value):
    if value is None:
        return None
    if not isinstance(value, str) or not BATCH_ID.fullmatch(value):
        raise ValueError("invalid production segment id")
    return value


def _production_response(vendor, summary, *, run_id=None, segment_id=None,
                         status="recorded", pages=None, minutes=None, extra=None):
    response = {"id": vendor["id"], "status": status,
                "pages_per_hour": throughput.estimate({**vendor, "production": summary}),
                "totals": {"pages": summary["pages"], "minutes": summary["minutes"],
                           "batches": summary["runs"]}}
    if run_id is not None:
        response["run_id"] = run_id
        response["pages"] = pages
        response["minutes"] = minutes
    if segment_id is not None:
        response["segment_id"] = segment_id
        view = throughput.segment_view(summary, segment_id)
        if view is not None:
            response["segment"] = {"pages": view["pages"], "minutes": view["minutes"],
                                   "batches": view["runs"], "pages_per_hour": view["rate"]}
    if extra:
        response.update(extra)
    return response


def apply(command, payload, records, policy, context):
    config = settings(policy)
    if command == "record_production_run":
        vendor = _vendor(records, payload.get("id"))
        run_id = _batch_identity(payload.get("run_id"))
        segment_id = _segment_identity(payload.get("segment_id"))
        pages = integer(payload.get("pages"), 1, 2000, "pages")
        minutes = integer(payload.get("minutes"), 1, 1440, "minutes")
        summary, status = throughput.apply_batch(vendor.get("production"), run_id, pages, minutes, segment_id)
        updated = {**vendor, "production": summary}
        return {"changes": [updated],
                "response": _production_response(
                    vendor, summary, run_id=run_id, segment_id=segment_id,
                    status="already_recorded" if status == "duplicate" else "recorded",
                    pages=pages, minutes=minutes)}
    if command in ("backfill_production_segment", "record_production_segment"):
        vendor = _vendor(records, payload.get("id"))
        segment_id = _segment_identity(payload.get("segment_id"))
        if segment_id is None:
            raise ValueError("production segment requires segment_id")
        batches = payload.get("batches")
        if not isinstance(batches, list) or not 1 <= len(batches) <= MAX_SEGMENT_BATCHES:
            raise ValueError(f"batches must be a list of 1–{MAX_SEGMENT_BATCHES} production batches")
        # Validate and fold every batch into one ledger before emitting any
        # change, so a bad batch rolls the whole segment submission back.
        summary = throughput.clone_ledger(vendor.get("production"))
        outcomes = []
        for index, item in enumerate(batches):
            if not isinstance(item, dict):
                raise ValueError(f"batches[{index}] must be an object")
            run_id = _batch_identity(item.get("run_id"), f"batches[{index}].run_id")
            batch_segment = _segment_identity(item.get("segment_id", segment_id))
            if batch_segment != segment_id:
                raise ValueError(f"batches[{index}] segment does not match the segment id")
            pages = integer(item.get("pages"), 1, 2000, "pages")
            minutes = integer(item.get("minutes"), 1, 1440, "minutes")
            summary, status = throughput.apply_batch(summary, run_id, pages, minutes, segment_id)
            outcomes.append({"run_id": run_id, "status": "duplicate" if status == "duplicate" else "recorded"})
        updated = {**vendor, "production": summary}
        recorded = sum(item["status"] == "recorded" for item in outcomes)
        return {"changes": [updated],
                "response": _production_response(
                    vendor, summary, segment_id=segment_id,
                    status="recorded" if recorded else "already_recorded",
                    extra={"batches": len(outcomes), "recorded_batches": recorded,
                           "replayed_batches": len(outcomes) - recorded,
                           "batch_results": outcomes})}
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
