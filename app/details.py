"""Memory-bounded re-sort and readback for large production detail streams.

The afternoon incident's final constraint is concrete: 200,000 detail rows
must be re-sorted and read back within five seconds while the working set
stays under 32 MiB.  Materialising 200k Python dictionaries would blow that
budget, so all ordering happens inside SQLite (a supporting index makes the
sort an index scan) and readback streams through small ``fetchmany`` pages.
The sort itself can spill to SQLite's disk sorter; Python never holds the
whole ordered set.

The module is intentionally usable at three levels:

* plain connection functions (``insert_many`` / ``reorder`` /
  ``iter_ordered`` / ``read_page`` / ``export_jsonl``) for tests and scripts;
* :class:`DetailLedger`, which owns a :class:`~app.db.Store`;
* the ``python3 -m app details ...`` CLI and the ``/v1/details/*`` routes.
"""

import json
import math
import re
import resource
import time
from pathlib import Path

from app.db import Store
from app.errors import BusinessError
from app.jsoncodec import dump, load, object_value

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
ORDER_KEYS = ("sort_key", "id")
INSERT_CHUNK = 2000
READ_PAGE = 1000
LOAD_LIMIT = 2000          # per HTTP/service JSON request (body is capped at 1 MiB)
PAGE_LIMIT = 5000


def _now():
    return time.perf_counter()


def normalize_detail(row, index):
    """Validate one detail and return ``(id, sort_key, canonical_payload)``."""
    row = object_value(row, "detail")
    detail_id = row.get("id")
    if not isinstance(detail_id, str) or not ID_RE.fullmatch(detail_id):
        raise BusinessError(f"detail[{index}] id must be 1–80 safe characters")
    if "sort_key" in row:
        sort_key = row["sort_key"]
    elif "order" in row:
        sort_key = row["order"]
    elif "seq" in row:
        sort_key = row["seq"]
    else:
        # Unordered input keeps its load position; the explicit reorder step
        # is what assigns the canonical reading order.
        sort_key = index
    if isinstance(sort_key, bool) or not isinstance(sort_key, (int, float, str)):
        raise BusinessError(f"detail[{index}] sort_key must be an integer, number or string")
    if isinstance(sort_key, float) and not math.isfinite(sort_key):
        raise BusinessError(f"detail[{index}] sort_key must be finite")
    return detail_id, sort_key, dump(row)


def insert_many(db, details):
    """Insert (or replace by id) details in bounded chunks. Returns counts."""
    if not isinstance(details, (list, tuple)):
        raise BusinessError("details must be a list")
    if not details:
        raise BusinessError("Supply at least one detail")
    inserted = 0
    chunk = []
    for index, row in enumerate(details):
        chunk.append(normalize_detail(row, index))
        if len(chunk) == INSERT_CHUNK:
            db.executemany(
                "INSERT INTO detail_rows(id,sort_key,payload) VALUES (?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET sort_key=excluded.sort_key,payload=excluded.payload",
                chunk)
            inserted += len(chunk)
            chunk.clear()
    if chunk:
        db.executemany(
            "INSERT INTO detail_rows(id,sort_key,payload) VALUES (?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET sort_key=excluded.sort_key,payload=excluded.payload",
            chunk)
        inserted += len(chunk)
    total = db.execute("SELECT COUNT(*) FROM detail_rows").fetchone()[0]
    return {"loaded": inserted, "total": total}


def reorder(db, key="sort_key", descending=False):
    """Create the ordering index and report the canonical order descriptor."""
    if key not in ORDER_KEYS:
        raise BusinessError(f"sort key must be one of {', '.join(ORDER_KEYS)}")
    if type(descending) is not bool:
        raise BusinessError("descending must be boolean")
    if key == "sort_key":
        db.execute("CREATE INDEX IF NOT EXISTS detail_rows_sort ON detail_rows(sort_key, id)")
    count = db.execute("SELECT COUNT(*) FROM detail_rows").fetchone()[0]
    return {"rows": count, "key": key, "descending": descending,
            "tie_breaker": "id", "indexed": key == "sort_key"}


