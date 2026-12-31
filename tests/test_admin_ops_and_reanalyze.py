"""Tests for admin auth, 0-degree test isolation, no central DB delete, shared pause, and ops JSONL logs."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import jwt
from fastapi.testclient import TestClient

import web_backend.app as app_module
from tests._auth_helper import auth_headers, login_admin, login_guest, login_user
from web_backend.logging_config import (
    JsonFormatter,
    OpsJsonlHandler,
    get_ops_log_max_bytes,
    get_ops_log_max_total_bytes,
    get_ops_log_retention_days,
    logger,
    read_ops_logs,
)
from web_backend.postgres import DocumentEventHub
from web_backend.store import ScanStore

TEST_JWT_SECRET = "ops-log-admin-zero-degree-test-jwt-secret-key-2026"


class AdminOpsAndZeroDegreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.guest_runs = self.root / "guest_runs"
        self.guest_runs.mkdir()
        self.ops_log_path = self.root / "logs" / "ops_runtime.jsonl"
        self.hub = DocumentEventHub(None)
        self.store = ScanStore(self.root / "central.sqlite3", "test-backend", event_hub=self.hub)
        self.guest_store = ScanStore(self.root / "guest.sqlite3", "test-backend")
        self.queue = SimpleNamespace(
            thread=MagicMock(),
            stopping=MagicMock(),
            wakeup=MagicMock(),
            prescan_wakeup=MagicMock(),
            max_concurrent_runs=2,
        )
        self.queue.thread.is_alive.return_value = True
        self.queue.stopping.is_set.return_value = False

        self.env_patch = patch.dict(
            os.environ,
            {
                "CLAW_VIEW_JWT_SECRET": TEST_JWT_SECRET,
                "CLAW_VIEW_OPS_LOG_PATH": str(self.ops_log_path),
                "CLAW_VIEW_OPS_LOG_ENABLED": "true",
                "CLAW_VIEW_OPS_LOG_MAX_BYTES": "131072",
                "CLAW_VIEW_OPS_LOG_BACKUP_COUNT": "3",
            },
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

        self.patches = [
            patch.object(app_module, "STORE", self.store),
            patch.object(app_module, "GUEST_STORE", self.guest_store),
            patch.object(app_module, "EVENT_HUB", self.hub),
            patch.object(app_module, "DATA_DIR", self.root),
            patch.object(app_module, "RUNS_DIR", self.runs),
            patch.object(app_module, "GUEST_RUNS_DIR", self.guest_runs),
            patch.object(app_module, "TASK_QUEUE", self.queue),
            patch.object(app_module, "stage1_pending", return_value=0),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_username_admin_without_user_param_grants_admin(self):
        c1 = TestClient(app_module.app)
        resp = c1.post("/api/auth/session", json={"username": "admin", "display_name": "Root Admin"})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json()["is_admin"])
        self.assertEqual(resp.json()["username"], "admin")

        token = jwt.encode({"username": "Admin", "theme": "dark"}, TEST_JWT_SECRET, algorithm="HS256")
        c2 = TestClient(app_module.app)
        resp2 = c2.post("/api/auth/session", json={"jwt": token})
        self.assertEqual(resp2.status_code, 200, resp2.text)
        self.assertTrue(resp2.json()["is_admin"])
        self.assertEqual(resp2.json()["theme"], "dark")

        c3 = TestClient(app_module.app)
        resp3 = c3.post("/api/auth/session", json={"username": "alice", "user": "member"})
        self.assertEqual(resp3.status_code, 200, resp3.text)
        self.assertFalse(resp3.json()["is_admin"])

    def _assert_admin_access(self, entry, allowed):
        client = TestClient(app_module.app)
        self.addCleanup(client.close)
        response = client.post("/api/auth/session", json=entry)
        self.assertEqual(response.status_code, 200, response.text)
        identity = response.json()
        self.assertEqual(identity["is_admin"], allowed)
        client.headers.update({"X-Claw-Context": identity["context_id"]})
        self.assertEqual(client.get("/api/admin/logs").status_code, 200 if allowed else 403)
        return identity

    @patch.dict(os.environ, CLAW_VIEW_ADMIN_USERS="lead", CLAW_VIEW_ADMIN_GROUPS="Ops")
    def test_admin_group_matches_whole_labels_and_preserves_allowlists(self):
        member = {"username": "alice", "user": "member"}
        for entry, allowed in (
            ({**member, "groups": "admin"}, True),
            ({**member, "groups": "EBR%2CEmailTest%2C%20AdMiN%20%2C深圳工程技術中心"}, True),
            ({**member, "groups": "EBR,ops"}, True),
            ({"username": "alice", "user": "admin"}, True),
            ({"username": "lead"}, True),
            ({**member, "groups": "superadmin,admin_test"}, False),
            ({**member, "groups": ""}, False),
            ({"groups": "admin"}, False),
        ):
            with self.subTest(entry=entry):
                identity = self._assert_admin_access(entry, allowed)
                self.assertEqual(identity["is_guest"], "username" not in entry)

    @patch.dict(os.environ, CLAW_VIEW_ADMIN_USERS="", CLAW_VIEW_ADMIN_GROUPS="")
    def test_jwt_uses_only_signed_groups_for_admin_access(self):
        for groups, query_groups, allowed in ((["EBR", "admin"], "EBR", True), (["EBR"], "admin", False)):
            with self.subTest(groups=groups):
                token = jwt.encode(
                    {"username": "alice", "groups": groups},
                    TEST_JWT_SECRET,
                    algorithm="HS256",
                )
                identity = self._assert_admin_access({"jwt": token, "groups": query_groups}, allowed)
                self.assertEqual(identity["groups"], groups)

    def test_admin_normal_upload_matches_sha256_while_zero_degree_isolates_completely(self):
        pdf_bytes = b"%PDF-1.4\nshared drawing payload for zero degree test"
        alice = TestClient(app_module.app)
        admin = TestClient(app_module.app)
        guest = TestClient(app_module.app)

        login_user(alice, "alice")
        admin.headers.update(auth_headers(admin, username="admin", user="member"))
        login_guest(guest)

        # 1) Non-admin and guest are rejected if they try zero_degree_test=true
        for client in (alice, guest):
            denied = client.post(
                "/api/runs",
                files={"pdf": ("denied.pdf", pdf_bytes, "application/pdf")},
                data={"zero_degree_test": "true"},
            )
            self.assertEqual(denied.status_code, 403)

        # 2) Alice uploads -> creates central shared run_1
        r1 = alice.post("/api/runs", files={"pdf": ("alice-orig.pdf", pdf_bytes, "application/pdf")})
        self.assertEqual(r1.status_code, 200, r1.text)
        run_1 = r1.json()["run_id"]
        doc_id = r1.json()["document_id"]
        self.store.update_run(run_1, status="completed")

        # 3) Admin uploads WITHOUT zero_degree_test -> identical to normal user (SHA-256 hit!)
        r_admin_normal = admin.post("/api/runs", files={"pdf": ("admin-normal.pdf", pdf_bytes, "application/pdf")})
        self.assertEqual(r_admin_normal.status_code, 200, r_admin_normal.text)
        self.assertTrue(r_admin_normal.json()["restored"])
        self.assertFalse(r_admin_normal.json()["zero_degree_test"])
        self.assertEqual(r_admin_normal.json()["run_id"], run_1)

        with self.store.connect() as db:
            central_runs_before = db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
            central_docs_before = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

        # 4) Admin uploads WITH zero_degree_test=true -> skips SHA-256, ZERO central DB reads/writes!
        r_zero = admin.post(
            "/api/runs",
            files={"pdf": ("admin-zero.pdf", pdf_bytes, "application/pdf")},
            data={"zero_degree_test": "true"},
        )
        self.assertEqual(r_zero.status_code, 200, r_zero.text)
        zero_data = r_zero.json()
        zero_run_id = zero_data["run_id"]
        self.assertNotEqual(zero_run_id, run_1)
        self.assertIsNone(zero_data["document_id"])
        self.assertFalse(zero_data["restored"])
        self.assertFalse(zero_data["is_shared"])
        self.assertTrue(zero_data["zero_degree_test"])
        self.assertFalse(zero_data["is_guest"])

        # Central DB is 100% untouched; ephemeral GUEST_STORE holds zero_run with pdf_sha256=None
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], central_runs_before)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0], central_docs_before)
        self.assertIsNone(self.store.get_run(zero_run_id))
        guest_row = self.guest_store.get_run(zero_run_id)
        self.assertIsNotNone(guest_row)
        self.assertIsNone(guest_row["pdf_sha256"])

        # Admin can read, edit metadata, cancel, and delete the ephemeral zero-degree run
        snap = admin.get(f"/api/runs/{zero_run_id}")
        self.assertEqual(snap.status_code, 200, snap.text)
        self.assertTrue(snap.json()["zero_degree_test"])
        self.assertFalse(snap.json()["is_shared"])
        # Normal user cannot see Admin's zero-degree run
        self.assertEqual(alice.get(f"/api/runs/{zero_run_id}").status_code, 404)
        # Verify is not supported on ephemeral zero-degree runs
        self.assertEqual(admin.post(f"/api/runs/{zero_run_id}/verify", json={"status": "verified"}).status_code, 403)
        # Ephemeral zero-degree run CAN be deleted locally, never touching central DB
        self.assertEqual(admin.delete(f"/api/runs/{zero_run_id}").status_code, 200)
        self.assertIsNone(self.guest_store.get_run(zero_run_id))

        # 5) Central DB deletion is strictly forbidden even for Admin!
        self.assertEqual(admin.delete(f"/api/admin/documents/{doc_id}").status_code, 403)
        self.assertEqual(admin.delete(f"/api/runs/{run_1}").status_code, 403)
        self.assertEqual(alice.delete(f"/api/runs/{run_1}").status_code, 403)
        self.assertIsNotNone(self.store.get_run(run_1))

        # 6) Multi-user shared cancel detaches for the clicker (including Admin) without stopping backend!
        self.store.update_run(run_1, status="processing")
        alice_cancel = alice.post(f"/api/runs/{run_1}/cancel")
        self.assertEqual(alice_cancel.status_code, 200)
        self.assertEqual(alice_cancel.json()["status"], "detached")
        self.assertEqual(self.store.get_run(run_1)["status"], "processing")

        admin_cancel = admin.post(f"/api/runs/{run_1}/cancel")
        self.assertEqual(admin_cancel.status_code, 200)
        self.assertEqual(admin_cancel.json()["status"], "detached")
        self.assertEqual(self.store.get_run(run_1)["status"], "processing")

    def test_ops_logs_persistence_redaction_filtering_and_permissions(self):
        alice = TestClient(app_module.app)
        guest = TestClient(app_module.app)
        admin = TestClient(app_module.app)

        login_user(alice, "alice")
        login_guest(guest)
        login_admin(admin)

        for client in (alice, guest):
            self.assertEqual(client.get("/api/admin/logs").status_code, 403)
            self.assertEqual(client.get("/api/admin/logs/download").status_code, 403)
            self.assertEqual(client.get("/api/admin/logs/runs/nonexistent").status_code, 403)

        pdf_bytes = b"%PDF-1.4\nops log sample"
        up = admin.post("/api/runs", files={"pdf": ("ops-sample.pdf", pdf_bytes, "application/pdf")})
        self.assertEqual(up.status_code, 200, up.text)
        run_id = up.json()["run_id"]

        run_dir = self.runs / run_id
        (run_dir / "spire_extraction.log").write_text("line 1\nline 2 marker ok\n", encoding="utf-8")
        page_dir = run_dir / "pipeline" / "page_0001"
        page_dir.mkdir(parents=True, exist_ok=True)
        (page_dir / "pipeline.log").write_text("stage3 ok\n", encoding="utf-8")

        logger.error(
            "Model request failed with Bearer supersecrettoken and postgresql://claw:mysecretpass@db:5432/app?jwt=abc.def.ghi",
            extra={
                "event": "extraction_failed",
                "component": "EXTRACTION",
                "run_id": run_id,
                "model": "qwen-vl-test",
                "error_type": "TimeoutError",
                "detail": {"api_key": "sk-live-secret", "safe_note": "timed out"},
            },
        )

        before_count = len(self.ops_log_path.read_text(encoding="utf-8").splitlines())
        for _ in range(5):
            self.assertEqual(admin.get("/api/health").status_code, 200)
            self.assertEqual(admin.get(f"/api/runs/{run_id}").status_code, 200)
            self.assertEqual(admin.get("/api/admin/logs").status_code, 200)
        after_count = len(self.ops_log_path.read_text(encoding="utf-8").splitlines())
        self.assertEqual(before_count, after_count)

        err_resp = admin.get("/api/admin/logs", params={"level": "ERROR", "component": "EXTRACTION", "run_id": run_id})
        self.assertEqual(err_resp.status_code, 200, err_resp.text)
        err_payload = err_resp.json()
        self.assertGreaterEqual(err_payload["returned"], 1)
        self.assertIn("system", err_payload)
        first_err = err_payload["items"][0]
        self.assertEqual(first_err["model"], "qwen-vl-test")
        self.assertNotIn("supersecrettoken", first_err["message"])
        self.assertNotIn("mysecretpass", first_err["message"])
        self.assertNotIn("abc.def.ghi", first_err["message"])
        self.assertEqual(first_err["detail"]["api_key"], "***")
        self.assertEqual(first_err["detail"]["safe_note"], "timed out")

        search_resp = admin.get("/api/admin/logs", params={"q": "ops-sample.pdf"})
        self.assertEqual(search_resp.status_code, 200)
        self.assertTrue(any(item.get("pdf_name") == "ops-sample.pdf" for item in search_resp.json()["items"]))
        http_logs = admin.get("/api/admin/logs", params={"component": "API", "limit": 50}).json()["items"]
        self.assertTrue(
            any(item.get("event") == "http_request" and item.get("username") == "admin" and item.get("role") == "admin" for item in http_logs)
        )

        sub_resp = admin.get(f"/api/admin/logs/runs/{run_id}")
        self.assertEqual(sub_resp.status_code, 200, sub_resp.text)
        sub_files = {item["name"]: item["content"] for item in sub_resp.json()["files"]}
        self.assertIn("spire_extraction.log", sub_files)
        self.assertIn("line 2 marker ok", sub_files["spire_extraction.log"])
        self.assertIn("page_0001/pipeline.log", sub_files)
        self.assertIn("stage3 ok", sub_files["page_0001/pipeline.log"])

        dl = admin.get("/api/admin/logs/download")
        self.assertEqual(dl.status_code, 200)
        lines = [line for line in dl.text.splitlines() if line.strip()]
        self.assertGreater(len(lines), 0)
        parsed = json.loads(lines[-1])
        self.assertIn("timestamp", parsed)
        self.assertIn("event", parsed)

        direct = read_ops_logs(limit=50, level="WARNING")
        self.assertGreaterEqual(direct["counts"]["error"], 1)
        self.assertEqual(direct["retention_days"], 7)
        self.assertGreaterEqual(direct["total_size_bytes"], direct["file_size_bytes"])

    @staticmethod
    def _emit_at(handler: OpsJsonlHandler, dt: datetime, message: str, *, event: str = "rolling_test") -> None:
        record = logging.LogRecord(
            name="claw_view",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=message,
            args=(),
            exc_info=None,
        )
        record.created = dt.timestamp()
        record.event = event
        handler.emit(record)

    def test_ops_logs_7day_hourly_rolling_overwrite_cycle(self):
        # Verify production defaults (7 days, 10 MB per shard, 500 MB total cap)
        with patch.dict(
            os.environ,
            {
                "CLAW_VIEW_OPS_LOG_RETENTION_DAYS": "",
                "CLAW_VIEW_OPS_LOG_MAX_BYTES": "",
                "CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES": "",
            },
            clear=False,
        ):
            self.assertEqual(get_ops_log_retention_days(), 7)
            self.assertEqual(get_ops_log_max_bytes(), 10 * 1024 * 1024)
            self.assertEqual(get_ops_log_max_total_bytes(), 500 * 1024 * 1024)

        isolated_log = self.root / "rolling_logs" / "ops_runtime.jsonl"
        handler = OpsJsonlHandler()
        handler.setFormatter(JsonFormatter())
        self.addCleanup(handler.close)

        with patch.dict(
            os.environ,
            {
                "CLAW_VIEW_OPS_LOG_PATH": str(isolated_log),
                "CLAW_VIEW_OPS_LOG_ENABLED": "true",
                "CLAW_VIEW_OPS_LOG_RETENTION_DAYS": "7",
                "CLAW_VIEW_OPS_LOG_MAX_BYTES": "10485760",
                "CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES": "524288000",
            },
            clear=False,
        ):
            day1_h10 = datetime(2026, 12, 31, 10, 5, tzinfo=timezone.utc)
            day1_h11 = day1_h10 + timedelta(hours=1)
            day1_h23 = day1_h10 + timedelta(hours=13)
            day4_h10 = day1_h10 + timedelta(days=3)
            day7_h10 = day1_h10 + timedelta(days=6)
            day8_h09 = day1_h10 + timedelta(hours=167)  # Last hour of the 7x24h window
            day8_h10 = day1_h10 + timedelta(days=7)     # Exact Day 8 same hour (168h)
            day8_h11 = day8_h10 + timedelta(hours=1)
            day15_h10 = day1_h10 + timedelta(days=14)   # Second 7-day cycle

            for dt, msg in (
                (day1_h10, "day1-h10-first"),
                (day1_h11, "day1-h11-second"),
                (day1_h23, "day1-h23-late"),
                (day4_h10, "day4-h10-mid"),
                (day7_h10, "day7-h10-end"),
                (day8_h09, "day8-h09-boundary"),
            ):
                self._emit_at(handler, dt, msg)

            # At Day 8 09:xx (167h later), Day 1 10:00 is STILL inside the 168h window
            archive_dir = isolated_log.parent / "archive"
            self.assertTrue((archive_dir / "ops_runtime.2026-12-31-10.jsonl").is_file())
            snap_before = read_ops_logs(limit=50)
            msgs_before = [item["message"] for item in snap_before["items"]]
            self.assertEqual(msgs_before[0], "day8-h09-boundary")
            self.assertIn("day1-h10-first", msgs_before)
            self.assertEqual(snap_before["retention_days"], 7)
            self.assertGreater(snap_before["total_size_bytes"], snap_before["file_size_bytes"])

            # Day 8 10:xx arrives -> overwrites/evicts Day 1 10:00 (earliest), keeps Day 1 11:00+
            self._emit_at(handler, day8_h10, "day8-h10-cycle2")
            self.assertFalse((archive_dir / "ops_runtime.2026-12-31-10.jsonl").exists())
            self.assertTrue((archive_dir / "ops_runtime.2026-12-31-11.jsonl").is_file())
            msgs_day8_h10 = [item["message"] for item in read_ops_logs(limit=50)["items"]]
            self.assertNotIn("day1-h10-first", msgs_day8_h10)
            self.assertIn("day1-h11-second", msgs_day8_h10)
            self.assertEqual(msgs_day8_h10[0], "day8-h10-cycle2")

            # Day 8 11:xx arrives -> evicts Day 1 11:00, keeps Day 1 23:00
            self._emit_at(handler, day8_h11, "day8-h11-cycle2")
            self.assertFalse((archive_dir / "ops_runtime.2026-12-31-11.jsonl").exists())
            self.assertTrue((archive_dir / "ops_runtime.2026-12-31-23.jsonl").is_file())

            # Day 15 10:xx (second full 7-day cycle) -> evicts Day 8 10:00 and older, keeps Day 8 11:00
            self._emit_at(handler, day15_h10, "day15-h10-cycle3")
            self.assertFalse((archive_dir / "ops_runtime.2027-01-07-10.jsonl").exists())
            self.assertTrue((archive_dir / "ops_runtime.2027-01-07-11.jsonl").is_file())

            # API query returns newest-first; download streams full retained window oldest-first
            admin = TestClient(app_module.app)
            login_admin(admin)
            api_resp = admin.get("/api/admin/logs", params={"limit": 50})
            self.assertEqual(api_resp.status_code, 200, api_resp.text)
            api_body = api_resp.json()
            self.assertEqual(api_body["retention_days"], 7)
            self.assertEqual(api_body["rotated_file_count"], 1)
            self.assertGreater(api_body["total_size_bytes"], api_body["file_size_bytes"])
            api_msgs = [item["message"] for item in api_body["items"]]
            self.assertIn("day15-h10-cycle3", api_msgs)
            self.assertIn("day8-h11-cycle2", api_msgs)
            self.assertNotIn("day8-h10-cycle2", api_msgs)
            self.assertLess(api_msgs.index("day15-h10-cycle3"), api_msgs.index("day8-h11-cycle2"))

            dl_resp = admin.get("/api/admin/logs/download")
            self.assertEqual(dl_resp.status_code, 200)
            dl_entries = [json.loads(line) for line in dl_resp.text.splitlines() if line.strip()]
            dl_msgs = [entry["message"] for entry in dl_entries]
            self.assertIn("day8-h11-cycle2", dl_msgs)
            self.assertIn("day15-h10-cycle3", dl_msgs)
            self.assertLess(dl_msgs.index("day8-h11-cycle2"), dl_msgs.index("day15-h10-cycle3"))

    def test_ops_logs_idle_gap_restart_legacy_cleanup_and_total_size_cap(self):
        isolated_log = self.root / "edge_logs" / "ops_runtime.jsonl"
        with patch.dict(
            os.environ,
            {
                "CLAW_VIEW_OPS_LOG_PATH": str(isolated_log),
                "CLAW_VIEW_OPS_LOG_ENABLED": "true",
                "CLAW_VIEW_OPS_LOG_RETENTION_DAYS": "7",
                "CLAW_VIEW_OPS_LOG_MAX_BYTES": "10485760",
                "CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES": "524288000",
            },
            clear=False,
        ):
            # 1) Idle gap: logs stay untouched while idle; new log after 10 days purges expired shards
            h1 = OpsJsonlHandler()
            h1.setFormatter(JsonFormatter())
            t_day1 = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
            t_day2 = t_day1 + timedelta(days=1)
            self._emit_at(h1, t_day1, "idle-day1")
            self._emit_at(h1, t_day2, "idle-day2")
            self.assertEqual(len(read_ops_logs(limit=20)["items"]), 2)

            t_day12 = t_day1 + timedelta(days=11)
            self._emit_at(h1, t_day12, "after-idle-day12")
            msgs_after_idle = [item["message"] for item in read_ops_logs(limit=20)["items"]]
            self.assertEqual(msgs_after_idle, ["after-idle-day12"])
            archive_dir = isolated_log.parent / "archive"
            self.assertEqual(list(archive_dir.glob("*.jsonl")), [])
            h1.close()

            # 2) Process restart in same hour appends cleanly; restart in next hour archives previous bucket
            h2 = OpsJsonlHandler()
            h2.setFormatter(JsonFormatter())
            self._emit_at(h2, t_day12 + timedelta(minutes=30), "after-restart-same-hour")
            self.assertEqual(list(archive_dir.glob("*.jsonl")), [])
            h2.close()

            h3 = OpsJsonlHandler()
            h3.setFormatter(JsonFormatter())
            self.addCleanup(h3.close)
            t_day12_next = t_day12 + timedelta(hours=1, minutes=5)
            self._emit_at(h3, t_day12_next, "after-restart-next-hour")
            archived_prev = archive_dir / "ops_runtime.2027-01-11-10.jsonl"
            self.assertTrue(archived_prev.is_file())
            prev_msgs = [json.loads(line)["message"] for line in archived_prev.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(prev_msgs, ["after-idle-day12", "after-restart-same-hour"])

            # 3) Minor backward clock skew does not crash or delete archives
            self._emit_at(h3, t_day12_next - timedelta(minutes=10), "clock-skew-safe")
            self.assertTrue(archived_prev.is_file())

            # 4) Legacy RotatingFileHandler files (.1 recent kept, .2 expired deleted on rollover)
            legacy_recent = isolated_log.parent / "ops_runtime.jsonl.1"
            legacy_expired = isolated_log.parent / "ops_runtime.jsonl.2"
            legacy_recent.write_text(
                json.dumps({"timestamp": (t_day12 - timedelta(days=2)).isoformat(), "level": "INFO", "event": "legacy", "message": "legacy-recent"}) + "\n",
                encoding="utf-8",
            )
            legacy_expired.write_text(
                json.dumps({"timestamp": (t_day12 - timedelta(days=9)).isoformat(), "level": "INFO", "event": "legacy", "message": "legacy-expired"}) + "\n",
                encoding="utf-8",
            )
            recent_ts = (t_day12 - timedelta(days=2)).timestamp()
            expired_ts = (t_day12 - timedelta(days=9)).timestamp()
            os.utime(legacy_recent, (recent_ts, recent_ts))
            os.utime(legacy_expired, (expired_ts, expired_ts))

            self._emit_at(h3, t_day12 + timedelta(hours=2), "trigger-legacy-prune")
            self.assertTrue(legacy_recent.is_file())
            self.assertFalse(legacy_expired.exists())
            all_msgs = [item["message"] for item in read_ops_logs(limit=50)["items"]]
            self.assertIn("legacy-recent", all_msgs)
            self.assertNotIn("legacy-expired", all_msgs)

            # 5) Per-shard max_bytes + total disk cap eviction with strictly monotonic part numbering
            with patch.dict(
                os.environ,
                {
                    "CLAW_VIEW_OPS_LOG_MAX_BYTES": "1024",
                    "CLAW_VIEW_OPS_LOG_MAX_TOTAL_BYTES": "3072",
                },
                clear=False,
            ):
                base_dt = t_day12 + timedelta(hours=3)
                for idx in range(12):
                    self._emit_at(h3, base_dt + timedelta(seconds=idx), f"burst-{idx:02d}-" + ("x" * 450))
                snap = read_ops_logs(limit=50)
                self.assertLessEqual(snap["total_size_bytes"], 3072)
                self.assertFalse(legacy_recent.exists())
                burst_msgs = [item["message"] for item in snap["items"] if item["message"].startswith("burst-")]
                # Newest entries preserved in strict reverse-chronological order
                self.assertTrue(burst_msgs[0].startswith("burst-11-"))
                indices = [int(m.split("-")[1]) for m in burst_msgs]
                self.assertEqual(indices, sorted(indices, reverse=True))

    def test_unhandled_500_writes_exception_and_traceback_to_ops_logs(self):
        admin = TestClient(app_module.app, raise_server_exceptions=False)
        login_admin(admin)

        with patch.object(self.store, "list_history", side_effect=RuntimeError("simulated pg failure")):
            resp = admin.get("/api/runs")
            self.assertEqual(resp.status_code, 500)

        logs_resp = admin.get("/api/admin/logs", params={"level": "ERROR", "component": "API"})
        self.assertEqual(logs_resp.status_code, 200, logs_resp.text)
        err_items = [
            item
            for item in logs_resp.json()["items"]
            if item.get("event") == "http_request" and item.get("status_code") == 500
        ]
        self.assertGreaterEqual(len(err_items), 1)
        latest = err_items[0]
        self.assertEqual(latest.get("error_type"), "RuntimeError")
        self.assertIn("simulated pg failure", latest.get("exception", ""))
        self.assertIsInstance(latest.get("traceback"), list)
        self.assertGreater(len(latest["traceback"]), 0)

    def test_zero_degree_and_central_runs_share_cross_store_queue_wait_via_api(self):
        alice = TestClient(app_module.app)
        admin = TestClient(app_module.app)
        login_user(alice, "alice")
        login_admin(admin)
        self.queue.max_concurrent_runs = 1

        # Alice's central run is actively processing with calibrated timing (10 remaining pts @ 15s = 150s)
        r_central = alice.post(
            "/api/runs",
            files={"pdf": ("alice-active.pdf", b"%PDF-1.4\nalice active drawing", "application/pdf")},
        )
        self.assertEqual(r_central.status_code, 200, r_central.text)
        central_run_id = r_central.json()["run_id"]
        now = app_module.utc_now() if hasattr(app_module, "utc_now") else "2026-12-30T07:00:00+00:00"
        with self.store.transaction(run_id=central_run_id) as db:
            db.execute(
                "UPDATE runs SET status = 'processing', attempt_id = 1, plan_ready = 1, total_pages = 2, estimated_points = 22 WHERE id = ?",
                (central_run_id,),
            )
            db.execute(
                """INSERT INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       preprocess_seconds, page_count, completed_points
                   ) VALUES (?, 1, 1, 1, ?, ?, 4.0, 2, 12)""",
                (central_run_id, now, now),
            )
            for idx in range(22):
                db.execute(
                    "INSERT INTO inspection_points(run_id, page_index, candidate_key, state) VALUES (?, 1, ?, ?)",
                    (central_run_id, f"k_{idx}", "completed" if idx < 12 else "pending"),
                )
            db.execute(
                "INSERT INTO inspection_timing(run_id, completed_in_attempt, sample_tick, seconds_per_point) VALUES (?, 12, 100.0, 15.0)",
                (central_run_id,),
            )

        # Admin starts a 0-degree test run -> stored in GUEST_STORE, queued behind Alice's central run
        r_zero = admin.post(
            "/api/runs",
            files={"pdf": ("zero-queued.pdf", b"%PDF-1.4\nzero test drawing", "application/pdf")},
            data={"zero_degree_test": "true"},
        )
        self.assertEqual(r_zero.status_code, 200, r_zero.text)
        zero_run_id = r_zero.json()["run_id"]
        self.assertIsNone(self.store.get_run(zero_run_id))

        # GET /api/runs/{zero_run_id} MUST report cross-store queue wait (150s) and never leak central filename
        snap_zero = admin.get(f"/api/runs/{zero_run_id}")
        self.assertEqual(snap_zero.status_code, 200, snap_zero.text)
        body_zero = snap_zero.json()
        self.assertEqual(body_zero["status"], "queued")
        self.assertEqual(body_zero["queue_position"], 1)
        self.assertEqual(body_zero["queue_wait"]["ahead_active"], 1)
        self.assertEqual(body_zero["queue_wait"]["ahead_queued"], 0)
        self.assertEqual(body_zero["queue_wait"]["available_slots"], 0)
        self.assertEqual(body_zero["queue_wait"]["estimated_seconds"], 150)
        self.assertEqual(body_zero["queue_wait"]["basis"], "live")
        self.assertNotIn("alice-active.pdf", snap_zero.text)
        self.assertNotIn(central_run_id, snap_zero.text)

        # Symmetric: when 0-degree test occupies slot and a central run queues behind it, central sees wait too!
        self.store.update_run(central_run_id, status="completed")
        with self.store.transaction(run_id=central_run_id) as db:
            db.execute("UPDATE run_attempts SET finished_at = ?, result = 'completed' WHERE run_id = ?", (now, central_run_id))
        with self.guest_store.transaction(run_id=zero_run_id) as db:
            db.execute(
                "UPDATE runs SET status = 'processing', attempt_id = 1, plan_ready = 1, total_pages = 1, estimated_points = 16 WHERE id = ?",
                (zero_run_id,),
            )
            db.execute(
                """INSERT INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       preprocess_seconds, page_count, completed_points
                   ) VALUES (?, 1, 1, 1, ?, ?, 3.0, 1, 12)""",
                (zero_run_id, now, now),
            )
            for idx in range(16):
                db.execute(
                    "INSERT INTO inspection_points(run_id, page_index, candidate_key, state) VALUES (?, 1, ?, ?)",
                    (zero_run_id, f"z_{idx}", "completed" if idx < 12 else "pending"),
                )
            db.execute(
                "INSERT INTO inspection_timing(run_id, completed_in_attempt, sample_tick, seconds_per_point) VALUES (?, 12, 100.0, 20.0)",
                (zero_run_id,),
            )

        r_central2 = alice.post(
            "/api/runs",
            files={"pdf": ("alice-second.pdf", b"%PDF-1.4\nalice second drawing", "application/pdf")},
        )
        self.assertEqual(r_central2.status_code, 200, r_central2.text)
        c2_id = r_central2.json()["run_id"]
        snap_c2 = alice.get(f"/api/runs/{c2_id}")
        self.assertEqual(snap_c2.status_code, 200, snap_c2.text)
        body_c2 = snap_c2.json()
        self.assertEqual(body_c2["queue_position"], 1)
        self.assertEqual(body_c2["queue_wait"]["ahead_active"], 1)
        self.assertEqual(body_c2["queue_wait"]["available_slots"], 0)
        self.assertEqual(body_c2["queue_wait"]["estimated_seconds"], 80)
        self.assertEqual(body_c2["queue_wait"]["basis"], "live")
        self.assertNotIn("zero-queued.pdf", snap_c2.text)
        self.assertNotIn(zero_run_id, snap_c2.text)


@unittest.skipUnless(
    os.environ.get("CLAW_VIEW_TEST_DATABASE_URL"),
    "Set CLAW_VIEW_TEST_DATABASE_URL to run PostgreSQL zero-degree test integration tests",
)
class PostgreSQLAdminZeroDegreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.guest_runs = self.root / "guest_runs"
        self.guest_runs.mkdir()
        self.ops_log_path = self.root / "logs" / "ops_runtime.jsonl"
        self.db_url = os.environ["CLAW_VIEW_TEST_DATABASE_URL"]
        self.hub = DocumentEventHub(self.db_url)
        self.store = ScanStore(self.root / "unused.sqlite3", "pg-test-backend", database_url=self.db_url, event_hub=self.hub)
        with self.store.transaction() as db:
            db.execute("TRUNCATE TABLE change_logs, active_refinements, page_progress, deleted_candidates, run_attempts, inspection_timing, inspection_points, crop_revisions, records, runs, user_documents, documents, auth_sessions, users RESTART IDENTITY CASCADE")
        self.guest_store = ScanStore(self.root / "guest.sqlite3", "pg-test-backend")
        self.queue = SimpleNamespace(
            thread=MagicMock(),
            stopping=MagicMock(),
            wakeup=MagicMock(),
            prescan_wakeup=MagicMock(),
            max_concurrent_runs=2,
        )
        self.queue.thread.is_alive.return_value = True
        self.queue.stopping.is_set.return_value = False
        self.env_patch = patch.dict(
            os.environ,
            {"CLAW_VIEW_OPS_LOG_PATH": str(self.ops_log_path), "CLAW_VIEW_OPS_LOG_ENABLED": "true"},
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        for p in (
            patch.object(app_module, "STORE", self.store),
            patch.object(app_module, "GUEST_STORE", self.guest_store),
            patch.object(app_module, "EVENT_HUB", self.hub),
            patch.object(app_module, "DATA_DIR", self.root),
            patch.object(app_module, "RUNS_DIR", self.runs),
            patch.object(app_module, "GUEST_RUNS_DIR", self.guest_runs),
            patch.object(app_module, "TASK_QUEUE", self.queue),
            patch.object(app_module, "stage1_pending", return_value=0),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.store.close)

    def test_pg_zero_degree_isolation_and_delete_lock(self):
        payload = b"%PDF-1.4\npg15 zero degree test drawing"
        alice = TestClient(app_module.app)
        admin = TestClient(app_module.app)
        login_user(alice, "alice")
        admin.headers.update(auth_headers(admin, username="admin", user="member"))

        r1 = alice.post("/api/runs", files={"pdf": ("pg-a.pdf", payload, "application/pdf")})
        self.assertEqual(r1.status_code, 200, r1.text)
        run1 = r1.json()["run_id"]
        doc1 = r1.json()["document_id"]
        self.store.update_run(run1, status="completed")

        # Admin normal upload matches SHA-256 identically to normal user
        r_same = admin.post("/api/runs", files={"pdf": ("pg-admin-same.pdf", payload, "application/pdf")})
        self.assertEqual(r_same.status_code, 200, r_same.text)
        self.assertTrue(r_same.json()["restored"])
        self.assertEqual(r_same.json()["run_id"], run1)

        # Admin zero-degree upload never touches PostgreSQL
        r_zero = admin.post(
            "/api/runs",
            files={"pdf": ("pg-admin-zero.pdf", payload, "application/pdf")},
            data={"zero_degree_test": "true"},
        )
        self.assertEqual(r_zero.status_code, 200, r_zero.text)
        self.assertTrue(r_zero.json()["zero_degree_test"])
        self.assertFalse(r_zero.json()["is_shared"])
        zero_run = r_zero.json()["run_id"]
        self.assertIsNone(self.store.get_run(zero_run))
        self.assertIsNotNone(self.guest_store.get_run(zero_run))

        # Central DB delete locked for all roles
        self.assertEqual(admin.delete(f"/api/admin/documents/{doc1}").status_code, 403)
        self.assertEqual(admin.delete(f"/api/runs/{run1}").status_code, 403)
        self.assertIsNotNone(self.store.get_run(run1))

        logs = admin.get("/api/admin/logs", params={"q": "pg-admin-zero.pdf"})
        self.assertEqual(logs.status_code, 200, logs.text)
        self.assertTrue(
            any(item["event"] == "admin_zero_degree_test" and item.get("zero_degree_test") is True for item in logs.json()["items"])
        )

    def test_pg_zero_degree_cross_store_queue_wait_estimation(self):
        alice = TestClient(app_module.app)
        admin = TestClient(app_module.app)
        login_user(alice, "alice")
        login_admin(admin)
        self.queue.max_concurrent_runs = 1

        # Active central PostgreSQL run (8 remaining points @ 10s/pt = 80s)
        r_pg = alice.post(
            "/api/runs",
            files={"pdf": ("pg-busy.pdf", b"%PDF-1.4\npg busy drawing", "application/pdf")},
        )
        self.assertEqual(r_pg.status_code, 200, r_pg.text)
        pg_run_id = r_pg.json()["run_id"]
        now = "2026-12-30T07:00:00+00:00"
        with self.store.transaction(run_id=pg_run_id) as db:
            db.execute(
                "UPDATE runs SET status = 'processing', attempt_id = 1, plan_ready = 1, total_pages = 2, estimated_points = 20 WHERE id = ?",
                (pg_run_id,),
            )
            db.execute(
                """INSERT INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       preprocess_seconds, page_count, completed_points
                   ) VALUES (?, 1, 1, 1, ?, ?, 5.0, 2, 12)""",
                (pg_run_id, now, now),
            )
            for idx in range(20):
                db.execute(
                    "INSERT INTO inspection_points(run_id, page_index, candidate_key, state) VALUES (?, 1, ?, ?)",
                    (pg_run_id, f"p_{idx}", "completed" if idx < 12 else "pending"),
                )
            db.execute(
                "INSERT INTO inspection_timing(run_id, completed_in_attempt, sample_tick, seconds_per_point) VALUES (?, 12, 100.0, 10.0)",
                (pg_run_id,),
            )

        # Admin uploads 0-degree test PDF (isolated SQLite) while PG run is active
        r_zero = admin.post(
            "/api/runs",
            files={"pdf": ("pg-zero-wait.pdf", b"%PDF-1.4\npg zero wait test", "application/pdf")},
            data={"zero_degree_test": "true"},
        )
        self.assertEqual(r_zero.status_code, 200, r_zero.text)
        zero_run_id = r_zero.json()["run_id"]
        self.assertIsNone(self.store.get_run(zero_run_id))

        snap = admin.get(f"/api/runs/{zero_run_id}")
        self.assertEqual(snap.status_code, 200, snap.text)
        body = snap.json()
        self.assertEqual(body["status"], "queued")
        self.assertEqual(body["queue_position"], 1)
        self.assertEqual(body["queue_wait"]["ahead_active"], 1)
        self.assertEqual(body["queue_wait"]["ahead_queued"], 0)
        self.assertEqual(body["queue_wait"]["available_slots"], 0)
        self.assertEqual(body["queue_wait"]["estimated_seconds"], 80)
        self.assertEqual(body["queue_wait"]["basis"], "live")
        self.assertNotIn("pg-busy.pdf", snap.text)
        self.assertNotIn(pg_run_id, snap.text)


if __name__ == "__main__":
    unittest.main()
