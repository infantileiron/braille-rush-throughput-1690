from unittest import TestCase

from app.domain.contracts import DEMOS, OTHER_POLICY, POLICY, QUERY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply


def merge(result):
    catalog = {vendor["id"]: vendor for vendor in RECORDS}
    catalog.update({vendor["id"]: vendor for vendor in result["changes"]})
    return list(catalog.values())


class ProofTests(TestCase):
    def test_demos(self):
        for query, expected in DEMOS:
            results = evaluate(query, RECORDS, POLICY, {})["items"]
            self.assertEqual(results[0]["id"] if results else None, expected)

    def test_reranking_diversifies_with_different_contract(self):
        reranked = evaluate(QUERY, RECORDS, POLICY, {})["items"]
        base = evaluate(QUERY, RECORDS, OTHER_POLICY, {})["items"]
        self.assertEqual([row["id"] for row in reranked], ["VN-101", "VN-201", "VN-102"])
        self.assertEqual([row["id"] for row in base], ["VN-101", "VN-102", "VN-201"])
        self.assertEqual(reranked[-1]["same_contract_penalty"], 35)

    def test_commitment_reserves_pages_and_moves_rank(self):
        order = {**QUERY, "id": "VN-101", "ticket": "PRF-11", "pages": 65}
        saved = apply("commit_proof", order, RECORDS, POLICY, {})
        records = merge(saved)
        self.assertEqual(saved["response"]["ready"], 590)
        self.assertEqual(apply("commit_proof", order, records, POLICY, {})["response"]["status"], "already_committed")
        self.assertEqual(evaluate(QUERY, records, POLICY, {})["items"][0]["id"], "VN-102")

    def test_second_job_waits_for_first_finish(self):
        order = {**QUERY, "id": "VN-101", "ticket": "PRF-11"}
        records = merge(apply("commit_proof", order, RECORDS, POLICY, {}))
        second = apply("commit_proof", {**order, "ticket": "PRF-12"}, records, POLICY, {})
        self.assertEqual(second["response"]["ready"], 599)

    def test_release_preserves_other_promises_and_respects_start(self):
        order = {**QUERY, "id": "VN-101", "ticket": "PRF-11"}
        saved = apply("commit_proof", order, RECORDS, POLICY, {})
        records = merge(saved)
        with self.assertRaises(ValueError):
            apply("release_proof", {"ticket": "PRF-11", "minute": 545}, records, POLICY, {})
        outcome = apply("release_proof", {"ticket": "PRF-11", "minute": 544}, records, POLICY, {})
        self.assertEqual(outcome["response"]["returned_pages"], 30)
        self.assertEqual(outcome["changes"][0]["commitments"], [])

    def test_deadline_and_capability_hard_filters_apply_to_commitments(self):
        with self.assertRaises(ValueError):
            apply("commit_proof", {**QUERY, "id": "VN-401", "ticket": "PRF-11"}, RECORDS, POLICY, {})
        with self.assertRaises(ValueError):
            apply("commit_proof", {**QUERY, "id": "VN-101", "ticket": "PRF-11", "deadline": 565}, RECORDS, POLICY, {})

    def test_delivery_update_and_malformed_options(self):
        update = apply("record_delivery_metric", {"id": "VN-101", "sample_size": 20, "on_time_count": 10}, RECORDS, POLICY, {})
        self.assertEqual(evaluate(QUERY, merge(update), POLICY, {})["items"][0]["id"], "VN-102")
        with self.assertRaises(ValueError):
            evaluate({**QUERY, "duplex": 1}, RECORDS, POLICY, {})
