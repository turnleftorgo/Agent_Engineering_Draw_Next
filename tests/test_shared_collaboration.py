"""End-to-end tests for URL/JWT auth, physical guest isolation, shared SHA-256
dedup, History, field/metadata/crop 409 conflicts, change logs, Admin restore,
SSE event delivery, credential isolation, and PostgreSQL integration.
"""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import uuid

from fastapi.testclient import TestClient
from PIL import Image

import web_backend.app as app_module
from web_backend.auth import decode_and_verify_jwt, parse_groups
from web_backend.orchestrator import _worker_environment, build_pipeline_command
from web_backend.postgres import DocumentEventHub, _bind_markers
from web_backend.store import ScanStore


def _make_hs256_jwt(payload: dict, secret: str) -> str:
    def b64(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    h = b64({"alg": "HS256", "typ": "JWT"})
    p = b64(payload)
    sig = hmac.new(secret.encode("utf-8"), f"{h}.{p}".encode("ascii"), hashlib.sha256).digest()
    s = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
    return f"{h}.{p}.{s}"


def _fake_queue():
    q = SimpleNamespace(
        thread=MagicMock(),
        stopping=MagicMock(),
        wakeup=MagicMock(),
        prescan_wakeup=MagicMock(),
        max_concurrent_runs=1,
    )
    q.thread.is_alive.return_value = True
    q.stopping.is_set.return_value = False
    return q


class SharedCollaborationApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.runs_dir = self.root / "runs"
        self.guest_runs_dir = self.root / "guest_runs"
        self.runs_dir.mkdir(parents=True)
        self.guest_runs_dir.mkdir(parents=True)
        self.hub = DocumentEventHub(None, debounce_seconds=0.0)
        self.central_store = ScanStore(
            self.root / "central.sqlite3", "backend-1", event_hub=self.hub
        )
        self.guest_store = ScanStore(self.root / "guest.sqlite3", "backend-1")
        self.addCleanup(self.central_store.close)
        self.addCleanup(self.guest_store.close)
        self.queue = _fake_queue()

        self.enterContext(patch.object(app_module, "DATA_DIR", self.root))
        self.enterContext(patch.object(app_module, "RUNS_DIR", self.runs_dir))
        self.enterContext(patch.object(app_module, "GUEST_RUNS_DIR", self.guest_runs_dir))
        self.enterContext(patch.object(app_module, "STORE", self.central_store))
        self.enterContext(patch.object(app_module, "GUEST_STORE", self.guest_store))
        self.enterContext(patch.object(app_module, "EVENT_HUB", self.hub))
        self.enterContext(patch.object(app_module, "TASK_QUEUE", self.queue))

    def _new_client(self, entry: dict | None = None) -> tuple[TestClient, dict]:
        client = TestClient(app_module.app)
        self.addCleanup(client.close)
        res = client.post("/api/auth/session", json=entry or {})
        self.assertEqual(res.status_code, 200, res.text)
        identity = res.json()
        client.headers.update({"X-Claw-Context": identity["context_id"]})
        return client, identity

    def _seed_record(self, store: ScanStore, run_id: str, run_dir: Path, key: str = "k1", fai: str = "12") -> str:
        page_path = run_dir / "pages" / "page-1.png"
        crop_path = run_dir / "crops" / f"{key}.png"
        page_path.parent.mkdir(parents=True, exist_ok=True)
        crop_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (200, 150), "white").save(page_path)
        Image.new("RGB", (60, 40), "white").save(crop_path)
        store.update_run(run_id, status="processing", total_pages=1, current_page=1)
        store.prepare_inspection(run_id, [(1, key)])
        rec_id = store.upsert_refined_record(
            run_id,
            {
                "page_index": 1,
                "candidate_key": key,
                "fai_number": fai,
                "spc_code": "A",
                "page_width": 200,
                "page_height": 150,
                "final_bbox_full_image": [10, 10, 70, 50],
                "refined_crop_path_absolute": str(crop_path),
                "page_image": str(page_path),
                "status": "finished",
            },
        )
        store.update_run(run_id, status="completed")
        assert rec_id
        return rec_id

    def test_query_and_jwt_authentication_with_real_upstream_shapes(self) -> None:
        # 1) Exact upstream query-parameter identity format
        client, ident = self._new_client(
            {
                "username": "admin",
                "display_name": "Administrator",
                "email": "mceg-mac1-abay@mail.foxconn.com",
                "groups": "EBR%2CEmailTest%2Cadmin%2C%E6%B7%B1%E5%9C%B3%E5%B7%A5%E7%A8%8B%E6%8A%80%E8%A1%93%E4%B8%AD%E5%BF%83",
                "user": "admin",
                "theme": "light",
            }
        )
        self.assertFalse(ident["is_guest"])
        self.assertTrue(ident["is_admin"])
        self.assertEqual(ident["username"], "admin")
        self.assertEqual(ident["display_name"], "Administrator")
        self.assertEqual(ident["theme"], "light")
        self.assertIn("深圳工程技術中心", ident["groups"])
        self.assertEqual(client.get("/api/auth/me").status_code, 200)

        # Cross-tab context mismatch is rejected with 401
        self.assertEqual(
            client.get("/api/auth/me", headers={"X-Claw-Context": "wrong-ctx"}).status_code,
            401,
        )

        # Refresh without URL params reuses existing valid session cookie
        refreshed = client.post("/api/auth/session", json={})
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.json()["username"], "admin")
        self.assertEqual(refreshed.json()["context_id"], ident["context_id"])
        self.assertEqual(refreshed.json()["theme"], "light")

        # Logout revokes session
        self.assertEqual(client.post("/api/auth/logout").status_code, 200)
        self.assertEqual(client.get("/api/auth/me").status_code, 401)

        # 2) Valid HS256 JWT without exp + URL-encoded groups
        secret = "unit-test-jwt-secret-key-minimum-32-bytes-long"
        jwt_token = _make_hs256_jwt(
            {
                "username": "alice",
                "display_name": "Alice Chen",
                "email": "alice@example.com",
                "groups": "EBR%2C%E6%B7%B1%E5%9C%B3%E5%B7%A5%E7%A8%8B%E6%8A%80%E8%A1%93%E4%B8%AD%E5%BF%83",
                "user": "member",
                "theme": "dark",
            },
            secret,
        )
        with patch.dict(os.environ, {"CLAW_VIEW_JWT_SECRET": secret, "CLAW_VIEW_JWT_ALGORITHM": "HS256"}):
            jwt_client, jwt_ident = self._new_client({"jwt": jwt_token, "theme": "light"})
            self.assertFalse(jwt_ident["is_guest"])
            self.assertFalse(jwt_ident["is_admin"])
            self.assertEqual(jwt_ident["username"], "alice")
            self.assertEqual(jwt_ident["theme"], "dark")
            self.assertIn("深圳工程技術中心", jwt_ident["groups"])
            self.assertEqual(jwt_ident["auth_source"], "jwt")

            # Invalid / tampered / empty / expired JWT must fail explicitly (401), NEVER downgrade to guest!
            bad_client = TestClient(app_module.app)
            self.addCleanup(bad_client.close)
            self.assertEqual(bad_client.post("/api/auth/session", json={"jwt": jwt_token + "x"}).status_code, 401)
            self.assertEqual(bad_client.post("/api/auth/session", json={"jwt": ""}).status_code, 401)
            expired = _make_hs256_jwt({"username": "alice", "exp": int(time.time()) - 120}, secret)
            self.assertEqual(bad_client.post("/api/auth/session", json={"jwt": expired}).status_code, 401)
            alg_none_header = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
            alg_none_payload = base64.urlsafe_b64encode(b'{"username":"admin","user":"admin"}').rstrip(b"=").decode()
            self.assertEqual(
                bad_client.post("/api/auth/session", json={"jwt": f"{alg_none_header}.{alg_none_payload}."}).status_code,
                401,
            )

    def test_theme_only_entry_survives_refresh_without_changing_identity(self) -> None:
        for entry in ({"username": "alice"}, {}):
            with self.subTest(entry=entry):
                client, original = self._new_client({**entry, "theme": "dark"})
                expected = {**original, "theme": "light"}
                for payload in ({"theme": " Light "}, {}, {"theme": "invalid"}):
                    response = client.post("/api/auth/session", json=payload)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json(), expected)
                self.assertEqual(client.get("/api/auth/me").json(), expected)

    def test_guest_is_physically_isolated_from_central_database(self) -> None:
        pdf_bytes = b"%PDF-1.4\nshared drawing bytes"

        # Alice uploads to central DB and edits a record
        alice, _ = self._new_client({"username": "alice", "user": "member"})
        up = alice.post("/api/runs", files={"pdf": ("source 100.pdf", pdf_bytes, "application/pdf")})
        self.assertEqual(up.status_code, 200, up.text)
        alice_run_id = up.json()["run_id"]
        rec_id = self._seed_record(self.central_store, alice_run_id, self.runs_dir / alice_run_id)
        patch_res = alice.patch(
            f"/api/runs/{alice_run_id}/records/{rec_id}",
            json={"field": "nominal", "value": "15.5", "expected_version": 0},
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.text)

        # Guest uploads the EXACT SAME PDF -> NEVER hits central DB, NEVER writes to central DB!
        guest1, g1_ident = self._new_client({})
        self.assertTrue(g1_ident["is_guest"])
        self.assertEqual(guest1.get("/api/runs").json()["items"], [])

        g_up = guest1.post("/api/runs", files={"pdf": ("guest_copy.pdf", pdf_bytes, "application/pdf")})
        self.assertEqual(g_up.status_code, 200, g_up.text)
        g_body = g_up.json()
        self.assertTrue(g_body["is_guest"])
        self.assertFalse(g_body["restored"])
        self.assertNotEqual(g_body["run_id"], alice_run_id)

        # Guest run lives ONLY in GUEST_STORE & GUEST_RUNS_DIR
        self.assertIsNotNone(self.guest_store.get_run(g_body["run_id"]))
        self.assertIsNone(self.central_store.get_run(g_body["run_id"]))
        self.assertTrue((self.guest_runs_dir / g_body["run_id"] / "source.pdf").is_file())

        # Guest can work on own run (edit, export) and History stays empty
        g_rec_id = self._seed_record(self.guest_store, g_body["run_id"], self.guest_runs_dir / g_body["run_id"])
        self.assertEqual(
            guest1.patch(
                f"/api/runs/{g_body['run_id']}/records/{g_rec_id}",
                json={"field": "nominal", "value": "99.9"},
            ).status_code,
            200,
        )
        self.assertEqual(guest1.get(f"/api/runs/{g_body['run_id']}/export.xlsx").status_code, 200)
        self.assertEqual(guest1.get("/api/runs").json()["items"], [])
        # Central DB record is completely untouched
        self.assertEqual(self.central_store.get_record(alice_run_id, rec_id)["nominal"], "15.5")

        # Guest CANNOT read/edit Alice's central run or another guest's run
        self.assertEqual(guest1.get(f"/api/runs/{alice_run_id}").status_code, 404)
        guest2, _ = self._new_client({})
        self.assertEqual(guest2.get(f"/api/runs/{g_body['run_id']}").status_code, 404)

    def test_global_sha256_sharing_history_permissions_and_per_user_exports(self) -> None:
        pdf_bytes = b"%PDF-1.4\nenterprise shared drawing"

        alice, _ = self._new_client({"username": "alice", "display_name": "Alice", "user": "member"})
        bob, _ = self._new_client({"username": "bob", "display_name": "Bob", "user": "member"})
        charlie, _ = self._new_client({"username": "charlie", "display_name": "Charlie", "user": "member"})
        admin, _ = self._new_client({"username": "admin", "display_name": "Administrator", "user": "admin"})

        # Alice uploads first
        r1 = alice.post("/api/runs", files={"pdf": ("source 100.pdf", pdf_bytes, "application/pdf")})
        self.assertEqual(r1.status_code, 200)
        self.assertFalse(r1.json()["restored"])
        run_id = r1.json()["run_id"]
        doc_id = r1.json()["document_id"]
        rec_id = self._seed_record(self.central_store, run_id, self.runs_dir / run_id, fai="12")

        # Alice edits nominal -> 15.5
        self.assertEqual(
            alice.patch(
                f"/api/runs/{run_id}/records/{rec_id}",
                json={"field": "nominal", "value": "15.5", "expected_version": 0},
            ).status_code,
            200,
        )

        # Charlie has NOT uploaded this file -> 403 forbidden!
        self.assertEqual(charlie.get(f"/api/runs/{run_id}").status_code, 403)
        self.assertEqual(charlie.get(f"/api/runs/{run_id}/pages/1").status_code, 403)

        # Bob uploads the SAME PDF with a different filename -> reuses shared run & sees Alice's edit!
        r2 = bob.post("/api/runs", files={"pdf": ("Drawing A.pdf", pdf_bytes, "application/pdf")})
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["restored"])
        self.assertEqual(r2.json()["run_id"], run_id)

        bob_snap = bob.get(f"/api/runs/{run_id}").json()
        self.assertEqual(bob_snap["pdf_name"], "Drawing A.pdf")
        self.assertEqual(bob_snap["records"][0]["nominal"], "15.5")
        self.assertNotIn("last_modified_by", bob_snap["records"][0])

        # Each user's export filename matches their own uploaded filename
        alice_xlsx = alice.get(f"/api/runs/{run_id}/export.xlsx")
        bob_xlsx = bob.get(f"/api/runs/{run_id}/export.xlsx")
        self.assertIn("source_100_inspection.xlsx", alice_xlsx.headers["content-disposition"])
        self.assertIn("Drawing_A_inspection.xlsx", bob_xlsx.headers["content-disposition"])

        # History visibility: Alice sees only her row, Bob sees only his row, Admin sees BOTH + filter!
        alice_hist = alice.get("/api/runs").json()
        self.assertEqual(len(alice_hist["items"]), 1)
        self.assertEqual(alice_hist["items"][0]["pdf_name"], "source 100.pdf")
        self.assertIsNone(alice_hist["items"][0]["owner_username"])

        admin_hist = admin.get("/api/runs").json()
        self.assertEqual(admin_hist["total"], 2)
        self.assertEqual({item["owner_username"] for item in admin_hist["items"]}, {"alice", "bob"})
        filtered = admin.get("/api/runs?owner=bob").json()
        self.assertEqual(len(filtered["items"]), 1)
        self.assertEqual(filtered["items"][0]["pdf_name"], "Drawing A.pdf")

        # Shared cancel: non-admin with multiple users detaches instead of cancelling shared job
        self.central_store.update_run(run_id, status="processing")
        detach = bob.post(f"/api/runs/{run_id}/cancel")
        self.assertEqual(detach.status_code, 200)
        self.assertEqual(detach.json()["status"], "detached")
        self.assertEqual(self.central_store.get_run(run_id)["status"], "processing")

        # Non-admin cannot DELETE /api/runs/{id}
        self.assertEqual(bob.delete(f"/api/runs/{run_id}").status_code, 403)

        # Personal History removal hides only Alice's link; Bob & central shared data remain intact!
        self.assertEqual(alice.delete(f"/api/history/{doc_id}").status_code, 200)
        self.assertEqual(alice.get("/api/runs").json()["total"], 0)
        self.assertEqual(alice.get(f"/api/runs/{run_id}").status_code, 403)
        self.assertEqual(bob.get(f"/api/runs/{run_id}").status_code, 200)
        self.assertEqual(bob.get(f"/api/runs/{run_id}").json()["records"][0]["nominal"], "15.5")

    def test_concurrent_field_versions_409_conflict_verify_and_admin_restore(self) -> None:
        pdf_bytes = b"%PDF-1.4\nconflict test drawing"
        alice, _ = self._new_client({"username": "alice", "user": "member"})
        bob, _ = self._new_client({"username": "bob", "user": "member"})
        admin, _ = self._new_client({"username": "admin", "user": "admin"})

        run_id = alice.post("/api/runs", files={"pdf": ("part.pdf", pdf_bytes, "application/pdf")}).json()["run_id"]
        doc_id = self.central_store.get_run(run_id)["document_id"]
        bob.post("/api/runs", files={"pdf": ("part_bob.pdf", pdf_bytes, "application/pdf")})
        rec_id = self._seed_record(self.central_store, run_id, self.runs_dir / run_id, fai="36")

        # Different fields concurrently -> BOTH succeed
        self.assertEqual(
            alice.patch(
                f"/api/runs/{run_id}/records/{rec_id}",
                json={"field": "nominal", "value": "15.5", "expected_version": 0},
            ).status_code,
            200,
        )
        self.assertEqual(
            bob.patch(
                f"/api/runs/{run_id}/records/{rec_id}",
                json={"field": "usl", "value": "+0.1", "expected_version": 0},
            ).status_code,
            200,
        )

        # Same field with stale version 0 -> structured HTTP 409!
        conflict = bob.patch(
            f"/api/runs/{run_id}/records/{rec_id}",
            json={"field": "nominal", "value": "16.0", "expected_version": 0},
        )
        self.assertEqual(conflict.status_code, 409)
        body = conflict.json()
        self.assertEqual(body["code"], "version_conflict")
        self.assertEqual(body["field"], "nominal")
        self.assertEqual(body["current_value"], "15.5")
        self.assertEqual(body["current_version"], 1)

        # Confirm overwrite using latest version -> succeeds!
        overwrite = bob.patch(
            f"/api/runs/{run_id}/records/{rec_id}",
            json={"field": "nominal", "value": "16.0", "expected_version": 1},
        )
        self.assertEqual(overwrite.status_code, 200)
        self.assertEqual(overwrite.json()["nominal"], "16.0")

        # Metadata conflict detection
        self.assertEqual(
            alice.patch(
                f"/api/runs/{run_id}/metadata",
                json={"field": "project", "value": "P1", "expected_version": 0},
            ).status_code,
            200,
        )
        meta_conflict = bob.patch(
            f"/api/runs/{run_id}/metadata",
            json={"field": "project", "value": "P2", "expected_version": 0},
        )
        self.assertEqual(meta_conflict.status_code, 409)
        self.assertEqual(meta_conflict.json()["current_value"], "P1")

        # Verification status toggles to verified, then auto-downgrades to partial on next edit
        ver = alice.post(f"/api/runs/{run_id}/verify", json={"status": "verified"})
        self.assertEqual(ver.status_code, 200)
        self.assertEqual(ver.json()["verification_status"], "verified")
        self.assertEqual(
            bob.patch(
                f"/api/runs/{run_id}/records/{rec_id}",
                json={"field": "lsl", "value": "-0.1", "expected_version": 0},
            ).status_code,
            200,
        )
        self.assertEqual(alice.get(f"/api/runs/{run_id}").json()["verification_status"], "partial")

        # Non-admin cannot view or restore change logs
        self.assertEqual(alice.get(f"/api/runs/{run_id}/changes").status_code, 403)

        # Admin views change logs and restores nominal from 16.0 back to 15.5
        changes = admin.get(f"/api/runs/{run_id}/changes").json()["items"]
        nominal_overwrite = next(
            c for c in changes if c["action"] == "field_update" and c["field_name"] == "nominal" and c["after_value"] == "16.0"
        )
        restored = admin.post(f"/api/runs/{run_id}/changes/{nominal_overwrite['id']}/restore")
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(admin.get(f"/api/runs/{run_id}").json()["records"][0]["nominal"], "15.5")

        # Delete row -> Admin restores deleted row from snapshot!
        self.assertEqual(alice.delete(f"/api/runs/{run_id}/records/{rec_id}").status_code, 200)
        self.assertEqual(len(admin.get(f"/api/runs/{run_id}").json()["records"]), 0)
        changes_after_del = admin.get(f"/api/runs/{run_id}/changes").json()["items"]
        del_log = next(c for c in changes_after_del if c["action"] == "record_delete")
        restore_del = admin.post(f"/api/runs/{run_id}/changes/{del_log['id']}/restore")
        self.assertEqual(restore_del.status_code, 200, restore_del.text)
        restored_records = admin.get(f"/api/runs/{run_id}").json()["records"]
        self.assertEqual(len(restored_records), 1)
        self.assertEqual(restored_records[0]["nominal"], "15.5")

        # Central shared document & run deletion is locked for all roles (including Admin)
        self.assertEqual(alice.delete(f"/api/admin/documents/{doc_id}").status_code, 403)
        self.assertEqual(admin.delete(f"/api/admin/documents/{doc_id}").status_code, 403)
        self.assertEqual(admin.delete(f"/api/runs/{run_id}").status_code, 403)
        self.assertIsNotNone(self.central_store.get_run(run_id))

    def test_crop_update_history_switch_conflict_and_restore(self) -> None:
        pdf_bytes = b"%PDF-1.4\ncrop adjustment collaboration test"
        alice, _ = self._new_client({"username": "alice", "user": "member"})
        bob, _ = self._new_client({"username": "bob", "user": "member"})
        admin, _ = self._new_client({"username": "admin", "user": "admin"})
        guest, _ = self._new_client({})

        run_id = alice.post("/api/runs", files={"pdf": ("crop-a.pdf", pdf_bytes, "application/pdf")}).json()["run_id"]
        bob.post("/api/runs", files={"pdf": ("crop-b.pdf", pdf_bytes, "application/pdf")})
        rec_id = self._seed_record(self.central_store, run_id, self.runs_dir / run_id, fai="10")

        with patch.object(app_module, "_queue_extraction_safely", return_value=False):
            # Alice adjusts crop (initial row_version=1 -> 2)
            r_alice = alice.put(
                f"/api/runs/{run_id}/records/{rec_id}/crop",
                json={"bbox": [12, 12, 95, 75], "expected_row_version": 1},
            )
            self.assertEqual(r_alice.status_code, 200, r_alice.text)
            body_alice = r_alice.json()
            self.assertEqual(body_alice["effective_bbox"], [12, 12, 95, 75])
            self.assertEqual(body_alice["row_version"], 2)
            self.assertEqual(body_alice["crop_history_count"], 2)
            self.assertEqual(body_alice["active_crop_index"], 1)

            # Bob submits stale row_version=1 -> structured HTTP 409 conflict
            r_conflict = bob.put(
                f"/api/runs/{run_id}/records/{rec_id}/crop",
                json={"bbox": [5, 5, 110, 90], "expected_row_version": 1},
            )
            self.assertEqual(r_conflict.status_code, 409, r_conflict.text)
            self.assertEqual(r_conflict.json()["code"], "version_conflict")
            self.assertEqual(r_conflict.json()["field"], "crop")
            self.assertEqual(r_conflict.json()["current_version"], 2)

            # Bob retries with current row_version=2 -> succeeds (row_version=3)
            r_bob = bob.put(
                f"/api/runs/{run_id}/records/{rec_id}/crop",
                json={"bbox": [5, 5, 110, 90], "expected_row_version": 2},
            )
            self.assertEqual(r_bob.status_code, 200, r_bob.text)
            self.assertEqual(r_bob.json()["row_version"], 3)
            self.assertEqual(r_bob.json()["crop_history_count"], 3)
            self.assertEqual(r_bob.json()["active_crop_index"], 2)

            # Alice switches crop history back to initial model box (index=0, row_version=3 -> 4)
            r_hist = alice.post(
                f"/api/runs/{run_id}/records/{rec_id}/crop/history",
                json={"index": 0, "expected_row_version": 3},
            )
            self.assertEqual(r_hist.status_code, 200, r_hist.text)
            self.assertEqual(r_hist.json()["active_crop_index"], 0)
            self.assertEqual(r_hist.json()["effective_bbox"], [10, 10, 70, 50])
            self.assertEqual(r_hist.json()["row_version"], 4)

            # Stale crop history switch -> 409 conflict
            r_hist_conflict = bob.post(
                f"/api/runs/{run_id}/records/{rec_id}/crop/history",
                json={"index": 1, "expected_row_version": 3},
            )
            self.assertEqual(r_hist_conflict.status_code, 409, r_hist_conflict.text)

            # Admin sees crop_update & crop_history_switch in change logs and can restore
            changes = admin.get(f"/api/runs/{run_id}/changes").json()["items"]
            crop_switch_log = next(c for c in changes if c["action"] == "crop_history_switch")
            self.assertEqual(crop_switch_log["actor_username"], "alice")
            r_restore = admin.post(f"/api/runs/{run_id}/changes/{crop_switch_log['id']}/restore")
            self.assertEqual(r_restore.status_code, 200, r_restore.text)
            self.assertEqual(
                admin.get(f"/api/runs/{run_id}").json()["records"][0]["effective_bbox"],
                [5, 5, 110, 90],
            )

            # Guest mode crop save & history switch (actor_username=None) also succeed
            g_run_id = guest.post(
                "/api/runs", files={"pdf": ("guest-crop.pdf", pdf_bytes, "application/pdf")}
            ).json()["run_id"]
            g_rec_id = self._seed_record(self.guest_store, g_run_id, self.guest_runs_dir / g_run_id, fai="20")
            g_put = guest.put(
                f"/api/runs/{g_run_id}/records/{g_rec_id}/crop",
                json={"bbox": [15, 15, 85, 65], "expected_row_version": 1},
            )
            self.assertEqual(g_put.status_code, 200, g_put.text)
            g_hist = guest.post(
                f"/api/runs/{g_run_id}/records/{g_rec_id}/crop/history",
                json={"index": 0, "expected_row_version": 2},
            )
            self.assertEqual(g_hist.status_code, 200, g_hist.text)

    def test_event_hub_fanout_sql_binding_and_worker_env_isolation(self) -> None:
        # SQL qmark binding safety
        sql = """SELECT '?' AS "?", '95%' AS pct, ? AS val -- ?\nWHERE x = ?"""
        self.assertEqual(
            _bind_markers(sql),
            """SELECT '?' AS "?", '95%%' AS pct, %s AS val -- ?\nWHERE x = %s""",
        )

        # Groups URL-decoding helper
        self.assertEqual(
            parse_groups("EBR%2CEmailTest%2Cadmin%2C%E6%B7%B1%E5%9C%B3%E5%B7%A5%E7%A8%8B%E6%8A%80%E8%A1%93%E4%B8%AD%E5%BF%83"),
            ("EBR", "EmailTest", "admin", "深圳工程技術中心"),
        )

        # Worker subprocess env strips DB/JWT secrets and does not expose API key in CLI args
        with patch.dict(
            os.environ,
            {
                "CLAW_VIEW_DATABASE_URL": "postgresql://user:pass@postgres:5432/claw_view",
                "CLAW_VIEW_JWT_SECRET": "super-secret",
                "CLAW_VIEW_API_KEY": "vlm-secret-key",
            },
        ):
            pdf_env = _worker_environment(model=False)
            model_env = _worker_environment(model=True)
            self.assertNotIn("CLAW_VIEW_DATABASE_URL", pdf_env)
            self.assertNotIn("CLAW_VIEW_JWT_SECRET", pdf_env)
            self.assertNotIn("CLAW_VIEW_API_KEY", pdf_env)
            self.assertNotIn("CLAW_VIEW_DATABASE_URL", model_env)
            self.assertNotIn("CLAW_VIEW_JWT_SECRET", model_env)
            self.assertEqual(model_env["LOCAL_VLM_API_KEY"], "vlm-secret-key")
            cmd = build_pipeline_command(Path("p.png"), Path("out"), Path("ev.jsonl"), 1, 1)
            self.assertNotIn("vlm-secret-key", cmd)

        # Event hub fans out committed edits without exposing actor usernames
        async def verify_hub():
            loop = asyncio.get_running_loop()
            q = self.hub.subscribe("run-sse", loop)
            try:
                self.hub.publish_local({"event": "record_updated", "run_id": "run-sse", "data_version": 5}, immediate=True)
                msg = await asyncio.wait_for(q.get(), timeout=2.0)
                self.assertEqual(msg["data_version"], 5)
            finally:
                self.hub.unsubscribe("run-sse", loop, q)

        asyncio.run(verify_hub())