def _order_clause(key, descending):
    direction = "DESC" if descending else "ASC"
    # The tie-breaker is always id ascending so equal keys still have one
    # total, stable order regardless of the primary direction.
    return f"{key} {direction}, id ASC"


def iter_ordered(db, key="sort_key", descending=False, page_size=READ_PAGE):
    """Yield parsed detail objects in canonical order without loading all."""
    if key not in ORDER_KEYS:
        raise BusinessError(f"sort key must be one of {', '.join(ORDER_KEYS)}")
    page_size = int(page_size)
    if not 1 <= page_size <= PAGE_LIMIT:
        raise BusinessError(f"page size must be between 1 and {PAGE_LIMIT}")
    cursor = db.execute(
        f"SELECT payload FROM detail_rows ORDER BY {_order_clause(key, descending)}")
    while True:
        rows = cursor.fetchmany(page_size)
        if not rows:
            break
        for row in rows:
            yield load(row[0])


def ordered_fingerprint(db, key="sort_key", descending=False):
    """Stream the ordered set and return count plus a rolling SHA-256 digest."""
    import hashlib
    digest = hashlib.sha256()
    count = 0
    previous = None
    monotonic = True
    for detail in iter_ordered(db, key, descending):
        count += 1
        sort_key = detail.get("sort_key", detail.get("order", detail.get("seq", detail.get("id"))))
        if previous is not None:
            if descending and sort_key > previous:
                monotonic = False
            if not descending and sort_key < previous:
                monotonic = False
        previous = sort_key
        digest.update(dump([detail.get("id"), sort_key]).encode("utf-8"))
    return {"rows": count, "fingerprint": digest.hexdigest(), "monotonic": monotonic}


def read_page(db, key="sort_key", descending=False, offset=0, limit=500):
    """Return one page of the re-sorted readback (never the whole stream)."""
    offset = int(offset)
    limit = int(limit)
    if offset < 0:
        raise BusinessError("offset must be non-negative")
    if not 1 <= limit <= PAGE_LIMIT:
        raise BusinessError(f"limit must be between 1 and {PAGE_LIMIT}")
    total = db.execute("SELECT COUNT(*) FROM detail_rows").fetchone()[0]
    rows = db.execute(
        f"SELECT id, sort_key, payload FROM detail_rows "
        f"ORDER BY {_order_clause(key, descending)} LIMIT ? OFFSET ?",
        (limit + 1, offset)).fetchall()
    has_more = len(rows) > limit
    page = rows[:limit]
    return {"rows": [load(row["payload"]) if hasattr(row, "keys") else load(row[2]) for row in page],
            "offset": offset, "limit": limit, "total": total, "has_more": has_more,
            "next_offset": offset + len(page) if has_more else None}


def export_jsonl(db, output, key="sort_key", descending=False):
    """Stream the re-sorted details to a JSONL file (or ``-`` for stdout)."""
    if output == "-":
        handle = None
        import sys
        sink = sys.stdout
        close = False
    else:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("w", encoding="utf-8")
        sink = handle
        close = True
    started = _now()
    count = 0
    try:
        for detail in iter_ordered(db, key, descending):
            sink.write(dump(detail))
            sink.write("\n")
            count += 1
            if count % 5000 == 0 and hasattr(sink, "flush"):
                sink.flush()
        if close:
            handle.flush()
    finally:
        if close and handle is not None:
            handle.close()
    return {"exported": count, "output": output, "seconds": round(_now() - started, 6)}


