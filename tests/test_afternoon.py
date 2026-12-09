"""Acceptance tests for the 13:20 afternoon rush story.

Covers the work-order invariants from the task brief:

* one production segment gives the same ranked printer list and ready times
  whether it is backfilled whole, split into arbitrary batches, or entered
  in any order;
* retrying the same batch never counts its pages/minutes twice and reusing a
  batch id with different content is rejected;
* a segment submitted as one atomic batch fold cannot be observed half
  applied while list readback runs concurrently;
* the list already handed to the touch-reading team stays tied to the
  immutable published generation;
* 200,000 detail rows re-sort and stream-read back within 5 s and 32 MiB.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from threading import Barrier, Thread

from app import releases
from app.domain.contracts import POLICY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply
from app.jsoncodec import dump
from tests.support import CatalogCase, VIEWER

ROOT = Path(__file__).resolve().parent.parent

# 13:20 = 800 minutes; 14:20 = 860 minutes; 72-page Chinese duplex urgent proof.
RUSH = {"text": "触读清样", "language": "zh", "duplex": True,
        "pages": 72, "minute": 800, "deadline": 860}

# The morning segment totals exactly 240 pages / 120 minutes (120 pages/hour).
SEGMENT_TOTALS = {"pages": 240, "minutes": 120}

# Splits that the old equal-weight per-run-rate estimator handled differently.
# The second layout contains a tiny slow batch and a long fast one: under the
# old estimator VN-101's mean rate fell below the 90 pages/hour deadline line
# and the 14:20 order became infeasible (ready 870 > 860).
SPLITS = {
    "whole": [{"run_id": "RUN-AM-WHOLE", "pages": 240, "minutes": 120}],
    "proportional": [
        {"run_id": "RUN-AM-B1", "pages": 120, "minutes": 60},
        {"run_id": "RUN-AM-B2", "pages": 120, "minutes": 60},
    ],
    "pathological": [
        {"run_id": "RUN-AM-B1", "pages": 1, "minutes": 2},
        {"run_id": "RUN-AM-B2", "pages": 239, "minutes": 118},
    ],
    "three-way": [
        {"run_id": "RUN-AM-B1", "pages": 80, "minutes": 40},
        {"run_id": "RUN-AM-B2", "pages": 80, "minutes": 40},
        {"run_id": "RUN-AM-B3", "pages": 80, "minutes": 40},
    ],
    "reverse-pathological": [
        {"run_id": "RUN-AM-B2", "pages": 239, "minutes": 118},
        {"run_id": "RUN-AM-B1", "pages": 1, "minutes": 2},
    ],
    "mixed-units": [
        {"run_id": "RUN-AM-B1", "pages": 200, "minutes": 110},
        {"run_id": "RUN-AM-B2", "pages": 40, "minutes": 10},
    ],
}


def merge_changes(result, records):
    catalog = {vendor["id"]: vendor for vendor in records}
    catalog.update({vendor["id"]: vendor for vendor in result.get("changes", [])})
    return list(catalog.values())


def ranked_signature(records):
    result = evaluate(RUSH, records, POLICY, {})
    return {
        "items": [(item["id"], item["contract"], item["ready"],
                   item["pages_per_hour"], item["rank_cost"]) for item in result["items"]],
        "metadata": result["metadata"],
    }


def backfill_split(records, split):
    current = records
    for batch in split:
        outcome = apply("record_production_run",
                        {"id": "VN-101", **batch}, current, POLICY, {})
        current = merge_changes(outcome, current)
    return current


class SegmentEquivalenceTests(CatalogCase):
    def test_whole_segment_makes_vn101_meet_the_1420_deadline(self):
        records = backfill_split(RECORDS, SPLITS["whole"])
        result = evaluate(RUSH, records, POLICY, {})
        self.assertEqual(result["items"][0]["id"], "VN-101")
        self.assertLessEqual(result["items"][0]["ready"], 860)
        self.assertEqual(result["items"][0]["ready"], 848)
        self.assertEqual(result["items"][0]["pages_per_hour"], 120.0)

    def test_every_split_and_order_yields_the_same_list_and_eta(self):
        expected = ranked_signature(backfill_split(RECORDS, SPLITS["whole"]))
        for name, split in SPLITS.items():
            if name == "whole":
                continue
            with self.subTest(split=name):
                records = backfill_split(RECORDS, split)
                actual = ranked_signature(records)
                self.assertEqual(actual, expected)
                vn101 = next(item for item in actual["items"] if item[0] == "VN-101")
                self.assertEqual(vn101[2], 848)
                self.assertLessEqual(vn101[2], 860)

    def test_bulk_segment_command_matches_separate_batch_calls(self):
        payload = {"id": "VN-101", "segment_id": "SEG-AM-0911",
                   "batches": [dict(batch) for batch in SPLITS["pathological"]]}
        bulk = apply("backfill_production_segment", payload, RECORDS, POLICY, {})
        bulk_records = merge_changes(bulk, RECORDS)
        split_records = backfill_split(RECORDS, SPLITS["pathological"])
        self.assertEqual(ranked_signature(bulk_records), ranked_signature(split_records))
        self.assertEqual(bulk["response"]["segment"]["pages_per_hour"], 120.0)
        self.assertEqual(bulk["response"]["status"], "recorded")

    def test_retry_of_same_batch_counts_pages_once(self):
        payload = {"id": "VN-101", "run_id": "RUN-AM-RETRY", **SEGMENT_TOTALS}
        first = apply("record_production_run", payload, RECORDS, POLICY, {})
        records = merge_changes(first, RECORDS)
        second = apply("record_production_run", payload, records, POLICY, {})
        records = merge_changes(second, records)
        production = next(vendor for vendor in records if vendor["id"] == "VN-101")["production"]
        self.assertEqual(production["pages"], 240)
        self.assertEqual(production["minutes"], 120)
        self.assertEqual(production["runs"], 1)
        self.assertEqual(second["response"]["status"], "already_recorded")
        # The afternoon list is unchanged by the retry.
        self.assertEqual(ranked_signature(records),
                         ranked_signature(backfill_split(RECORDS, SPLITS["whole"])))

    def test_same_batch_id_with_different_content_is_rejected(self):
        payload = {"id": "VN-101", "run_id": "RUN-CONFLICT", "pages": 240, "minutes": 120}
        saved = merge_changes(apply("record_production_run", payload, RECORDS, POLICY, {}), RECORDS)
        with self.assertRaises(ValueError):
            apply("record_production_run",
                  {"id": "VN-101", "run_id": "RUN-CONFLICT", "pages": 1, "minutes": 2},
                  saved, POLICY, {})
        production = next(v for v in saved if v["id"] == "VN-101")["production"]
        self.assertEqual((production["pages"], production["minutes"]), (240, 120))

    def test_bulk_segment_validates_all_batches_before_emitting_change(self):
        payload = {"id": "VN-101", "segment_id": "SEG-BAD", "batches": [
            {"run_id": "RUN-OK", "pages": 10, "minutes": 5},
            {"run_id": "RUN-BAD", "pages": 0, "minutes": 5},
        ]}
        with self.assertRaises(ValueError):
            apply("backfill_production_segment", payload, RECORDS, POLICY, {})
        # Input records are untouched (no production ledger attached).
        self.assertNotIn("production", next(v for v in RECORDS if v["id"] == "VN-101"))


class ServiceBackfillTests(CatalogCase):
    def test_split_backfill_through_service_publishes_equivalent_afternoon_list(self):
        generation = self.seed()
        for index, batch in enumerate(SPLITS["pathological"], start=1):
            envelope = {"command": "record_production_run",
                        "payload": {"id": "VN-101", **batch},
                        "expected_generation": generation}
            result = self.edit("operate", envelope, f"afternoon-split-{index}")
            generation = result["generation"]
        self.assertEqual(generation, 3)
        live = self.catalog.search(VIEWER, RUSH)
        expected = ranked_signature(backfill_split(RECORDS, SPLITS["pathological"]))
        actual = {"items": [(i["id"], i["contract"], i["ready"], i["pages_per_hour"],
                             i["rank_cost"]) for i in live["items"]],
                  "metadata": live["metadata"]}
        self.assertEqual(actual, expected)
        self.assertEqual(live["items"][0]["id"], "VN-101")
        self.assertLessEqual(live["items"][0]["ready"], 860)

    def test_service_retry_with_new_key_and_fresh_generation_does_not_double_count(self):
        generation = self.seed()
        envelope = {"command": "record_production_run",
                    "payload": {"id": "VN-101", "run_id": "RUN-SERVICE-RETRY",
                                "pages": 240, "minutes": 120},
                    "expected_generation": generation}
        first = self.edit("operate", envelope, "retry-key-1")
        second_envelope = dict(envelope, expected_generation=first["generation"])
        second = self.edit("operate", second_envelope, "retry-key-2")
        self.assertNotEqual(first["generation"], second["generation"])
        with self.catalog.store.transaction() as db:
            body = next(row["body"] for row in db.execute(
                "SELECT body FROM documents WHERE id='VN-101'"))
        production = json.loads(body)["production"]
        self.assertEqual(production["pages"], 240)
        self.assertEqual(production["minutes"], 120)
        self.assertEqual(production["runs"], 1)

    def test_concurrent_backfill_and_readback_never_expose_half_batch(self):
        generation = self.seed()
        envelope = {"command": "backfill_production_segment",
                    "payload": {"id": "VN-101", "segment_id": "SEG-CONCURRENT",
                                "batches": [dict(b) for b in SPLITS["pathological"]]},
                    "expected_generation": generation}
        errors = []
        observed = []
        workers = 6
        gate = Barrier(workers + 1)

        def reader():
            try:
                gate.wait(timeout=5)
                deadline = time.perf_counter() + 1.5
                while time.perf_counter() < deadline:
                    result = self.catalog.search(VIEWER, RUSH)
                    observed.append((result["generation"],
                                     [(item["id"], item["pages_per_hour"], item["ready"])
                                      for item in result["items"]]))
            except BaseException as error:  # reported on the main thread below
                errors.append(error)

        def writer():
            try:
                gate.wait(timeout=5)
                self.edit("operate", envelope, "concurrent-segment")
            except BaseException as error:
                errors.append(error)

        threads = [Thread(target=reader) for _ in range(workers)]
        writer_thread = Thread(target=writer)
        for thread in threads:
            thread.start()
        writer_thread.start()
        writer_thread.join(15)
        for thread in threads:
            thread.join(15)
        self.assertFalse(writer_thread.is_alive())
        self.assertFalse(errors, errors)
        self.assertTrue(observed)
        for seen_generation, items in observed:
            # Only the complete pre/post-backfill publications are visible.
            self.assertIn(seen_generation, (generation, generation + 1))
            self.assertEqual([item[0] for item in items], ["VN-101", "VN-201", "VN-102"])
            for _vid, speed, ready in items:
                self.assertIn(speed, (120, 120.0))
                self.assertIsNotNone(ready)
        final = self.catalog.search(VIEWER, RUSH)
        self.assertEqual(final["generation"], generation + 1)
        self.assertEqual(final["items"][0]["ready"], 848)


class DeliveredListImmutabilityTests(CatalogCase):
    def test_list_handed_to_touch_readers_stays_on_its_original_release(self):
        generation = self.seed()
        delivered = self.catalog.search(VIEWER, RUSH)
        delivered_artifact = dump(delivered)

        # After the list is handed over, the afternoon segment is backfilled
        # and a new release is published.
        self.edit("operate", {"command": "record_production_run",
                              "payload": {"id": "VN-101", **SPLITS["whole"][0]},
                              "expected_generation": generation}, "after-handover")
        later = self.catalog.search(VIEWER, RUSH)
        self.assertGreater(later["generation"], delivered["generation"])

        # The delivered JSON artifact itself is unchanged.
        self.assertEqual(dump(delivered), delivered_artifact)

        # The original published snapshot remains intact and checksum-valid,
        # and re-evaluating it reproduces exactly the handed-over items.
        with self.catalog.store.transaction() as db:
            release = releases.get_release(db, delivered["generation"])
            rows = releases.checked_snapshot(db, release)
        records = [body for _key, _seq, body in rows]
        replay = evaluate(RUSH, records, POLICY, {})
        self.assertEqual(replay["items"], delivered["items"])
        vn101 = next(body for body in records if body["id"] == "VN-101")
        self.assertNotIn("production", vn101)


class DetailScaleRequirementTests(CatalogCase):
    def test_200k_details_reorder_readback_within_time_and_memory(self):
        scratch = Path(tempfile.mkdtemp(prefix="detail-perf-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(scratch, ignore_errors=True))
        db_path = scratch / "detail-perf.sqlite3"
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        started = time.perf_counter()
        process = subprocess.run(
            [sys.executable, "-m", "app", "--db", str(db_path),
             "details", "bench", "--rows", "200000"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=90)
        elapsed = time.perf_counter() - started
        self.assertEqual(process.returncode, 0, process.stderr)
        stats = json.loads(process.stdout.strip().splitlines()[-1])
        self.assertEqual(stats["rows"], 200_000)
        self.assertTrue(stats["monotonic"])
        self.assertLessEqual(stats["total_seconds"], 5.0, stats)
        self.assertLessEqual(stats["peak_rss_kib"], 32 * 1024, stats)
        # The wall-clock budget covers interpreter startup as well.
        self.assertLess(elapsed, 8.0)

    def test_detail_stream_is_ordered_and_bounded_in_process(self):
        from app.details import DetailLedger
        scratch = Path(tempfile.mkdtemp(prefix="detail-stream-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(scratch, ignore_errors=True))
        ledger = DetailLedger(scratch / "details.sqlite3")
        size = 20_000
        keys = [(i * 7919) % (size * 3 + 1) for i in range(size)]
        rows = [{"id": f"E-{i:06d}", "sort_key": keys[i], "text": f"明细 {i}"}
                for i in range(size)]
        self.assertEqual(ledger.load(rows)["loaded"], size)
        ledger.reorder()
        with ledger.store.transaction() as db:
            from app.details import iter_ordered
            previous = None
            count = 0
            for detail in iter_ordered(db):
                value = detail["sort_key"]
                if previous is not None:
                    self.assertGreaterEqual(value, previous)
                previous = value
                count += 1
        self.assertEqual(count, size)
        page = ledger.page(offset=size - 2, limit=10)
        self.assertEqual(len(page["rows"]), 2)
        self.assertFalse(page["has_more"])
