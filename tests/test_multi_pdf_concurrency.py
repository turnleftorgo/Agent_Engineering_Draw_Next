import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import fitz
from fastapi.testclient import TestClient
from PIL import Image

import qwen_module_fai_pipeline as pipeline
import web_backend.app as app_module
from spire_fai_markers import count_estimated_fai_points
from web_backend import extraction, orchestrator, task_queue
from web_backend.page1_layout import PIPELINE_STOPPING
from web_backend.store import ScanStore


class _MockVlmServer:
    """Controlled-latency local HTTP OpenAI-compatible server tracking peak in-flight concurrency."""

    def __init__(self, delay_seconds: float = 0.12) -> None:
        self.delay_seconds = delay_seconds
        self.lock = threading.Lock()
        self.current = 0
        self.peak = 0
        self.total_requests = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                with parent.lock:
                    parent.current += 1
                    parent.peak = max(parent.peak, parent.current)
                    parent.total_requests += 1
                try:
                    time.sleep(parent.delay_seconds)
                    sys_prompt = ""
                    for msg in body.get("messages", []):
                        if msg.get("role") == "system":
                            sys_prompt = str(msg.get("content", ""))
                            break
                    if "crop recovery decision agent" in sys_prompt:
                        content = json.dumps({
                            "action": "finish",
                            "expand_sides": [],
                            "reason": "complete",
                            "confidence": 0.95,
                        })
                    elif "图像区域分析器" in sys_prompt:
                        content = json.dumps({
                            "objects": [
                                {"id": 1, "bbox": [10, 10, 480, 220], "description": "修订记录表"},
                                {"id": 2, "bbox": [520, 720, 990, 990], "description": "图纸标题栏"},
                            ]
                        })
                    elif "修订记录表、图纸标题栏" in sys_prompt:
                        content = json.dumps({
                            "project": "MOCK ASSY",
                            "revision": "01",
                            "author": "TEST_ENG",
                            "date": "05/19/25",
                        })
                    else:
                        content = json.dumps({
                            "fields": {
                                "fai": {"value": "10", "status": "found", "evidence": "mock", "confidence": 1.0},
                                "spc": {"value": "A", "status": "found", "evidence": "mock", "confidence": 1.0},
                                "nominal": {"value": "1.00", "status": "found", "evidence": "mock", "confidence": 1.0},
                            }
                        })
                    payload = json.dumps({
                        "id": "mock-cmpl",
                        "object": "chat.completion",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                finally:
                    with parent.lock:
                        parent.current -= 1

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = self._server.server_address
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://{host}:{port}/v1"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


def _make_pdf_with_fais(pdf_path: Path, fai_numbers: list[str], *, page_size: tuple[int, int] = (600, 480)) -> None:
    doc = fitz.open()
    try:
        page = doc.new_page(width=page_size[0], height=page_size[1])
        for idx, number in enumerate(fai_numbers):
            x = 80 + (idx % 4) * 120
            y = 100 + (idx // 4) * 110
            page.insert_text((x, y), "FAI", fontsize=10)
            page.insert_text((x + 2, y + 14), number, fontsize=10)
        doc.save(pdf_path)
    finally:
        doc.close()


class MultiPdfConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs_dir = self.root / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.store = ScanStore(self.root / "db.sqlite", "test-instance")
        PIPELINE_STOPPING.clear()
        self.addCleanup(self._restore_pools)

    def _restore_pools(self):
        PIPELINE_STOPPING.clear()
        extraction.configure_extraction_workers(1)
        orchestrator.configure_stage1_executor(1)

    def _create_run_on_disk(self, run_id: str, fais: list[str]) -> tuple[Path, Path]:
        run_dir = self.runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = run_dir / "source.pdf"
        _make_pdf_with_fais(pdf_path, fais)
        self.store.create_run(run_id, f"{run_id}.pdf", pdf_path, run_dir)
        return pdf_path, run_dir

    def _wait_until(self, predicate, timeout: float = 20.0, message="condition timed out"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.03)
        self.fail(message() if callable(message) else message)

    def test_validate_pdf_reads_only_header_bytes(self):
        fake_large = self.root / "big.pdf"
        fake_large.write_bytes(b"%PDF-1.7\n" + b"0" * 4096)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("must not read whole PDF")):
            orchestrator.validate_pdf(fake_large)

    def test_k1_serial_and_k4_concurrent_with_5th_queued_and_peak_http_limits(self):
        """Verify K=1 (1 active, HTTP peak <= 3) and K=4 (4 active, 5th queued, HTTP peak <= 12)."""
        for k, run_count in ((1, 2), (4, 5)):
            with self.subTest(k=k):
                sub_root = self.root / f"case_k{k}"
                sub_runs = sub_root / "runs"
                sub_runs.mkdir(parents=True, exist_ok=True)
                store = ScanStore(sub_root / "db.sqlite", f"inst-{k}")
                server = _MockVlmServer(delay_seconds=0.18 if k == 4 else 0.08)
                endpoint = server.start()
                self.addCleanup(server.stop)

                extraction.configure_extraction_workers(k)
                orchestrator.configure_stage1_executor(k)

                active_now = 0
                active_peak = 0
                active_lock = threading.Lock()
                observed_5th_queued = False

                real_process = orchestrator.process_pdf_run

                def tracked_process(st, run_id, on_record, *, attempt_id=None):
                    nonlocal active_now, active_peak, observed_5th_queued
                    with active_lock:
                        active_now += 1
                        active_peak = max(active_peak, active_now)
                        if k == 4 and active_now == 4 and st.queued_run_count() >= 1:
                            observed_5th_queued = True
                    try:
                        return real_process(st, run_id, on_record, attempt_id=attempt_id)
                    finally:
                        with active_lock:
                            active_now -= 1

                def fast_render(pdf_path, pages_dir, st, run_id, *, attempt_id=None):
                    pages_dir.mkdir(parents=True, exist_ok=True)
                    page = pages_dir / "page-1.png"
                    doc = fitz.open(pdf_path)
                    try:
                        doc[0].get_pixmap(matrix=fitz.Matrix(1, 1)).save(page)
                    finally:
                        doc.close()
                    return [page]

                env_patch = {
                    "CLAW_VIEW_ENDPOINT": endpoint,
                    "CLAW_VIEW_MODEL": "mock-vlm",
                    "CLAW_VIEW_RECOVERY_ENDPOINT": endpoint,
                    "CLAW_VIEW_RECOVERY_MODEL": "mock-vlm",
                    "CLAW_VIEW_EXTRACTION_ENDPOINT": endpoint,
                    "CLAW_VIEW_EXTRACTION_MODEL": "mock-vlm",
                    "CLAW_VIEW_API_KEY": "test-key",
                    "CLAW_VIEW_PROXY_ENABLED": "false",
                    "CLAW_VIEW_PROXY_URL": "",
                }
                q = task_queue.TaskQueue(
                    store,
                    sub_root,
                    lambda rid, rec_id: extraction.queue_record_extraction(store, rid, rec_id),
                    max_concurrent_runs=k,
                )
                manual_triggered = threading.Event()

                def on_record_with_manual(rid: str, rec_id: str) -> None:
                    extraction.queue_record_extraction(store, rid, rec_id)
                    # Trigger a manual priority extraction mid-flight during K=4 to confirm
                    # manual cut-in shares the K extraction pool without exceeding 3K total.
                    if k == 4 and not manual_triggered.is_set():
                        manual_triggered.set()
                        mdir = sub_runs / rid / "manual_crops"
                        mdir.mkdir(parents=True, exist_ok=True)
                        mcrop = mdir / "manual_cutin.png"
                        Image.new("RGB", (32, 32), "white").save(mcrop)
                        mid = store.create_manual_record(rid, {
                            "candidate_key": "manual_peak_check",
                            "page_index": 1, "module_index": 0,
                            "page_width": 600, "page_height": 480,
                            "bbox": [10, 10, 42, 42],
                            "crop_path": str(mcrop),
                            "source_page_path": str(sub_runs / rid / "pages" / "page-1.png"),
                        })
                        extraction.queue_record_extraction(store, rid, mid, priority=True)

                q.on_record = on_record_with_manual
                with patch.dict(os.environ, env_patch, clear=False), \
                     patch.object(orchestrator, "get_enabled_proxy_url", return_value=None), \
                     patch.object(extraction, "get_enabled_proxy_url", return_value=None), \
                     patch.object(orchestrator, "render_pdf", side_effect=fast_render), \
                     patch.object(task_queue, "process_pdf_run", side_effect=tracked_process):
                    for idx in range(run_count):
                        rid = f"run_{idx + 1}"
                        rdir = sub_runs / rid
                        rdir.mkdir(parents=True, exist_ok=True)
                        pdf = rdir / "source.pdf"
                        _make_pdf_with_fais(pdf, [str(10 + idx * 10 + j) for j in range(2)])
                        store.create_run(rid, f"{rid}.pdf", pdf, rdir)

                    q.start()
                    try:
                        self._wait_until(
                            lambda: all(
                                store.get_run(f"run_{idx + 1}")["status"] == "completed"
                                and orchestrator.stage1_pending(f"run_{idx + 1}") == 0
                                for idx in range(run_count)
                            ),
                            timeout=30.0,
                            message=lambda: f"K={k} runs did not complete: {[(store.get_run(f'run_{i+1}')['status'], orchestrator.stage1_pending(f'run_{i+1}')) for i in range(run_count)]}",
                        )
                        extraction._EXTRACTION_QUEUE.join()
                    finally:
                        q.stop()

                self.assertEqual(active_peak, k)
                self.assertLessEqual(server.peak, k * 3)
                self.assertGreater(server.total_requests, 0)
                if k == 4:
                    self.assertTrue(observed_5th_queued, "Expected 5th PDF to queue while 4 PDFs ran concurrently")
                    self.assertTrue(manual_triggered.is_set(), "Expected manual extraction to run during K=4 load")
                    self.assertGreaterEqual(server.peak, 4, "Expected real multi-PDF parallel HTTP model traffic")
                print(f"[Concurrency Peak] K={k}: active_pdf_peak={active_peak}, http_model_peak={server.peak}/{k * 3}, total_requests={server.total_requests}")
                for idx in range(run_count):
                    rid = f"run_{idx + 1}"
                    run = store.get_run(rid)
                    self.assertEqual(run["project"], "MOCK ASSY")
                    self.assertGreaterEqual(len(store.list_records(rid)), 2)

    def test_extraction_fair_round_robin_and_manual_priority_within_worker_cap(self):
        extraction.configure_extraction_workers(2)
        for rid in ("pdfA", "pdfB"):
            self._create_run_on_disk(rid, ["1"])
            self.store.update_run(rid, status="processing")
            for idx in range(1, 5):
                crop = self.runs_dir / rid / f"{rid}_{idx}.png"
                Image.new("RGB", (12, 12), (idx * 20, 10, 10)).save(crop)
                with self.store.connect() as db:
                    db.execute(
                        """INSERT INTO records(id, run_id, candidate_key, sequence, page_index, page_width, page_height,
                               model_bbox, model_crop_path, source_page_path, created_at, updated_at)
                           VALUES (?, ?, ?, ?, 1, 12, 12, '[0,0,12,12]', ?, ?, '2026', '2026')""",
                        (f"{rid}_{idx}", rid, f"k{idx}", idx, str(crop), str(crop)),
                    )

        # Manual record on pdfB
        manual_dir = self.runs_dir / "pdfB" / "manual_crops"
        manual_dir.mkdir(exist_ok=True)
        manual_crop = manual_dir / "m1.png"
        Image.new("RGB", (12, 12), (200, 50, 50)).save(manual_crop)
        manual_id = self.store.create_manual_record("pdfB", {
            "candidate_key": "manual_1", "page_index": 1, "module_index": 0,
            "page_width": 12, "page_height": 12, "bbox": [0, 0, 12, 12],
            "crop_path": str(manual_crop), "source_page_path": str(manual_crop),
        })

        gate_started = threading.Event()
        gate_release = threading.Event()
        in_flight = 0
        peak_in_flight = 0
        order: list[str] = []
        lock = threading.Lock()

        def fake_model(image_path: Path, *args):
            nonlocal in_flight, peak_in_flight
            stem = image_path.stem
            with lock:
                in_flight += 1
                peak_in_flight = max(peak_in_flight, in_flight)
                order.append(stem)
                if len(order) >= 2:
                    gate_started.set()
            try:
                if stem in {"pdfA_1", "pdfA_2"}:
                    gate_release.wait(5)
                else:
                    time.sleep(0.03)
                return '{"fields":{"fai":{"value":"1","status":"found","confidence":1.0}}}'
            finally:
                with lock:
                    in_flight -= 1

        try:
            with patch.object(extraction, "_call_model", side_effect=fake_model):
                # Fill both workers with pdfA_1 and pdfA_2
                extraction.queue_record_extraction(self.store, "pdfA", "pdfA_1")
                extraction.queue_record_extraction(self.store, "pdfA", "pdfA_2")
                self.assertTrue(gate_started.wait(3))
                # Queue remaining automatic items: pdfA_3, pdfA_4, then pdfB_1..pdfB_4, then manual m1
                extraction.queue_record_extraction(self.store, "pdfA", "pdfA_3")
                extraction.queue_record_extraction(self.store, "pdfA", "pdfA_4")
                for idx in range(1, 5):
                    extraction.queue_record_extraction(self.store, "pdfB", f"pdfB_{idx}")
                extraction.queue_record_extraction(self.store, "pdfB", manual_id, priority=True)
                gate_release.set()
                extraction._EXTRACTION_QUEUE.join()
        finally:
            gate_release.set()

        self.assertEqual(peak_in_flight, 2, "Manual cut-in must never exceed K=2 workers")
        # Manual item m1 must run right after the 2 already-running items
        self.assertEqual(order[2], "m1")
        # Round-robin fairness: pdfB_1 must start BEFORE pdfA finishes all of its remaining items (pdfA_4)
        self.assertLess(order.index("pdfB_1"), order.index("pdfA_4"))

    def test_version_safe_cancel_preserves_newer_crop_version(self):
        self._create_run_on_disk("runv", ["1"])
        self.store.update_run("runv", status="processing")
        c1 = self.runs_dir / "runv" / "c1.png"
        c2 = self.runs_dir / "runv" / "c2.png"
        Image.new("RGB", (10, 10), "white").save(c1)
        Image.new("RGB", (10, 10), "black").save(c2)
        with self.store.connect() as db:
            db.execute(
                """INSERT INTO records(id, run_id, candidate_key, sequence, page_index, page_width, page_height,
                       model_bbox, model_crop_path, source_page_path, created_at, updated_at)
                   VALUES ('blocker', 'runv', 'blk', 1, 1, 10, 10, '[0,0,10,10]', ?, ?, '2026', '2026'),
                          ('target', 'runv', 'tgt', 2, 1, 10, 10, '[0,0,10,10]', ?, ?, '2026', '2026')""",
                (str(c1), str(c1), str(c1), str(c1)),
            )
        started, release = threading.Event(), threading.Event()
        processed: list[str] = []

        def fake_model(path: Path, *args):
            processed.append(path.stem)
            if path.stem == "c1" and not started.is_set():
                started.set()
                release.wait(5)
            return '{"fields":{}}'

        try:
            with patch.object(extraction, "_call_model", side_effect=fake_model):
                extraction.queue_record_extraction(self.store, "runv", "blocker")
                self.assertTrue(started.wait(3))
                # Queue version 1 of target
                extraction.queue_record_extraction(self.store, "runv", "target")
                # User recrops -> crop_version increments, new version gets queued before stale cancel runs
                new_ver = self.store.save_user_crop("target", [0, 0, 8, 8], c2, crop_sha256="sha-c2")
                extraction.queue_record_extraction(self.store, "runv", "target", priority=True, expected_version=new_ver)
                # Version-scoped cancel cancels ONLY versions < new_ver, NOT the newly queued version!
                cancelled = extraction.cancel_record_extraction("target", before_version=new_ver)
                self.assertEqual(cancelled, 1)
                release.set()
                extraction._EXTRACTION_QUEUE.join()
        finally:
            release.set()

        self.assertIn("c2", processed)
        self.assertEqual(self.store.get_record("runv", "target")["extraction_status"], "completed")

    def test_single_task_failure_isolation_and_slot_refill(self):
        extraction.configure_extraction_workers(2)
        for rid in ("ok1", "bad", "ok2"):
            self._create_run_on_disk(rid, ["1"])

        def process(st, run_id, on_record, *, attempt_id=None):
            if run_id == "bad":
                raise RuntimeError("模拟损坏 PDF")
            time.sleep(0.1)
            st.update_run(run_id, attempt_id=attempt_id, status="extracting")

        q = task_queue.TaskQueue(self.store, self.root, lambda *args: None, max_concurrent_runs=2)
        with patch.object(task_queue, "process_pdf_run", side_effect=process):
            q.start()
            try:
                self._wait_until(
                    lambda: all(
                        self.store.get_run(rid)["status"] in {"completed", "failed"}
                        for rid in ("ok1", "bad", "ok2")
                    ),
                    timeout=10.0,
                )
            finally:
                q.stop()

        self.assertEqual(self.store.get_run("ok1")["status"], "completed")
        self.assertEqual(self.store.get_run("bad")["status"], "failed")
        self.assertEqual(self.store.get_run("ok2")["status"], "completed")

    def test_prescan_reused_by_formal_scan_only_extracts_markers_once(self):
        pdf_path, run_dir = self._create_run_on_disk("prescan_run", ["10", "20", "30"])
        markers_path = run_dir / "spire_markers.json"
        self.assertTrue(orchestrator.prescan_pdf_markers(pdf_path, markers_path, self.store, "prescan_run"))
        run = self.store.get_run("prescan_run")
        self.assertEqual(run["prescan_status"], "ready")
        self.assertEqual(run["estimated_points"], 3)
        self.assertEqual(run["estimated_pages"], 1)
        self.assertEqual(count_estimated_fai_points(markers_path), (3, 1))

        # Now run formal scan: prepare_spire_markers must NOT be called because prescan cache is reused!
        page_png = run_dir / "pages" / "page-1.png"
        page_png.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (600, 480), "white").save(page_png)

        def noop_cmd(page_path, output, events, page_index, page_total, markers):
            script = f'from pathlib import Path; Path({str(output / "pipeline_results.json")!r}).write_text(\'{{"status":"ok"}}\')'
            return [sys.executable, "-c", script]

        with patch.object(orchestrator, "render_pdf", return_value=[page_png]), \
             patch.object(orchestrator, "prepare_spire_markers", side_effect=AssertionError("extracted twice!")), \
             patch.object(orchestrator, "submit_stage1"), \
             patch.object(orchestrator, "build_pipeline_command", side_effect=noop_cmd):
            orchestrator.process_pdf_run(self.store, "prescan_run")

        self.assertEqual(self.store.get_run("prescan_run")["status"], "extracting")
        self.assertEqual(self.store.get_run("prescan_run")["plan_ready"], 1)

    def test_pending_page1_metadata_releases_slot_immediately_for_next_pdf_within_k_limit(self):
        self._create_run_on_disk("pdf1", ["1"])
        self._create_run_on_disk("pdf2", ["2"])
        meta1_started = threading.Event()
        meta1_release = threading.Event()
        stage1_active = 0
        stage1_peak = 0
        stage1_lock = threading.Lock()

        def submit_mock_meta(st: ScanStore, run_id: str, attempt_id: int | None):
            def task():
                nonlocal stage1_active, stage1_peak
                with stage1_lock:
                    stage1_active += 1
                    stage1_peak = max(stage1_peak, stage1_active)
                try:
                    if run_id == "pdf1":
                        meta1_started.set()
                        meta1_release.wait(5)
                    if not st.cancellation_requested(run_id, attempt_id=attempt_id):
                        st.fill_page1_metadata(run_id, {"project": f"TITLE_{run_id}"})
                        st.record_metadata_time(run_id, 12.5, attempt_id=attempt_id)
                finally:
                    with stage1_lock:
                        stage1_active -= 1

            with orchestrator._STAGE1_LOCK:
                orchestrator._STAGE1_PENDING[run_id] = orchestrator._STAGE1_PENDING.get(run_id, 0) + 1
            fut = orchestrator._STAGE1_EXECUTOR.submit(task)
            fut.add_done_callback(lambda _f: orchestrator._decrement_stage1_pending(run_id))

        def process(st, run_id, on_record, *, attempt_id=None):
            submit_mock_meta(st, run_id, attempt_id)
            st.update_run(run_id, attempt_id=attempt_id, status="extracting")

        q = task_queue.TaskQueue(self.store, self.root, lambda *args: None, max_concurrent_runs=1)
        client = TestClient(app_module.app)
        try:
            with patch.object(task_queue, "process_pdf_run", side_effect=process), \
                 patch.object(app_module, "STORE", self.store), \
                 patch.object(app_module, "GUEST_STORE", self.store), \
                 patch.object(app_module, "RUNS_DIR", self.runs_dir), \
                 patch.object(app_module, "GUEST_RUNS_DIR", self.runs_dir), \
                 patch.object(app_module, "TASK_QUEUE", q):
                from tests._auth_helper import login_admin
                login_admin(client)
                q.start()
                self.assertTrue(meta1_started.wait(5))

                # Even while pdf1's title metadata is still blocked, pdf1 releases the K=1 slot
                # immediately AND pdf2 claims the slot and reaches completed!
                self._wait_until(
                    lambda: (
                        self.store.get_run("pdf1")["status"] == "completed"
                        and self.store.get_run("pdf2")["status"] == "completed"
                    ),
                    timeout=5.0,
                    message="pdf2 must start and complete without waiting for pdf1 page 1 metadata",
                )

                # pdf1 still reports finalizing_metadata=True until its title finishes,
                # while health shows the PDF slot is already free (available_slots=1).
                snap1 = client.get("/api/runs/pdf1").json()
                self.assertEqual(snap1["status"], "completed")
                self.assertTrue(snap1["progress"]["finalizing_metadata"])
                health = client.get("/api/health").json()
                self.assertEqual(health["available_slots"], 1)

                # Release pdf1 metadata -> pdf1 backfills project, then pdf2's queued Stage 1 finishes.
                meta1_release.set()
                self._wait_until(
                    lambda: (
                        orchestrator.stage1_pending("pdf1") == 0
                        and orchestrator.stage1_pending("pdf2") == 0
                    ),
                    timeout=5.0,
                )
                self.assertEqual(self.store.get_run("pdf1")["project"], "TITLE_pdf1")
                self.assertEqual(self.store.get_run("pdf2")["project"], "TITLE_pdf2")
                self.assertFalse(client.get("/api/runs/pdf1").json()["progress"]["finalizing_metadata"])
                # Stage 1 pool remained strictly bounded at K=1 (never exceeded 3K overall).
                self.assertEqual(stage1_peak, 1)
                with self.store.connect() as db:
                    meta_sec = db.execute(
                        "SELECT metadata_seconds FROM run_attempts WHERE run_id = 'pdf1' AND attempt_id = 1"
                    ).fetchone()[0]
                self.assertAlmostEqual(meta_sec, 12.5)

                # Verify cancel + deferred deletion protection on an ephemeral completed run with pending metadata.
                _, dir3 = self._create_run_on_disk("pdf3", ["3"])
                with self.store.connect() as db:
                    db.execute("UPDATE runs SET guest_session_id = 'admin_zero:admin' WHERE id = 'pdf3'")
                meta3_started = threading.Event()
                meta3_release = threading.Event()

                def slow_meta3():
                    meta3_started.set()
                    meta3_release.wait(5)
                    self.store.fill_page1_metadata("pdf3", {"project": "SHOULD_NOT_WRITE"})

                self.store.update_run("pdf3", status="completed")
                with orchestrator._STAGE1_LOCK:
                    orchestrator._STAGE1_PENDING["pdf3"] = 1
                fut3 = orchestrator._STAGE1_EXECUTOR.submit(slow_meta3)
                fut3.add_done_callback(lambda _f: orchestrator._decrement_stage1_pending("pdf3"))
                self.assertTrue(meta3_started.wait(5))
                self.assertEqual(client.post("/api/runs/pdf3/cancel").json()["status"], "cancelled")
                self.assertEqual(client.delete("/api/runs/pdf3").json()["status"], "scheduled")
                self.assertTrue(dir3.exists())
                meta3_release.set()
                self._wait_until(lambda: not dir3.exists(), timeout=5.0)
                self.assertIsNone(self.store.get_run("pdf3"))
        finally:
            meta1_release.set()
            q.stop()

    def test_fast_cancel_resume_attempt_guard_and_deferred_deletion(self):
        _, run_dir = self._create_run_on_disk("cr_run", ["1"])
        with self.store.connect() as db:
            db.execute("UPDATE runs SET guest_session_id = 'admin_zero:admin' WHERE id = 'cr_run'")
        started = threading.Event()
        release = threading.Event()

        def slow_process(st, run_id, on_record, *, attempt_id=None):
            started.set()
            release.wait(5)
            # Stale attempt update must be ignored once a newer attempt exists
            st.update_run(run_id, attempt_id=attempt_id, status="extracting")

        q = task_queue.TaskQueue(self.store, self.root, lambda *args: None, max_concurrent_runs=1)
        client = TestClient(app_module.app)
        try:
            with patch.object(task_queue, "process_pdf_run", side_effect=slow_process), \
                 patch.object(app_module, "STORE", self.store), \
                 patch.object(app_module, "GUEST_STORE", self.store), \
                 patch.object(app_module, "RUNS_DIR", self.runs_dir), \
                 patch.object(app_module, "GUEST_RUNS_DIR", self.runs_dir), \
                 patch.object(app_module, "TASK_QUEUE", q):
                from tests._auth_helper import login_admin
                login_admin(client)
                q.start()
                self.assertTrue(started.wait(5))
                # Cancel while active -> cancelling, resume rejected with 409
                self.assertEqual(client.post("/api/runs/cr_run/cancel").json()["status"], "cancelling")
                self.assertEqual(client.post("/api/runs/cr_run/resume").status_code, 409)
                # Request deletion while active -> scheduled, directory still exists until worker exits!
                self.assertEqual(client.delete("/api/runs/cr_run").json()["status"], "scheduled")
                self.assertTrue(run_dir.exists())
                release.set()
                self._wait_until(lambda: not run_dir.exists(), timeout=5.0, message="deferred run dir was not deleted")
                self.assertIsNone(self.store.get_run("cr_run"))
        finally:
            release.set()
            q.stop()

        # Verify stale attempt_id write cannot overwrite a newer attempt
        self._create_run_on_disk("att_run", ["1"])
        first_claim = self.store.claim_next_queued_attempt(1)
        self.assertEqual(first_claim, ("att_run", 1))
        self.store.finish_attempt("att_run", 1, failure="old fail")
        self.assertTrue(self.store.resume_run("att_run"))
        second_claim = self.store.claim_next_queued_attempt(1)
        self.assertEqual(second_claim, ("att_run", 2))
        self.store.update_run("att_run", attempt_id=1, status="failed", error="stale overwrite")
        self.assertEqual(self.store.get_run("att_run")["status"], "rendering")
        self.assertEqual(self.store.finish_attempt("att_run", 1, failure="stale"), "stale")
        self.assertEqual(self.store.get_run("att_run")["status"], "rendering")

    def test_four_large_images_concurrent_memory_pressure(self):
        """Measure peak Python heap across 4 concurrent large-page --seeds-only runs."""
        tracemalloc.start()
        try:
            pages = []
            markers_files = []
            for idx in range(4):
                pdir = self.root / f"mem_{idx}"
                pdir.mkdir(parents=True, exist_ok=True)
                img_path = pdir / "page.png"
                # 4000x3000 (12M px ≈ 36 MiB raw RGB each; 4 concurrent ≈ 144 MiB base)
                Image.new("RGB", (4000, 3000), (245, 245, 245)).save(img_path)
                mpath = pdir / "markers.json"
                mpath.write_text(json.dumps({
                    "schema_version": 2,
                    "pages": [{
                        "page_index": 1, "status": "ok", "size_points": [4000, 3000],
                        "markers": [{"id": "p001_001", "kind": "FAI", "value": "10", "bbox": [1900, 1400, 1940, 1440]}],
                    }],
                }), encoding="utf-8")
                pages.append((img_path, pdir / "out", pdir / "events.jsonl"))
                markers_files.append(mpath)

            decision = pipeline.RecoveryDecision("finish", [], "complete", 0.95, 0.01, "{}", {})
            errors: list[Exception] = []

            def run_one(idx: int):
                try:
                    img_path, out_dir, events = pages[idx]
                    args = pipeline.build_parser().parse_args([
                        str(img_path), "-o", str(out_dir),
                        "--spire-markers", str(markers_files[idx]),
                        "--events-file", str(events),
                        "--seeds-only", "--recovery-workers", "1",
                    ])
                    code = pipeline.run(args)
                    if code != 0:
                        raise RuntimeError(f"pipeline exited {code}")
                except Exception as exc:
                    errors.append(exc)

            with patch.object(pipeline, "create_openai_client", return_value=None), \
                 patch.object(pipeline, "request_recovery_decision", return_value=decision):
                threads = [threading.Thread(target=run_one, args=(i,)) for i in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=30)

            _current, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        print(f"[Memory Pressure] 4x 4000x3000 concurrent --seeds-only Python heap peak={peak_bytes / (1024 * 1024):.1f} MiB")
        self.assertEqual(errors, [])
        # With full-page reuse & immediate close, Python heap overhead stays tiny relative to 4x raw images
        self.assertLess(peak_bytes, 256 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
