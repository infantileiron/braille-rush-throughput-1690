import http.client
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Thread

from app.access import Actor
from app.details import DetailLedger, insert_many, iter_ordered, read_page, reorder
from app.http_api import create_server
from tests.support import CatalogCase, VIEWER

VIEW_TOKEN = "details-viewer-token-local-only-001"
EDIT_TOKEN = "details-editor-token-local-only-002"
PUBLISH_TOKEN = "details-publisher-token-local-003"


class DetailModuleTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="details-module-")
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "details.sqlite3"
        self.ledger = DetailLedger(self.path)

    def test_insert_reorder_page_and_stream(self):
        rows = [{"id": f"D-{i:03d}", "sort_key": (i * 37) % 500, "title": f"明细 {i}"}
                for i in range(300)]
        self.assertEqual(self.ledger.load(rows)["loaded"], 300)
        self.assertEqual(self.ledger.reorder()["rows"], 300)
        page = self.ledger.page(limit=50)
        self.assertEqual(len(page["rows"]), 50)
        self.assertEqual(page["total"], 300)
        self.assertTrue(page["has_more"])
        self.assertEqual(page["next_offset"], 50)
        with self.ledger.store.transaction() as db:
            ordered = [row["sort_key"] for row in iter_ordered(db)]
        self.assertEqual(ordered, sorted(ordered))
        self.assertEqual(len(set(ordered)), 300)

    def test_upsert_replaces_same_id(self):
        self.ledger.load([{"id": "D-1", "sort_key": 1, "title": "old"}])
        self.ledger.load([{"id": "D-1", "sort_key": 2, "title": "new"}])
        page = self.ledger.page(key="id", limit=10)
        self.assertEqual(page["rows"][0]["title"], "new")
        self.assertEqual(page["total"], 1)

    def test_invalid_rows_and_keys_fail_structurally(self):
        with self.assertRaises(Exception):
            self.ledger.load([{"id": "bad id!", "sort_key": 1}])
        with self.assertRaises(Exception):
            self.ledger.load([{"id": "D-1", "sort_key": True}])
        with self.ledger.store.transaction(write=True) as db:
            insert_many(db, [{"id": "D-1", "sort_key": 1}])
            with self.assertRaises(Exception):
                reorder(db, key="nope")
            with self.assertRaises(Exception):
                read_page(db, key="nope")

    def test_export_jsonl_roundtrip(self):
        self.ledger.load([{"id": "D-1", "sort_key": 1, "text": "甲"},
                          {"id": "D-2", "sort_key": 2, "text": "乙"}])
        out = Path(self.folder.name) / "out.jsonl"
        stats = self.ledger.export_jsonl(str(out))
        self.assertEqual(stats["exported"], 2)
        records = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["id"] for row in records], ["D-1", "D-2"])


class DetailHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {VIEW_TOKEN: VIEWER,
                  EDIT_TOKEN: Actor("details-editor", "editor"),
                  PUBLISH_TOKEN: Actor("details-publisher", "publisher")}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.seed()

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(verb, path, json.dumps(body) if body is not None else None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_detail_routes_require_auth_and_roles(self):
        status, _ = self.request("GET", "/v1/details/read")
        self.assertEqual(status, 401)
        status, body = self.request("POST", "/v1/details/load", VIEW_TOKEN,
                                    {"details": [{"id": "E-1", "sort_key": 1}]})
        self.assertEqual(status, 403)
        status, body = self.request("POST", "/v1/details/load", EDIT_TOKEN,
                                    {"details": [{"id": "E-1", "sort_key": 1},
                                                 {"id": "E-2", "sort_key": 0}]})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["loaded"], 2)
        status, body = self.request("POST", "/v1/details/reorder", EDIT_TOKEN,
                                    {"key": "sort_key"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["rows"], 2)
        status, body = self.request("GET", "/v1/details/read?key=sort_key&limit=10", VIEW_TOKEN)
        self.assertEqual(status, 200, body)
        self.assertEqual([row["id"] for row in body["rows"]], ["E-2", "E-1"])
        status, body = self.request("GET", "/v1/details/read?key=bogus", PUBLISH_TOKEN)
        self.assertEqual(status, 400)


class DetailCliTests(CatalogCase):
    def run_cli(self, *args, input_json=None):
        return subprocess.run([sys.executable, "-m", "app", "--db", str(self.database),
                               "details", *args],
                              input=json.dumps(input_json) if input_json is not None else None,
                              capture_output=True, text=True, timeout=30, cwd=str(Path(__file__).resolve().parent.parent))

    def test_cli_load_reorder_read_and_export(self):
        payload = {"details": [{"id": "C-1", "sort_key": 2}, {"id": "C-2", "sort_key": 1}]}
        load = self.run_cli("load", "-", input_json=payload)
        self.assertEqual(load.returncode, 0, load.stderr)
        self.assertEqual(json.loads(load.stdout)["loaded"], 2)
        reorder = self.run_cli("reorder", "--key", "sort_key")
        self.assertEqual(reorder.returncode, 0, reorder.stderr)
        self.assertEqual(json.loads(reorder.stdout)["rows"], 2)
        read = self.run_cli("read", "--key", "sort_key", "--limit", "10")
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertEqual([row["id"] for row in json.loads(read.stdout)["rows"]], ["C-2", "C-1"])
        out_file = self.database.parent / "details-cli.jsonl"
        export = self.run_cli("export", "--out", str(out_file))
        self.assertEqual(export.returncode, 0, export.stderr)
        self.assertEqual(json.loads(export.stdout)["exported"], 2)
        lines = out_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["id"] for line in lines], ["C-2", "C-1"])

    def test_cli_load_requires_input(self):
        result = self.run_cli("load")
        self.assertEqual(result.returncode, 2)
        self.assertIn("error", json.loads(result.stderr))


if __name__ == "__main__":
    unittest.main()