@unittest.skipUnless(
    os.getenv("CLAW_VIEW_TEST_DATABASE_URL"),
    "requires an isolated PostgreSQL test service (CLAW_VIEW_TEST_DATABASE_URL)",
)
class PostgreSQLCentralIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        from psycopg import connect, sql
        from psycopg.conninfo import make_conninfo

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        schema = "claw_test_" + uuid.uuid4().hex
        admin_conn = connect(os.environ["CLAW_VIEW_TEST_DATABASE_URL"], autocommit=True)
        self.addCleanup(admin_conn.close)
        admin_conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        self.addCleanup(
            admin_conn.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
        )
        self.pg_url = make_conninfo(
            os.environ["CLAW_VIEW_TEST_DATABASE_URL"],
            options=f"-c search_path={schema}",
        )
        self.hub = DocumentEventHub(self.pg_url, debounce_seconds=0.05)
        self.store = ScanStore(self.root / "unused.sqlite3", "pg-backend", database_url=self.pg_url, event_hub=self.hub)
        self.addCleanup(self.store.close)
        self.addCleanup(self.hub.stop)
        self.assertTrue(self.store.is_postgres)
        self.assertFalse((self.root / "unused.sqlite3").exists())

    def test_concurrent_sha256_dedup_edits_history_and_pg_notify(self) -> None:
        digest = hashlib.sha256(b"%PDF-1.4\npg concurrent").hexdigest()

        def upload(user_idx: int):
            rid = f"run-{user_idx}"
            rdir = self.root / "runs" / rid
            rdir.mkdir(parents=True, exist_ok=True)
            pdf = rdir / "source.pdf"
            pdf.write_bytes(b"%PDF-1.4\npg concurrent")
            return self.store.register_or_match_document(
                sha256=digest,
                file_size=pdf.stat().st_size,
                relative_storage_path=f"runs/{rid}/source.pdf",
                uploaded_filename=f"drawing_{user_idx}.pdf",
                username=f"user_{user_idx}",
                new_run_id=rid,
                pdf_path=pdf,
                run_dir=rdir,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(upload, range(4)))

        winners = [r for r in results if not r[2]]
        self.assertEqual(len(winners), 1)
        shared_run_id = winners[0][1]["id"]
        self.assertTrue(all(r[1]["id"] == shared_run_id for r in results))

        # Admin sees all 4 user history records
        hist = self.store.list_history(username="admin", is_admin=True)
        self.assertEqual(hist["total"], 4)

        # Real PostgreSQL LISTEN/NOTIFY fires on committed manual edit
        self.hub.start()
        time.sleep(0.3)
        page_img = self.root / "p1.png"
        crop_img = self.root / "c1.png"
        Image.new("RGB", (100, 100), "white").save(page_img)
        Image.new("RGB", (40, 40), "white").save(crop_img)
        rec_id = self.store.upsert_refined_record(
            shared_run_id,
            {
                "page_index": 1,
                "candidate_key": "k1",
                "fai_number": "1",
                "page_width": 100,
                "page_height": 100,
                "final_bbox_full_image": [0, 0, 40, 40],
                "refined_crop_path_absolute": str(crop_img),
                "page_image": str(page_img),
                "status": "finished",
            },
        )

        async def verify_pg_notify():
            loop = asyncio.get_running_loop()
            q = self.hub.subscribe(shared_run_id, loop)
            try:
                self.store.update_record_fields(
                    shared_run_id,
                    rec_id,
                    {"nominal": "12.34"},
                    expected_versions={"nominal": 0},
                    actor_username="user_0",
                )
                msg = await asyncio.wait_for(q.get(), timeout=5.0)
                self.assertEqual(msg["run_id"], shared_run_id)
                self.assertGreater(msg["data_version"], 1)
            finally:
                self.hub.unsubscribe(shared_run_id, loop, q)

        asyncio.run(verify_pg_notify())


