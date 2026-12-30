import random
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from web_backend.model_settings import ConcurrencySettings, load_concurrency_settings
from web_backend.queue_estimator import estimate_queue_wait, simulate_slot_wait
from web_backend.store import ScanStore, utc_now
from web_backend.task_queue import TaskQueue


def _reference_event_simulation(
    active_remaining: list[float],
    queued_durations: list[float],
    k: int,
) -> float:
    """Independent discrete-event reference simulator to cross-check min-heap math."""
    slots = [max(0.0, v) for v in active_remaining]
    while len(slots) < k:
        slots.append(0.0)
    while len(slots) > k:
        slots.remove(min(slots))
    now = 0.0
    for duration in queued_durations:
        earliest = min(slots)
        now = earliest
        idx = slots.index(earliest)
        slots[idx] = now + max(0.0, duration)
    return min(slots)


class ConcurrencySettingsTests(unittest.TestCase):
    def test_defaults_and_valid_values(self):
        default_cfg = load_concurrency_settings({})
        self.assertEqual(default_cfg, ConcurrencySettings(max_concurrent_runs=1))
        self.assertEqual(default_cfg.model_concurrency_limit, 3)

        for k in (1, 2, 3, 4):
            cfg = load_concurrency_settings({"CLAW_VIEW_MAX_CONCURRENT_RUNS": str(k)})
            self.assertEqual(cfg.max_concurrent_runs, k)
            self.assertEqual(cfg.model_concurrency_limit, k * 3)

    def test_invalid_values_raise_clear_error(self):
        for raw in ("", "   ", "0", "-1", "1.5", "abc", "true", "②"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    load_concurrency_settings({"CLAW_VIEW_MAX_CONCURRENT_RUNS": raw})


class QueueEstimatorAlgorithmTests(unittest.TestCase):
    def test_exact_k1_and_k4_examples(self):
        # K=1: active 5m + queued 10m + 8m + 12m = 35m
        self.assertAlmostEqual(simulate_slot_wait([300], [600, 480, 720], 1), 2100.0)
        # K=4: active [10, 20, 30, 40]m + queued [25, 5]m -> G starts at 25m
        self.assertAlmostEqual(
            simulate_slot_wait([600, 1200, 1800, 2400], [1500, 300], 4),
            1500.0,
        )
        # Free slot available directly for target run
        self.assertAlmostEqual(simulate_slot_wait([600, 1200], [300], 4), 0.0)
        # Two free slots consumed by two queued tasks ahead -> wait equals shorter queued task
        self.assertAlmostEqual(simulate_slot_wait([600, 1200], [300, 900], 4), 300.0)

    def test_randomized_crosscheck_k1_to_k4(self):
        rng = random.Random(20261229)
        for k in (1, 2, 3, 4):
            for _ in range(500):
                active_n = rng.randint(0, k)
                queued_n = rng.randint(0, 8)
                active = [rng.uniform(0.0, 2400.0) for _ in range(active_n)]
                queued = [rng.uniform(0.0, 2400.0) for _ in range(queued_n)]
                expected = _reference_event_simulation(active, queued, k)
                actual = simulate_slot_wait(active, queued, k)
                self.assertAlmostEqual(actual, expected, places=6)


class QueueEstimatorStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = ScanStore(self.root / "db.sqlite", "test-instance")

    def _create_run(self, run_id: str, created_at: str, *, status: str = "queued") -> None:
        run_dir = self.root / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        pdf = run_dir / "source.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        self.store.create_run(run_id, f"{run_id}.pdf", pdf, run_dir)
        with self.store.connect() as db:
            db.execute(
                "UPDATE runs SET created_at = ?, updated_at = ?, status = ? WHERE id = ?",
                (created_at, created_at, status, run_id),
            )

    def _seed_active_plan(
        self, run_id: str, *, total: int, completed: int, seconds_per_point: float | None,
        completed_in_attempt: int, preprocess_seconds: float | None = 5.0,
        metadata_seconds: float | None = 10.0, status: str = "processing",
    ) -> None:
        now = utc_now()
        with self.store.connect() as db:
            db.execute(
                "UPDATE runs SET status = ?, attempt_id = 1, plan_ready = 1, total_pages = 2, estimated_points = ? WHERE id = ?",
                (status, total, run_id),
            )
            db.execute(
                """INSERT OR REPLACE INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       preprocess_seconds, metadata_seconds, page_count, completed_points
                   ) VALUES (?, 1, 4, 4, ?, ?, ?, ?, 2, ?)""",
                (run_id, now, now, preprocess_seconds, metadata_seconds, completed_in_attempt),
            )
            for idx in range(total):
                state = "completed" if idx < completed else "pending"
                db.execute(
                    "INSERT INTO inspection_points(run_id, page_index, candidate_key, state) VALUES (?, 1, ?, ?)",
                    (run_id, f"pt_{idx}", state),
                )
            db.execute(
                """INSERT OR REPLACE INTO inspection_timing(run_id, completed_in_attempt, sample_tick, seconds_per_point)
                   VALUES (?, ?, 100.0, ?)""",
                (run_id, completed_in_attempt, seconds_per_point),
            )

    def test_k4_min_heap_estimate_with_live_calibrated_rates(self):
        # 4 active runs with remaining 10m, 20m, 30m, 40m (at 60s/pt)
        for idx, (rid, rem) in enumerate([("a", 10), ("b", 20), ("c", 30), ("d", 40)], start=1):
            self._create_run(rid, f"2026-01-01T00:00:0{idx}+00:00", status="processing")
            self._seed_active_plan(
                rid, total=rem + 12, completed=12, seconds_per_point=60.0, completed_in_attempt=12,
            )
        # Queued E (25m = 25 pts), F (5m = 5 pts), G (target)
        self._create_run("e", "2026-01-01T00:00:05+00:00")
        self.store.set_prescan_result("e", 25, 2)
        self._create_run("f", "2026-01-01T00:00:06+00:00")
        self.store.set_prescan_result("f", 5, 1)
        self._create_run("g", "2026-01-01T00:00:07+00:00")

        snapshot = self.store.get_run_snapshot("g", max_concurrent_runs=4)
        wait = snapshot["queue_wait"]
        self.assertEqual(wait["ahead_active"], 4)
        self.assertEqual(wait["ahead_queued"], 2)
        self.assertEqual(wait["ahead_total"], 6)
        self.assertEqual(wait["max_concurrent_runs"], 4)
        self.assertEqual(wait["available_slots"], 0)
        self.assertEqual(wait["estimated_seconds"], 1500)
        self.assertEqual(wait["basis"], "live")

    def test_partial_failed_history_feeds_estimator_and_zero_point_cancelling_do_not_collapse_queue(self):
        # Historical partial_failed attempt (common when 1 crop hits max_rounds) must still provide samples.
        self._create_run("hist", "2026-01-01T00:00:00+00:00", status="partial_failed")
        now = utc_now()
        with self.store.connect() as db:
            db.execute(
                """INSERT INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       finished_at, preprocess_seconds, metadata_seconds, seconds_per_point,
                       page_count, completed_points, result
                   ) VALUES ('hist', 1, 2, 2, ?, ?, ?, 6.0, 20.0, 10.0, 2, 15, 'partial_failed')""",
                (now, now, now),
            )

        # Active slot 1 is cancelling; active slot 2 is a 0-point PDF still running prep/metadata.
        self._create_run("act1", "2026-01-01T00:00:01+00:00", status="cancelling")
        self._seed_active_plan(
            "act1", total=10, completed=2, seconds_per_point=10.0, completed_in_attempt=2, status="cancelling",
        )
        self._create_run("act2", "2026-01-01T00:00:02+00:00", status="processing")
        self._seed_active_plan(
            "act2", total=0, completed=0, seconds_per_point=None, completed_in_attempt=0,
            preprocess_seconds=4.0, metadata_seconds=None,
        )
        # Queued 0-point drawing ahead of target
        self._create_run("q_zero", "2026-01-01T00:00:03+00:00")
        self.store.set_prescan_result("q_zero", 0, 2)
        self._create_run("target", "2026-01-01T00:00:04+00:00")

        with self.store.connect() as db:
            wait = estimate_queue_wait(db, "target", 2)
        self.assertIsNotNone(wait)
        self.assertEqual(wait["basis"], "initial")
        self.assertIsNotNone(wait["estimated_seconds"])
        self.assertGreater(wait["estimated_seconds"], 0)

    def test_slot_estimate_excludes_async_metadata_tail_and_zero_remaining_starts_immediately(self):
        # Historical attempt has slow metadata (120s) and calibrated rate=5s/pt.
        self._create_run("hist", "2026-01-01T00:00:00+00:00", status="completed")
        now = utc_now()
        with self.store.connect() as db:
            db.execute(
                """INSERT INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       finished_at, preprocess_seconds, metadata_seconds, seconds_per_point,
                       page_count, completed_points, result
                   ) VALUES ('hist', 1, 1, 1, ?, ?, ?, 0.0, 120.0, 5.0, 1, 15, 'completed')""",
                (now, now, now),
            )
        self._create_run("a", "2026-01-01T00:00:01+00:00", status="processing")
        # Active run A: 10 remaining points (50s), metadata still running (~120s).
        # Because title/metadata does NOT hold the PDF slot, wait must be ~50s, NOT ~120s!
        self._seed_active_plan(
            "a", total=22, completed=12, seconds_per_point=5.0, completed_in_attempt=12,
            preprocess_seconds=0.0, metadata_seconds=None,
        )
        self._create_run("b", "2026-01-01T00:00:02+00:00")

        with self.store.connect() as db:
            wait = estimate_queue_wait(db, "b", 1)
        self.assertEqual(wait["basis"], "live")
        self.assertEqual(wait["estimated_seconds"], 50)

        # Once all automatic points on A are finished (only title left), A's slot releases immediately -> 0s!
        with self.store.connect() as db:
            db.execute("UPDATE inspection_points SET state = 'completed' WHERE run_id = 'a'")
            db.execute("UPDATE runs SET status = 'extracting' WHERE id = 'a'")
            wait_after = estimate_queue_wait(db, "b", 1)
        self.assertEqual(wait_after["basis"], "live")
        self.assertEqual(wait_after["estimated_seconds"], 0)

    def test_legacy_database_incremental_migration_preserves_data_and_records(self):
        legacy_db = self.root / "legacy.sqlite3"
        with sqlite3.connect(legacy_db) as conn:
            conn.executescript(
                """
                CREATE TABLE runs (
                    id TEXT PRIMARY KEY, pdf_name TEXT NOT NULL, pdf_path TEXT NOT NULL,
                    run_dir TEXT NOT NULL, status TEXT NOT NULL, total_pages INTEGER NOT NULL DEFAULT 1,
                    current_page INTEGER NOT NULL DEFAULT 1, error TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE records (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, candidate_key TEXT NOT NULL,
                    sequence INTEGER NOT NULL, page_index INTEGER NOT NULL,
                    fai TEXT, description TEXT, page_width INTEGER NOT NULL, page_height INTEGER NOT NULL,
                    model_bbox TEXT NOT NULL, user_bbox TEXT, model_crop_path TEXT NOT NULL,
                    user_crop_path TEXT, source_page_path TEXT NOT NULL,
                    user_edited_fields TEXT NOT NULL DEFAULT '["description"]',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE inspection_points (
                    run_id TEXT NOT NULL, page_index INTEGER NOT NULL,
                    candidate_key TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'completed',
                    started_tick REAL, PRIMARY KEY(run_id, page_index, candidate_key)
                );
                CREATE TABLE inspection_timing (
                    run_id TEXT PRIMARY KEY, completed_in_attempt INTEGER NOT NULL DEFAULT 12,
                    sample_tick REAL, seconds_per_point REAL
                );
                INSERT INTO runs VALUES ('old', 'legacy.pdf', '/tmp/a.pdf', '/tmp/run', 'completed', 1, 1, NULL, '2026-01-01', '2026-01-01');
                INSERT INTO records VALUES ('rec1', 'old', 'k1', 1, 1, '10', 'MANUAL NOTE', 100, 100, '[0,0,10,10]', NULL, '/tmp/c.png', NULL, '/tmp/p.png', '["description"]', '2026-01-01', '2026-01-01');
                INSERT INTO inspection_points VALUES ('old', 1, 'k1', 'completed', 1.0);
                INSERT INTO inspection_timing VALUES ('old', 12, 10.0, 8.0);
                """
            )
        migrated = ScanStore(legacy_db, "new-backend")
        run = migrated.get_run("old")
        self.assertEqual(run["plan_ready"], 1)
        self.assertEqual(run["attempt_id"], 0)
        self.assertEqual(run["prescan_status"], "pending")
        rec = migrated.get_record("old", "rec1")
        self.assertEqual(rec["description"], "MANUAL NOTE")
        self.assertEqual(rec["user_edited_fields"], ["description"])


class DualStoreQueueEstimatorAndFifoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.central = ScanStore(self.root / "central.sqlite3", "test-instance")
        self.guest = ScanStore(self.root / "guest.sqlite3", "test-instance")

    def _create_run(
        self, store: ScanStore, subdir: str, run_id: str, created_at: str, *, status: str = "queued"
    ) -> None:
        run_dir = self.root / subdir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        pdf = run_dir / "source.pdf"
        pdf.write_bytes(b"%PDF-1.4\n")
        store.create_run(run_id, f"{run_id}.pdf", pdf, run_dir)
        with store.connect() as db:
            db.execute(
                "UPDATE runs SET created_at = ?, updated_at = ?, status = ? WHERE id = ?",
                (created_at, created_at, status, run_id),
            )

    def _seed_active(
        self, store: ScanStore, run_id: str, *, total: int, completed: int,
        seconds_per_point: float | None, completed_in_attempt: int,
        preprocess_seconds: float | None = 4.0, status: str = "processing",
    ) -> None:
        now = utc_now()
        with store.connect() as db:
            db.execute(
                "UPDATE runs SET status = ?, attempt_id = 1, plan_ready = 1, total_pages = 2, estimated_points = ? WHERE id = ?",
                (status, total, run_id),
            )
            db.execute(
                """INSERT OR REPLACE INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       preprocess_seconds, metadata_seconds, page_count, completed_points
                   ) VALUES (?, 1, 2, 2, ?, ?, ?, NULL, 2, ?)""",
                (run_id, now, now, preprocess_seconds, completed_in_attempt),
            )
            for idx in range(total):
                state = "completed" if idx < completed else "pending"
                db.execute(
                    "INSERT INTO inspection_points(run_id, page_index, candidate_key, state) VALUES (?, 1, ?, ?)",
                    (run_id, f"pt_{idx}", state),
                )
            db.execute(
                """INSERT OR REPLACE INTO inspection_timing(run_id, completed_in_attempt, sample_tick, seconds_per_point)
                   VALUES (?, ?, 100.0, ?)""",
                (run_id, completed_in_attempt, seconds_per_point),
            )

    def test_cross_store_queue_wait_bidirectional_and_mixed_k(self):
        # K=1: Central has active run (10 remaining pts @ 12s/pt = 120s) + queued central run (5 pts = 60s).
        self._create_run(self.central, "runs", "central-active", "2026-01-01T00:00:01+00:00", status="processing")
        self._seed_active(
            self.central, "central-active",
            total=22, completed=12, seconds_per_point=12.0, completed_in_attempt=12,
        )
        self._create_run(self.central, "runs", "central-queued", "2026-01-01T00:00:02+00:00")
        self.central.set_prescan_result("central-queued", 5, 1)

        # Admin 0-degree test queued in guest store after central-queued
        self._create_run(self.guest, "guest_runs", "zero-queued", "2026-01-01T00:00:03+00:00")

        snap_zero = self.guest.get_run_snapshot(
            "zero-queued", max_concurrent_runs=1, peer_stores=(self.central,)
        )
        wait_zero = snap_zero["queue_wait"]
        self.assertEqual(wait_zero["ahead_active"], 1)
        self.assertEqual(wait_zero["ahead_queued"], 1)
        self.assertEqual(wait_zero["ahead_total"], 2)
        self.assertEqual(wait_zero["available_slots"], 0)
        self.assertEqual(wait_zero["estimated_seconds"], 180)
        self.assertEqual(wait_zero["basis"], "live")

        # Symmetric case + K=2 mixed occupancy:
        # Guest also has an active run (8 remaining pts @ 12s/pt = 96s); now both K=2 slots are full.
        self._create_run(self.guest, "guest_runs", "zero-active", "2026-01-01T00:00:00+00:00", status="processing")
        self._seed_active(
            self.guest, "zero-active",
            total=20, completed=12, seconds_per_point=12.0, completed_in_attempt=12,
        )
        # Central-queued (created at 00:00:02) sees both active slots (96s and 120s) -> earliest slot opens at 96s.
        snap_central = self.central.get_run_snapshot(
            "central-queued", max_concurrent_runs=2, peer_stores=(self.guest,)
        )
        wait_central = snap_central["queue_wait"]
        self.assertEqual(wait_central["ahead_active"], 2)
        self.assertEqual(wait_central["ahead_queued"], 0)
        self.assertEqual(wait_central["available_slots"], 0)
        self.assertEqual(wait_central["estimated_seconds"], 96)
        self.assertEqual(wait_central["basis"], "live")

        # Zero-queued (created at 00:00:03) waits behind central-queued (60s) on the 96s slot vs 120s slot -> 120s!
        snap_zero_k2 = self.guest.get_run_snapshot(
            "zero-queued", max_concurrent_runs=2, peer_stores=(self.central,)
        )
        self.assertEqual(snap_zero_k2["queue_wait"]["estimated_seconds"], 120)
        self.assertEqual(snap_zero_k2["queue_wait"]["basis"], "live")

    def test_guest_cold_start_borrows_central_anonymous_history_samples(self):
        # Central has calibrated historical attempt (10s/pt, 3s/page prep), guest has zero history.
        self._create_run(self.central, "runs", "central-hist", "2026-01-01T00:00:00+00:00", status="completed")
        now = utc_now()
        with self.central.connect() as db:
            db.execute(
                """INSERT INTO run_attempts(
                       run_id, attempt_id, concurrency_limit, active_load, queued_at, started_at,
                       finished_at, preprocess_seconds, metadata_seconds, seconds_per_point,
                       page_count, completed_points, result
                   ) VALUES ('central-hist', 1, 1, 1, ?, ?, ?, 6.0, 15.0, 10.0, 2, 15, 'completed')""",
                (now, now, now),
            )
        # First 0-degree run is active in guest store, plan ready with 5 points, no point finished yet.
        self._create_run(self.guest, "guest_runs", "zero-1", "2026-01-01T00:00:01+00:00", status="processing")
        self._seed_active(
            self.guest, "zero-1",
            total=5, completed=0, seconds_per_point=None, completed_in_attempt=0, preprocess_seconds=4.0,
        )
        # Second 0-degree run is queued in guest store.
        self._create_run(self.guest, "guest_runs", "zero-2", "2026-01-01T00:00:02+00:00")

        snap = self.guest.get_run_snapshot("zero-2", max_concurrent_runs=1, peer_stores=(self.central,))
        self.assertEqual(snap["queue_wait"]["ahead_active"], 1)
        self.assertEqual(snap["queue_wait"]["estimated_seconds"], 50)
        self.assertEqual(snap["queue_wait"]["basis"], "live")

    def test_task_queue_claims_across_central_and_guest_stores_in_global_fifo_order(self):
        # Zero-degree run was queued BEFORE central run; scheduler must claim zero-1 first (no starvation).
        self._create_run(self.guest, "guest_runs", "zero-first", "2026-01-01T00:00:01+00:00")
        self._create_run(self.central, "runs", "central-second", "2026-01-01T00:00:02+00:00")
        self._create_run(self.guest, "guest_runs", "zero-third", "2026-01-01T00:00:03+00:00")

        order: list[str] = []
        done = threading.Event()

        def fake_process(target_store: ScanStore, run_id: str, on_record, *, attempt_id=None):
            order.append(run_id)
            target_store.update_run(run_id, status="completed", attempt_id=attempt_id)
            if len(order) >= 3:
                done.set()

        q = TaskQueue(
            self.central,
            self.root,
            lambda *args: None,
            max_concurrent_runs=1,
            guest_store=self.guest,
        )
        with patch("web_backend.task_queue.process_pdf_run", side_effect=fake_process), \
             patch("web_backend.task_queue.prescan_pdf_markers", return_value=True):
            q.start()
            try:
                self.assertTrue(done.wait(timeout=10.0), f"Only ran: {order}")
            finally:
                q.stop()

        self.assertEqual(order, ["zero-first", "central-second", "zero-third"])


if __name__ == "__main__":
    unittest.main()
