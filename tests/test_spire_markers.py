import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import qwen_module_fai_pipeline as pipeline
from spire_fai_markers import draw_marker_hints, load_page_markers, markers_in_region, rotate_box
from web_backend import orchestrator
from web_backend.store import ScanStore


class SpireHintsTests(unittest.TestCase):
    def test_coordinate_chain_page_module_and_overlapping_tiles(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'hints.json'
            path.write_text(json.dumps({'pages': [{'page_index': 2, 'status': 'ok',
                'size_points': [200, 100], 'markers': [
                    {'id': 'same-marker', 'kind': 'FAI', 'bbox': [90, 40, 110, 60]}]}]}))
            page = load_page_markers(path, 2, (400, 200))
            module = markers_in_region(page['markers'], [100, 20, 300, 180])
            self.assertEqual(module[0]['bbox'], [80, 60, 120, 100])
            left = markers_in_region(module, [0, 0, 110, 160])
            right = markers_in_region(module, [90, 0, 200, 160])
            self.assertEqual(left[0]['bbox'], [80, 60, 110, 100])
            self.assertEqual(right[0]['bbox'], [0, 60, 30, 100])
            self.assertEqual(left[0]['id'], right[0]['id'])
            self.assertEqual(markers_in_region(module, [0, 0, 50, 50]), [])
            for rotation, expected in [(0, [20, 30, 40, 50]), (90, [50, 20, 70, 40]),
                                       (180, [160, 50, 180, 70]), (270, [30, 160, 50, 180])]:
                self.assertEqual(rotate_box([20, 30, 40, 50], (200, 100), rotation), expected)

    def test_missing_text_and_invalid_cache_use_original(self):
        self.assertEqual(load_page_markers(None, 1, (100, 100))['markers'], [])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cache.json'
            path.write_text('{')
            self.assertEqual(load_page_markers(path, 1, (100, 100))['status'], 'unavailable')
            path.write_text(json.dumps({'pages': [{'page_index': 1, 'status': 'no_text', 'markers': []}]}))
            self.assertEqual(load_page_markers(path, 1, (100, 100))['status'], 'no_text')
        original = Image.new('RGB', (100, 100), 'white')
        self.assertEqual(draw_marker_hints(original, []).tobytes(), original.tobytes())

    def test_model_gets_only_rectangles_and_crops_keep_original_pixels(self):
        for tiled in (False, True):
            with self.subTest(tiled=tiled), tempfile.TemporaryDirectory() as folder:
                output = Path(folder)
                source = Image.new('RGB', (200, 160), 'white')
                path = output / 'module.png'
                source.save(path)
                original_bytes = source.tobytes()
                hints = [{'kind': 'FAI', 'id': 'f', 'bbox': [80, 65, 95, 95]},
                         {'kind': 'SPC', 'id': 's', 'bbox': [105, 65, 120, 95]}]
                inputs = []

                def model(client, name, system, user, image, tokens, temperature):
                    colors = set(image.getdata())
                    self.assertLessEqual(colors, {(255, 255, 255), (220, 0, 0), (0, 90, 230)})
                    self.assertIn((220, 0, 0), colors)
                    self.assertIn((0, 90, 230), colors)
                    self.assertNotIn('Cxx', system)
                    inputs.append(image.copy())
                    return json.dumps({'fai_clusters': [{'id': 1, 'fai_number': '10', 'spc_code': 'J',
                        'bbox': [0, 0, 1000, 1000], 'marker_bbox': [300, 300, 450, 450],
                        'description': '', 'arrow_count': 1, 'target_summary': '',
                        'complete': True, 'missing': [], 'confidence': .9}]}), {}

                function = pipeline.stage2_detect_fai_for_tiled_module if tiled else pipeline.stage2_detect_fai_for_module
                with patch.object(pipeline, 'call_vision_once', side_effect=model):
                    result = function(client=None, model='mock', module_image=source, module_path=path,
                        module_bbox=[0, 0, 200, 160], module_index=1, module_total=1, page_index=2,
                        output_dir=output, max_tokens=1000, temperature=0, marker_hints=hints)
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(len(inputs), 4 if tiled else 1)
                self.assertEqual(source.tobytes(), original_bytes)
                for item in result['valid_clusters']:
                    with Image.open(output / item['crop_path']) as crop:
                        self.assertEqual(set(crop.getdata()), {(255, 255, 255)})
                self.assertTrue((output / result['model_input_path']).is_file())

    def test_spire_subprocess_can_be_cancelled(self):
        original_popen = orchestrator.subprocess.Popen
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = ScanStore(root / 'db.sqlite', 'test')
            store.create_run('r', 'a.pdf', root / 'a.pdf', root)
            store.update_run('r', status='processing')
            started = threading.Event()
            cancelled = []

            def popen(*args, **kwargs):
                child = original_popen(['/bin/sleep', '20'], **kwargs)
                started.set()
                return child

            def extract():
                try:
                    orchestrator.prepare_spire_markers(root / 'a.pdf', root / 'markers.json', store, 'r')
                except orchestrator.RunCancelled:
                    cancelled.append(True)

            with patch.object(orchestrator.subprocess, 'Popen', side_effect=popen):
                worker = threading.Thread(target=extract)
                worker.start()
                self.assertTrue(started.wait(3))
                store.request_cancellation('r')
                worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertEqual(cancelled, [True])


if __name__ == '__main__':
    unittest.main()