@unittest.skipUnless(
    os.getenv("CLAW_VIEW_TEST_DATABASE_URL"),
    "requires an isolated PostgreSQL test service (CLAW_VIEW_TEST_DATABASE_URL)",
)
class PostgreSQLFullApiIntegrationTests(SharedCollaborationApiTests):
    """Run the entire collaboration, auth, conflict, restore & guest-isolation API suite on real PostgreSQL 16."""

    def setUp(self) -> None:
        from psycopg import connect, sql
        from psycopg.conninfo import make_conninfo

        super().setUp()
        schema = "claw_api_test_" + uuid.uuid4().hex
        admin_conn = connect(os.environ["CLAW_VIEW_TEST_DATABASE_URL"], autocommit=True)
        self.addCleanup(admin_conn.close)
        admin_conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        self.addCleanup(
            admin_conn.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
        )
        pg_url = make_conninfo(
            os.environ["CLAW_VIEW_TEST_DATABASE_URL"],
            options=f"-c search_path={schema}",
        )
        self.pg_hub = DocumentEventHub(pg_url, debounce_seconds=0.0)
        self.pg_store = ScanStore(
            self.root / "unused_pg.sqlite3",
            "pg-api-backend",
            database_url=pg_url,
            event_hub=self.pg_hub,
        )
        self.addCleanup(self.pg_store.close)
        self.addCleanup(self.pg_hub.stop)
        self.central_store = self.pg_store
        self.hub = self.pg_hub
        self.enterContext(patch.object(app_module, "STORE", self.pg_store))
        self.enterContext(patch.object(app_module, "EVENT_HUB", self.pg_hub))
        self.assertTrue(self.pg_store.is_postgres)
        self.assertFalse((self.root / "unused_pg.sqlite3").exists())