def _splitmix64(index, seed):
    x = (index + seed) & 0xFFFFFFFFFFFFFFFF
    x = (x + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    return x ^ (x >> 31)


def peak_resident_kib():
    """Return ``(peak RSS in KiB, source)``.

    ``getrusage(RUSAGE_SELF).ru_maxrss`` is the conventional source, but on
    some container/kernel combinations a process spawned directly from a
    heavyweight test runner inherits an inflated high-water accounting value
    while /proc's VmHWM stays truthful.  Prefer VmHWM on Linux and fall back
    to ru_maxrss elsewhere.
    """
    try:
        with Path("/proc/self/status").open("r", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]), "VmHWM"
    except (OSError, ValueError, IndexError):
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, "ru_maxrss"


def run_bench(store, rows=200_000, seed=20261209, key="sort_key"):
    """Generate, load, reorder and stream-read ``rows`` details in bounded memory.

    Returns phase timings and the process peak RSS so the 5 s / 32 MiB
    acceptance can be checked by a subprocess test without measuring inside
    the test runner's own (much larger) address space.
    """
    rows = int(rows)
    if not 1 <= rows <= 1_000_000:
        raise BusinessError("bench rows must be between 1 and 1,000,000")
    started = _now()
    with store.transaction(write=True) as db:
        db.execute("PRAGMA cache_size=-1024")  # ~1 MiB page cache
        db.execute("DELETE FROM detail_rows")
        load_started = _now()
        chunk = []
        for index in range(rows):
            sort_key = _splitmix64(index, seed) % (rows * 4 + 1)
            detail = {"id": f"D-{index:06d}", "sort_key": sort_key,
                      "page": (index % 500) + 1, "line": index,
                      "note": f"盲文明细第 {index} 行"}
            chunk.append(normalize_detail(detail, index))
            if len(chunk) == INSERT_CHUNK:
                db.executemany(
                    "INSERT INTO detail_rows(id,sort_key,payload) VALUES (?,?,?)", chunk)
                chunk.clear()
        if chunk:
            db.executemany("INSERT INTO detail_rows(id,sort_key,payload) VALUES (?,?,?)", chunk)
        load_seconds = _now() - load_started

        reorder_started = _now()
        reorder(db, key=key)
        reorder_seconds = _now() - reorder_started

        read_started = _now()
        count = 0
        previous = None
        monotonic = True
        key_sum = 0
        for detail in iter_ordered(db, key):
            value = detail["sort_key"]
            key_sum += int(value)
            if previous is not None and value < previous:
                monotonic = False
            previous = value
            count += 1
        read_seconds = _now() - read_started

    peak_rss_kib, memory_source = peak_resident_kib()
    ru_maxrss_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"rows": count, "load_seconds": round(load_seconds, 4),
            "reorder_seconds": round(reorder_seconds, 4),
            "read_seconds": round(read_seconds, 4),
            "total_seconds": round(_now() - started, 4),
            "monotonic": monotonic and count == rows, "key_sum": key_sum,
            "peak_rss_kib": peak_rss_kib, "ru_maxrss_kib": ru_maxrss_kib,
            "memory_source": memory_source,
            "memory_limit_kib": 32 * 1024,
            "within_time_limit": (_now() - started) <= 5.0,
            "within_memory_limit": peak_rss_kib <= 32 * 1024}


class DetailLedger:
    """Convenience facade binding the pure functions to the catalog store."""

    def __init__(self, database):
        self.store = database if isinstance(database, Store) else Store(database)
        self.store.initialize()

    def load(self, details):
        with self.store.transaction(write=True) as db:
            return insert_many(db, details)

    def reorder(self, key="sort_key", descending=False):
        with self.store.transaction(write=True) as db:
            return reorder(db, key, descending)

    def page(self, key="sort_key", descending=False, offset=0, limit=500):
        with self.store.transaction() as db:
            return read_page(db, key, descending, offset, limit)

    def fingerprint(self, key="sort_key", descending=False):
        with self.store.transaction() as db:
            return ordered_fingerprint(db, key, descending)

    def export_jsonl(self, output, key="sort_key", descending=False):
        with self.store.transaction() as db:
            return export_jsonl(db, output, key, descending)

    def bench(self, rows=200_000):
        return run_bench(self.store, rows=rows)
