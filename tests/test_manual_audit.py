"""End-to-end manual records on finished runs, with only the model call stubbed."""
import io
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from web_backend import app as api, extraction
from web_backend.store import ScanStore


RECOGNIZED = (
    '{"target_status":"single","fields":{"fai":{"status":"found","value":"222"},'
    '"nominal":{"status":"found","value":"3.14"}}}'
)


class ManualAuditTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pages = root / 'pages'
        pages.mkdir()
        for index, color in enumerate(('white', 'blue'), 1):
            Image.new('RGB', (120, 100), color).save(pages / f'page-{index}.png')
        # Rendered pages are available even when the PDF marker cache is missing.
        self.store = ScanStore(root / 'test.sqlite')
        self.store.create_run('r', 'sample.pdf', root / 'sample.pdf', root)
        self.store.update_run('r', status='processing', total_pages=2)
        self.store.prepare_inspection('r', [])
        self.store.update_run('r', status='completed')
        self.enterContext(patch.object(api, 'STORE', self.store))
        self.model = self.enterContext(patch.object(extraction, '_call_model', return_value=RECOGNIZED))
        from tests._auth_helper import login_admin
        self.client = TestClient(api.app)
        login_admin(self.client)
        self.addCleanup(self.client.close)
        self.addCleanup(extraction._EXTRACTION_QUEUE.join)

    def submit(self, page=1):
        response = self.client.post(f'/api/runs/r/pages/{page}/audit/detect', json={
            'bbox': [10, 20, 110, 90], 'candidate_key': 'manual_test',
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_completed_run_shows_row_before_extraction_and_keeps_automatic_progress(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def recognize(image, *_args):
            started.set()
            if not release.wait(5):
                raise TimeoutError('manual record was not available during extraction')
            return RECOGNIZED

        self.model.side_effect = recognize
        record = self.submit()
        self.assertTrue(started.wait(3))
        self.assertTrue(record['is_manual'])
        self.assertIsNone(record['fai'])
        self.assertIsNone(record['marker_bbox'])
        self.assertEqual(record['effective_bbox'], [10, 20, 110, 90])
        snapshot = self.client.get('/api/runs/r').json()
        self.assertEqual([r['id'] for r in snapshot['records']], [record['id']])
        self.assertEqual(snapshot['records'][0]['extraction_status'], 'processing')
        self.assertEqual(self.client.get(record['crop_url']).status_code, 200)
        retry_url = f"/api/runs/r/records/{record['id']}/extraction/retry"
        self.assertEqual(self.client.post(retry_url).status_code, 200)
        release.set()
        extraction._EXTRACTION_QUEUE.join()
        snapshot = self.client.get('/api/runs/r').json()
        self.assertEqual(snapshot['status'], 'completed')
        self.assertEqual(snapshot['progress']['inspection']['total'], 0)
        self.assertEqual(snapshot['records'][0]['fai'], '222')
        self.assertEqual(snapshot['records'][0]['extraction_status'], 'completed')
        self.assertEqual(self.client.post(retry_url).status_code, 409)
        self.model.assert_called_once()
        self.assertTrue(self.model.call_args.args[5])  # No red frame in this crop.

    def test_partial_failure_retains_exportable_row_and_retries_without_overwriting_edits(self):
        self.store.update_run('r', status='partial_failed')
        self.model.side_effect = [
            RuntimeError('offline'),
            '{"target_status":"ambiguous","fields":{"fai":{"value":"115","status":"found"}}}',
            RECOGNIZED,
        ]
        record_id = self.submit()['id']
        url = f'/api/runs/r/records/{record_id}'
        extraction._EXTRACTION_QUEUE.join()
        failed = self.store.get_record('r', record_id)
        self.assertEqual(failed['extraction_status'], 'failed')
        png = Path(failed['effective_crop_path']).read_bytes()
        with zipfile.ZipFile(io.BytesIO(self.client.get('/api/runs/r/export-images.zip').content)) as archive:
            self.assertEqual(archive.read('ROW_001.png'), png)

        edit = self.client.patch(url, json={'field': 'nominal', 'value': 'manual'})
        self.assertEqual(edit.status_code, 200, edit.text)
        for expected in ('needs_review', 'completed'):
            response = self.client.post(f'{url}/extraction/retry')
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['id'], record_id)
            extraction._EXTRACTION_QUEUE.join()
            snapshot = self.client.get('/api/runs/r').json()
            self.assertEqual(snapshot['status'], 'partial_failed')
            self.assertEqual(len(snapshot['records']), 1)
            saved = snapshot['records'][0]
            self.assertEqual(saved['extraction_status'], expected)
            self.assertEqual(saved['nominal'], 'manual')
            self.assertEqual(saved['fai'], '222' if expected == 'completed' else None)
            self.assertEqual(self.client.get(saved['crop_url']).content, png)
        self.assertEqual(self.model.call_count, 3)

    def test_user_identified_another_fai_during_extraction(self):
        def recognize(*args):
            record = self.store.list_records('r')[0]
            self.store.update_record_fields('r', record['id'], {'fai': '115'})
            return RECOGNIZED

        self.model.side_effect = recognize
        record = self.submit()
        extraction._EXTRACTION_QUEUE.join()
        saved = self.store.get_record('r', record['id'])
        self.assertEqual(saved['fai'], '115')
        self.assertIsNone(saved['nominal'])
        self.assertEqual(saved['extraction_status'], 'needs_review')

    def test_partial_failed_run_can_cancel_in_flight_manual_extraction(self):
        self.store.update_run('r', status='partial_failed')

        def recognize(*args):
            self.store.request_cancellation('r')
            return RECOGNIZED

        self.model.side_effect = recognize
        record = self.submit()
        extraction._EXTRACTION_QUEUE.join()
        saved = self.store.get_record('r', record['id'])
        self.assertEqual(saved['extraction_status'], 'cancelled')
        self.assertIsNone(saved['fai'])
        self.assertEqual(self.client.post(f"/api/runs/r/records/{record['id']}/extraction/retry").status_code, 409)

    def test_repeated_submission_is_idempotent_and_other_pages_keep_separate_crops(self):
        first = self.submit()
        extraction._EXTRACTION_QUEUE.join()
        original = self.client.get(first['crop_url']).content
        self.assertEqual(self.submit()['id'], first['id'])
        conflict = self.client.post('/api/runs/r/pages/1/audit/detect', json={
            'bbox': [0, 0, 30, 30], 'candidate_key': 'manual_test',
        })
        self.assertEqual(conflict.status_code, 409)
        other = self.submit(page=2)
        extraction._EXTRACTION_QUEUE.join()
        self.assertNotEqual(other['id'], first['id'])
        self.assertEqual(len(self.store.list_records('r')), 2)
        self.assertEqual(self.model.call_count, 2)
        self.assertNotEqual(self.client.get(other['crop_url']).content, original)
        self.assertEqual(self.client.get(first['crop_url']).content, original)
