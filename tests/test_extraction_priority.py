import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from web_backend import extraction
from web_backend.store import ScanStore


class ExtractionPriorityTests(unittest.TestCase):
    def test_manual_crop_goes_before_queued_crops_without_interrupting_active(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = ScanStore(root / 'db.sqlite', 'test')
            store.create_run('run', 'drawing.pdf', root / 'drawing.pdf', root)
            store.update_run('run', status='processing')
            with store.connect() as db:
                for index, name in enumerate(('A', 'B', 'C', 'D', 'E'), 1):
                    image = root / f'{name}.png'
                    Image.new('RGB', (10, 10), (index, 0, 0)).save(image)
                    db.execute("""INSERT INTO records
                        (id, run_id, candidate_key, sequence, page_index, page_width, page_height,
                         model_bbox, model_crop_path, source_page_path, created_at, updated_at)
                        VALUES (?, 'run', ?, ?, 1, 10, 10, '[0,0,10,10]', ?, ?, '2026', '2026')""",
                        (name, name, index, str(image), str(image)))
            started, release = threading.Event(), threading.Event()
            calls = []

            def call_model(image_path, *args):
                calls.append(image_path.stem)
                if image_path.stem == 'A':
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError('test timed out')
                return '{"fields":{}}'

            try:
                with patch.object(extraction, '_call_model', side_effect=call_model):
                    self.assertTrue(extraction.queue_record_extraction(store, 'run', 'A'))
                    self.assertTrue(started.wait(3))
                    for name in ('B', 'C'):
                        self.assertTrue(extraction.queue_record_extraction(store, 'run', name))
                    for name in ('D', 'E'):
                        self.assertTrue(extraction.queue_record_extraction(store, 'run', name, priority=True))
                    self.assertEqual(calls, ['A'])
                    release.set()
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        with extraction._FUTURES_LOCK:
                            if not extraction._FUTURES:
                                break
                        time.sleep(0.01)
                    self.assertEqual(calls, ['A', 'D', 'E', 'B', 'C'])
                    self.assertEqual([store.get_record('run', name)['extraction_status'] for name in calls],
                                     ['completed'] * 5)
            finally:
                release.set()


if __name__ == '__main__':
    unittest.main()
