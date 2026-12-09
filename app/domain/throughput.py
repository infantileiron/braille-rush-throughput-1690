"""Production-run ledger and throughput estimation.

A single production segment (for example the morning 240-page / 120-minute
run) may be backfilled as one record or split into several batches that are
entered in any order.  The estimated rate must therefore be the *pooled*
ratio ``60 * total_pages / total_minutes`` over the segment's unique batches.
An unweighted mean of per-batch rates would change whenever the same segment
is cut at different boundaries (and the mould change makes per-batch rates
heterogeneous), which would make the same segment produce different vendor
lists and ready times.

Every batch is keyed by its stable ``run_id``.  Retrying the same batch with
the same pages/minutes is a no-op for the totals; reusing a run id with
different content is a conflict.  Accumulation is addition over a map, so
the result is independent of batch order.
"""

import math
import re

LEDGER_VERSION = 2

# Run/batch/segment identities are safe tokens used inside JSON records and
# SQLite keys; the business payloads additionally enforce their own ranges.
BATCH_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


class BatchConflict(ValueError):
    """A batch identity was reused with different production content."""


def _summary(vendor):
    value = vendor.get("production")
    return value if isinstance(value, dict) else None


def empty_ledger():
    return {"version": LEDGER_VERSION, "pages": 0, "minutes": 0, "runs": 0,
            "rate": None, "last_run": None, "batches": {}, "segments": {}}


def _migrate_legacy(summary):
    """Adopt the aggregate-only summary written by the first backfill slice.

    That shape kept summed pages/minutes plus an equal-weight rate average but
    no per-run map.  The pooled totals are exactly what the new ledger needs,
    so the historical aggregate becomes one legacy batch.
    """
    ledger = empty_ledger()
    pages = int(summary.get("pages", 0) or 0)
    minutes = int(summary.get("minutes", 0) or 0)
    if pages > 0 or minutes > 0:
        run_id = str(summary.get("last_run") or "__legacy__")
        ledger["batches"][run_id] = {"pages": pages, "minutes": minutes, "segment": None}
    if summary.get("last_run"):
        ledger["last_run"] = str(summary["last_run"])
    return _recompute(ledger)


def clone_ledger(summary):
    """Return an independent ledger so applying a command never mutates input."""
    if not isinstance(summary, dict):
        return empty_ledger()
    if isinstance(summary.get("batches"), dict):
        ledger = empty_ledger()
        ledger["last_run"] = summary.get("last_run")
        ledger["batches"] = {
            str(run_id): {"pages": int(batch.get("pages", 0)),
                          "minutes": int(batch.get("minutes", 0)),
                          "segment": batch.get("segment")}
            for run_id, batch in summary["batches"].items()
            if isinstance(batch, dict)
        }
        return _recompute(ledger)
    return _migrate_legacy(summary)


def _recompute(ledger):
    batches = ledger["batches"]
    pages = sum(int(batch["pages"]) for batch in batches.values())
    minutes = sum(int(batch["minutes"]) for batch in batches.values())
    ledger["pages"] = pages
    ledger["minutes"] = minutes
    ledger["runs"] = len(batches)
    ledger["rate"] = round(60.0 * pages / minutes, 6) if minutes > 0 else None

    segments = {}
    for run_id, batch in batches.items():
        segment_id = batch.get("segment")
        if not segment_id:
            continue
        bucket = segments.setdefault(segment_id, {
            "segment_id": segment_id, "pages": 0, "minutes": 0, "runs": 0,
            "rate": None, "batches": [],
        })
        bucket["pages"] += int(batch["pages"])
        bucket["minutes"] += int(batch["minutes"])
        bucket["runs"] += 1
        bucket["batches"].append(run_id)
    for bucket in segments.values():
        bucket["rate"] = (round(60.0 * bucket["pages"] / bucket["minutes"], 6)
                          if bucket["minutes"] > 0 else None)
    ledger["segments"] = segments
    return ledger


def apply_batch(ledger, run_id, pages, minutes, segment_id=None):
    """Apply one batch to a ledger copy.

    Returns ``(ledger, status)`` where status is ``"recorded"`` for a new
    batch or ``"duplicate"`` for an idempotent replay of identical content.
    """
    ledger = clone_ledger(ledger)
    existing = ledger["batches"].get(run_id)
    if existing is not None:
        if (int(existing["pages"]) == int(pages)
                and int(existing["minutes"]) == int(minutes)
                and existing.get("segment") == segment_id):
            return ledger, "duplicate"
        raise BatchConflict(
            f"production batch {run_id} was already recorded with different pages/minutes")
    ledger["batches"][run_id] = {"pages": int(pages), "minutes": int(minutes),
                                 "segment": segment_id}
    ledger["last_run"] = run_id
    return _recompute(ledger), "recorded"


def record(vendor, run_id, pages, minutes, segment_id=None):
    """Backward-compatible convenience used by the single-run command.

    Returns the new summary dict (see :func:`apply_batch` for replay status).
    """
    summary, _status = apply_batch(_summary(vendor), run_id, pages, minutes, segment_id)
    return summary


def estimate(vendor):
    """Current expected throughput in pages per hour.

    Uses the pooled rate of the unique production batches when a ledger
    exists; otherwise falls back to the contract baseline ``pages_per_hour``.
    """
    summary = _summary(vendor)
    if summary:
        if isinstance(summary.get("batches"), dict) and summary["batches"]:
            rate = summary.get("rate")
            if isinstance(rate, (int, float)) and not isinstance(rate, bool) and math.isfinite(rate):
                return rate
            pages = summary.get("pages", 0)
            minutes = summary.get("minutes", 0)
            if minutes > 0:
                return round(60.0 * pages / minutes, 6)
        pages = summary.get("pages", 0)
        minutes = summary.get("minutes", 0)
        if minutes > 0:
            return round(60.0 * pages / minutes, 6)
        # Compatibility with the very first aggregate-only summary.
        count = summary.get("rate_count", 0)
        total = summary.get("rate_sum", 0.0)
        if count > 0:
            return round(total / count, 6)
    return vendor["pages_per_hour"]


def segment_view(summary, segment_id):
    if not isinstance(summary, dict):
        return None
    return summary.get("segments", {}).get(segment_id)
