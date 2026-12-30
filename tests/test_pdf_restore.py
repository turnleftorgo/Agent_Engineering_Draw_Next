import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from web_backend import orchestrator
from web_backend.store import ScanStore
import web_backend.app as app_module


class PdfRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs = self.root / 'runs'
        self.runs.mkdir()
        self.store = ScanStore(self.root / 'db.sqlite', 'new-backend')
        self.queue = SimpleNamespace(thread=MagicMock(), stopping=MagicMock(), wakeup=MagicMock())
        self.queue.thread.is_alive.return_value = True
        self.queue.stopping.is_set.return_value = False
        self.client = TestClient(app_module.app)

    def old_run(self, run_id, payload, created_at, status='completed'):
        directory = self.runs / run_id
        directory.mkdir()
        pdf = directory / 'source.pdf'
        pdf.write_bytes(payload)
        self.store.create_run(run_id, 'old.pdf', pdf, directory)
        with self.store.connect() as db:
            db.execute('UPDATE runs SET created_at=?, status=?, backend_instance_id=? WHERE id=?',
                       (created_at, status, 'previous-backend', run_id))
        return directory

    def test_identical_upload_restores_most_recent_legacy_run_after_restart(self):
        payload = b'%PDF-1.4\nsame document'
        with patch.object(app_module, 'STORE', self.store), patch.object(app_module, 'RUNS_DIR', self.runs), \
             patch.object(app_module, 'TASK_QUEUE', self.queue), patch.object(app_module, 'BACKEND_INSTANCE_ID', 'new-backend'):
            from tests._auth_helper import login_user
            login_user(self.client, 'alice')
            first = self.client.post('/api/runs', files={'pdf': ('old.pdf', payload, 'application/pdf')})
            self.assertEqual(first.status_code, 200, first.text)
            self.assertFalse(first.json()['restored'])
            first_id = first.json()['run_id']
            response = self.client.post('/api/runs', files={'pdf': ('renamed.pdf', payload, 'application/pdf')})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['run_id'], first_id)
            self.assertTrue(response.json()['restored'])
            snapshot = self.client.get(f'/api/runs/{first_id}')
            self.assertEqual(snapshot.status_code, 200)
            self.assertEqual(snapshot.json()['pdf_name'], 'renamed.pdf')
            with self.store.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM runs').fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT pdf_sha256 FROM runs WHERE id=?', (first_id,)).fetchone()[0],
                                 hashlib.sha256(payload).hexdigest())
            different = self.client.post('/api/runs', files={'pdf': ('other.pdf', payload + b'new', 'application/pdf')})
            self.assertEqual(different.status_code, 200, different.text)
            self.assertFalse(different.json()['restored'])
            self.assertNotEqual(different.json()['run_id'], first_id)

    def test_resume_preserves_values_and_invalidates_old_extraction(self):
        directory = self.old_run('run', b'%PDF-1.4\n', '2026-01-01', 'cancelled')
        image = directory / 'crop.png'
        Image.new('RGB', (10, 10), 'white').save(image)
        with self.store.connect() as db:
            db.execute("""INSERT INTO records (id,run_id,candidate_key,sequence,page_index,page_width,page_height,
                model_bbox,model_crop_path,user_crop_path,source_page_path,crop_sha256,crop_version,
                extraction_status,description,user_edited_fields,created_at,updated_at)
                VALUES ('r','run','k',1,1,10,10,'[0,0,10,10]',?,?,?,'digest',3,'cancelled','manual','["description"]','2026','2026')""",
                (str(image), str(image), str(image)))
        with patch.object(app_module, 'STORE', self.store), patch.object(app_module, 'TASK_QUEUE', self.queue), \
             patch.object(app_module, 'stage1_pending', return_value=0):
            from tests._auth_helper import login_admin
            login_admin(self.client)
            response = self.client.post('/api/runs/run/resume')
            self.assertEqual(response.status_code, 200, response.text)
        record = self.store.get_record('run', 'r')
        self.assertEqual(record['description'], 'manual')
        self.assertEqual(record['user_crop_path'], str(image))
        self.assertEqual(record['extraction_status'], 'not_started')
        self.assertEqual(record['crop_version'], 4)
        self.assertFalse(self.store.apply_extraction('r', 3, 'digest', {'description': 'stale'}, {}, 'completed'))
        self.assertTrue(self.store.get_run('run')['resume_requested'])

    def test_existing_browser_columns_do_not_restrict_hash_restoration(self):
        payload = b'%PDF-1.4\nshared document'
        with patch.object(app_module, 'STORE', self.store), patch.object(app_module, 'RUNS_DIR', self.runs), \
             patch.object(app_module, 'TASK_QUEUE', self.queue):
            from tests._auth_helper import login_user
            alice = TestClient(app_module.app)
            bob = TestClient(app_module.app)
            login_user(alice, 'alice')
            login_user(bob, 'bob')
            first = alice.post('/api/runs', files={'pdf': ('alice.pdf', payload, 'application/pdf')})
            self.assertEqual(first.status_code, 200, first.text)
            run_id = first.json()['run_id']
            second = bob.post('/api/runs', files={'pdf': ('bob.pdf', payload, 'application/pdf')})
            self.assertEqual(second.status_code, 200, second.text)
            self.assertEqual(second.json()['run_id'], run_id)
            self.assertTrue(second.json()['restored'])
            restored = bob.get(f'/api/runs/{run_id}')
            self.assertEqual(restored.status_code, 200)
            self.assertNotIn('browser_id', restored.json())
            self.assertEqual(restored.json()['pdf_name'], 'bob.pdf')

    def test_resume_skips_completed_page_and_reuses_saved_images(self):
        directory = self.old_run('run', b'%PDF-1.4\n', '2026-01-01', 'interrupted')
        pages = directory / 'pages'
        pages.mkdir()
        page = pages / 'page-1.png'
        Image.new('RGB', (10, 10), 'white').save(page)
        (directory / 'spire_markers.json').write_text('{"pages":[]}')
        output = directory / 'pipeline' / 'page_0001'
        output.mkdir(parents=True)
        (output / 'pipeline_results.json').write_text(json.dumps({'status': 'ok', 'stage3': {'submitted_crop_count': 0}}))
        with self.store.connect() as db:
            db.execute("UPDATE runs SET resume_requested=1,total_pages=1 WHERE id='run'")
        with patch.object(orchestrator, 'render_pdf', side_effect=AssertionError('rendered again')), \
             patch.object(orchestrator, 'prepare_spire_markers', side_effect=AssertionError('extracted again')), \
             patch.object(orchestrator, 'build_pipeline_command', side_effect=AssertionError('processed completed page')), \
             patch.object(orchestrator, 'submit_stage1'):
            orchestrator.process_pdf_run(self.store, 'run')
        self.assertEqual(self.store.get_run('run')['status'], 'extracting')

    def test_saved_paths_are_rebased_when_data_is_mounted_elsewhere(self):
        directory = self.old_run('run', b'%PDF-1.4\n', '2026-01-01')
        old_dir = Path('/old-host/web_data/runs/run')
        with self.store.connect() as db:
            db.execute('UPDATE runs SET run_dir=?,pdf_path=? WHERE id=?',
                       (str(old_dir), str(old_dir / 'source.pdf'), 'run'))
            db.execute("""INSERT INTO records (id,run_id,candidate_key,sequence,page_index,page_width,page_height,
                model_bbox,model_crop_path,user_crop_path,source_page_path,created_at,updated_at)
                VALUES ('r','run','k',1,1,10,10,'[0,0,10,10]',?,?,?,'2026','2026')""",
                (str(old_dir / 'crop.png'), str(old_dir / 'user.png'), str(old_dir / 'page.png')))
            db.execute("""INSERT INTO page_progress (run_id,page_index,page_width,page_height,overview_path,stage2_modules)
                VALUES ('run',1,10,10,?,?)""", (str(old_dir / 'overview.jpg'),
                json.dumps({'1': {'visualization_path': str(old_dir / 'viz.jpg')}})))
        self.store.rebase_run_paths(self.root)
        self.assertEqual(self.store.get_run('run')['pdf_path'], str(directory.resolve() / 'source.pdf'))
        record = self.store.get_record('run', 'r')
        self.assertEqual(record['effective_crop_path'], str(directory.resolve() / 'user.png'))
        with self.store.connect() as db:
            row = db.execute("SELECT overview_path,stage2_modules FROM page_progress WHERE run_id='run'").fetchone()
        self.assertEqual(row['overview_path'], str(directory.resolve() / 'overview.jpg'))
        self.assertEqual(json.loads(row['stage2_modules'])['1']['visualization_path'], str(directory.resolve() / 'viz.jpg'))



if __name__ == '__main__':
    unittest.main()
