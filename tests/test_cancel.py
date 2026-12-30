import tempfile
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from web_backend.store import ScanStore
from web_backend import orchestrator

class CancellationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ScanStore(self.root / 'db.sqlite', 'instance')
        self.pdf = self.root / 'source.pdf'
        self.pdf.write_bytes(b'%PDF-1.4\n')
        self.store.create_run('run', 'a.pdf', self.pdf, self.root)

    def tearDown(self):
        self.temp.cleanup()

    def add_record(self):
        now = '2026-01-01'
        with self.store.connect() as db:
            db.execute("""INSERT INTO records(id,run_id,candidate_key,sequence,page_index,page_width,
              page_height,model_bbox,model_crop_path,source_page_path,crop_sha256,crop_version,
              extraction_status,created_at,updated_at)
              VALUES('r','run','c',1,1,100,100,'[1,1,2,2]',?,?, 'hash',1,'processing',?,?)""",
              (str(self.pdf),str(self.pdf),now,now))

    def wait_status(self, *states):
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            row=self.store.get_run('run')
            if row and row['status'] in states: return row['status']
            time.sleep(.02)
        self.fail(f"status never became {states}: {self.store.get_run('run')}")

    def test_queued_repeat_and_terminal_race(self):
        self.assertEqual(self.store.request_cancellation('run'), 'cancelled')
        self.assertEqual(self.store.request_cancellation('run'), 'cancelled')
        self.store.update_run('run',status='completed')
        self.assertEqual(self.store.get_run('run')['status'],'cancelled')
        self.store.finish_cancellation('run')
        self.assertEqual(self.store.request_cancellation('run'),'cancelled')
        self.assertIsNone(self.store.request_cancellation('missing'))

    def test_cancel_completed_during_extraction_and_block_late_result(self):
        self.add_record()
        self.store.update_run('run',status='completed')
        self.assertEqual(self.store.request_cancellation('run'),'cancelled')
        self.assertFalse(self.store.apply_extraction('r',1,'hash',{'fai':'999'},{},'completed'))
        self.assertFalse(self.store.set_extraction_status('r',1,'failed',error='late'))
        record=self.store.get_record('run','r')
        self.assertEqual(record['extraction_status'],'cancelled')
        self.assertIsNone(record['fai'])
        self.assertIsNone(self.store.prepare_extraction('r','new hash','m'))

    def test_render_process_is_stopped(self):
        with patch.object(orchestrator,'executable',return_value='/bin/sleep'), patch.object(orchestrator,'render_pdf', wraps=orchestrator.render_pdf):
            # Substitute the renderer command with a long-lived process while exercising the real polling loop.
            with patch.object(orchestrator.subprocess,'Popen', side_effect=lambda *a,**k: original_popen(['/bin/sleep','20'],**k)):
                t=threading.Thread(target=orchestrator.process_pdf_run,args=(self.store,'run'))
                t.start(); self.wait_status('rendering'); time.sleep(.1)
                self.assertEqual(self.store.request_cancellation('run'),'cancelling')
                t.join(5); self.assertFalse(t.is_alive()); self.assertEqual(self.store.get_run('run')['status'],'cancelled')

    def test_pipeline_process_is_stopped_and_data_kept(self):
        page=self.root/'page-1.png';page.write_bytes(b'page')
        with patch.object(orchestrator,'render_pdf',return_value=[page]), patch.object(orchestrator,'prepare_spire_markers',return_value=None), patch.object(orchestrator,'submit_stage1'), patch.object(orchestrator,'build_pipeline_command',return_value=[sys.executable, '-c', 'import time; time.sleep(20)']):
            t=threading.Thread(target=orchestrator.process_pdf_run,args=(self.store,'run'))
            t.start();self.wait_status('processing');time.sleep(.1)
            self.store.request_cancellation('run'); t.join(5)
            self.assertFalse(t.is_alive()); self.assertEqual(self.store.get_run('run')['status'],'cancelled')
            self.assertTrue(self.pdf.exists());self.assertTrue(page.exists())

    def test_running_and_queued_extractions_are_cancelled(self):
        from PIL import Image
        from web_backend import extraction
        image = self.root / 'crop.png'
        Image.new('RGB', (10, 10), 'white').save(image)
        self.add_record()
        self.store.update_run('run', status='processing')
        with self.store.connect() as db:
            db.execute("UPDATE records SET crop_sha256 = NULL, crop_version = 0, model_crop_path = ? WHERE id = 'r'", (str(image),))
            db.execute("""INSERT INTO records(id,run_id,candidate_key,sequence,page_index,page_width,page_height,
                model_bbox,model_crop_path,source_page_path,created_at,updated_at)
                VALUES('r2','run','c2',2,1,10,10,'[1,1,2,2]',?,?,?,?)""",
                (str(image),str(image),'2026','2026'))
        started, release = threading.Event(), threading.Event()
        calls = []
        def model(*args):
            calls.append(True); started.set(); release.wait(5)
            return '{"fields":{"fai":{"status":"found","value":"55"}}}'
        try:
            with patch.object(extraction, '_call_model', side_effect=model):
                self.assertTrue(extraction.queue_record_extraction(self.store, 'run', 'r'))
                self.assertTrue(started.wait(3))
                self.assertTrue(extraction.queue_record_extraction(self.store, 'run', 'r2'))
                self.assertEqual(self.store.request_cancellation('run'), 'cancelling')
                extraction.cancel_queued_extractions('run')
                release.set()
                deadline=time.monotonic()+3
                while time.monotonic()<deadline:
                    with extraction._FUTURES_LOCK:
                        if not extraction._FUTURES: break
                    time.sleep(.02)
                self.assertEqual(len(calls),1)
                self.assertEqual(self.store.get_record('run','r')['extraction_status'],'cancelled')
                self.assertEqual(self.store.get_record('run','r2')['extraction_status'],'cancelled')
                self.assertIsNone(self.store.get_record('run','r')['fai'])
        finally:
            release.set()

    def test_cancel_http_api(self):
        from fastapi.testclient import TestClient
        import web_backend.app as app_module
        from tests._auth_helper import login_admin
        with patch.object(app_module, 'STORE', self.store), patch.object(app_module, 'BACKEND_INSTANCE_ID', 'instance'):
            client = TestClient(app_module.app)
            login_admin(client)
            response = client.post('/api/runs/run/cancel')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['status'], 'cancelled')
            self.assertEqual(client.post('/api/runs/run/cancel').json()['status'], 'cancelled')
            self.assertEqual(client.post('/api/runs/missing/cancel').status_code, 404)

    def test_finished_without_pending_is_not_cancelled(self):
        self.store.update_run('run',status='completed')
        self.assertEqual(self.store.request_cancellation('run'),'completed')

original_popen=orchestrator.subprocess.Popen
if __name__=='__main__': unittest.main()
