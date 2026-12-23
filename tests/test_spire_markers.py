import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import qwen_module_fai_pipeline as pipeline
from spire_fai_markers import (MARKER_EXTRACTOR, MARKER_SCHEMA_VERSION, draw_marker_hints,
                               extract_pdf_markers, generate_seed_candidates, load_page_markers,
                               markers_in_region, rotate_box, select_seed_in_region)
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

    def test_seed_size_floor_edges_and_spc_is_only_a_candidate(self):
        hints = {'status': 'ok', 'markers': [
            {'kind': 'FAI', 'id': 'f', 'value': '10', 'bbox': [490, 390, 510, 410]},
            {'kind': 'SPC', 'id': 's', 'value': 'J', 'bbox': [515, 390, 535, 410]}]}
        seed = generate_seed_candidates(hints, (1000, 800))['candidates'][0]
        self.assertEqual(seed['initial_bbox_full_image'], [400, 300, 600, 500])
        self.assertIsNone(seed['spc_code'])
        self.assertEqual(seed['spc_candidates'][0]['value'], 'J')
        hints['markers'][0]['bbox'] = [498, 398, 502, 402]
        seed = generate_seed_candidates(hints, (1000, 800))['candidates'][0]
        self.assertEqual(seed['initial_bbox_full_image'], [452, 352, 548, 448])
        hints['markers'][0]['bbox'] = [0, 0, 20, 20]
        seed = generate_seed_candidates(hints, (1000, 800))['candidates'][0]
        self.assertEqual(seed['initial_bbox_full_image'], [0, 0, 110, 110])

    def test_dedup_uses_position_and_rejects_unknown_or_conflicting_numbers(self):
        def marker(key, value, box):
            return {'id': key, 'kind': 'FAI', 'value': value, 'bbox': box}
        hints = {'status': 'ok', 'markers': [
            marker('a', '10', [100, 100, 120, 120]),
            marker('duplicate', '10', [101, 100, 121, 120]),
            marker('elsewhere', '10', [300, 300, 320, 320]),
            marker('unknown', None, [500, 500, 520, 520]),
            marker('conflict1', '11', [600, 600, 620, 620]),
            marker('conflict2', '12', [600, 600, 620, 620])]}
        result = generate_seed_candidates(hints, (1000, 800))
        self.assertEqual(result['status'], 'needs_review')
        self.assertEqual([s['marker_id'] for s in result['candidates']], ['a', 'elsewhere'])
        self.assertEqual(result['candidates'][0]['source_marker_ids'], ['a', 'duplicate'])
        self.assertEqual({r['reason'] for r in result['rejected']},
                         {'missing_fai_number', 'conflicting_fai_numbers'})
        groups, outside = pipeline.group_seed_candidates(result['candidates'],
                                                         [[0, 0, 250, 250], [80, 80, 150, 150]])
        self.assertEqual(groups[1], [])
        self.assertEqual(groups[2][0]['marker_id'], 'a')
        self.assertEqual(outside[0]['marker_id'], 'elsewhere')
        self.assertEqual(select_seed_in_region(result['candidates'], [105, 105, 125, 125])['marker_id'], 'a')
        for box in ([0, 0, 10, 10], [0, 0, 400, 400]):
            with self.assertRaises(ValueError):
                select_seed_in_region(result['candidates'], box)

    def test_seed_crops_use_full_page_clean_pixels_and_preview_only_rectangles(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            source = Image.new('RGB', (400, 300), 'white')
            # Content outside the module must survive in the seed crop.
            source.putpixel((240, 150), (0, 0, 0))
            module_box = [100, 100, 200, 200]
            module = source.crop(module_box)
            path = output / 'module.png'
            module.save(path)
            hints = [{'kind': 'FAI', 'id': 'f', 'value': '10', 'bbox': [140, 140, 160, 160]},
                     {'kind': 'SPC', 'id': 's', 'value': 'J', 'bbox': [165, 140, 185, 160]}]
            seeds = generate_seed_candidates({'status': 'ok', 'markers': hints}, source.size)['candidates']
            submitted = []
            with patch.object(pipeline, 'call_vision_once', side_effect=AssertionError('Stage 2 called a model')):
                result = pipeline.stage2_generate_module_seeds(full_image=source, module_image=module,
                    module_path=path, module_bbox=module_box, module_index=1, page_index=2,
                    output_dir=output, seeds=seeds, marker_hints=markers_in_region(hints, module_box),
                    on_crop=submitted.append)
            self.assertEqual(result['model_requests'], 0)
            self.assertEqual(len(submitted), 1)
            self.assertEqual(submitted[0].initial_box.to_list(), [50, 50, 250, 250])
            self.assertEqual(submitted[0].source_marker_id, 'f')
            with Image.open(output / result['valid_clusters'][0]['crop_path']) as crop:
                self.assertEqual(crop.tobytes(), source.crop((50, 50, 250, 250)).tobytes())
            with Image.open(output / 'stage2_fai/module_001/spire_marked.png') as marked:
                self.assertEqual(set(marked.getdata()), {(255, 255, 255), (220, 0, 0), (0, 90, 230)})
            self.assertEqual(set(module.getdata()), {(255, 255, 255)})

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

    def test_pymupdf_extracts_per_glyph_tj_without_truncation_or_false_positives(self):
        import fitz

        doc = fitz.open()
        page = doc.new_page(width=600, height=400)
        font = fitz.Font('helv')

        def draw_per_glyph(x, y, text, fontsize=12, y_jitters=None, double_struck=False):
            cx = x
            for i, ch in enumerate(text):
                dy = y_jitters[i] if y_jitters else 0.0
                page.insert_text((cx, y + dy), ch, fontname='helv', fontsize=fontsize)
                if double_struck:
                    page.insert_text((cx + 0.08, y + dy), ch, fontname='helv', fontsize=fontsize)
                cx += font.text_length(ch, fontsize=fontsize)

        draw_per_glyph(100, 100, 'FAI')
        draw_per_glyph(100, 116, '1024')
        draw_per_glyph(160, 100, 'SPC', y_jitters=[0.04, -0.06, 0.04])
        draw_per_glyph(164, 116, 'AB')
        draw_per_glyph(280, 100, 'FAIL')
        draw_per_glyph(280, 116, '99')
        draw_per_glyph(380, 100, 'SPC', double_struck=True)
        draw_per_glyph(384, 116, 'J', double_struck=True)
        # Blank second page with no text layer.
        doc.new_page(width=400, height=300)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pdf_path = root / 'abbyy_like.pdf'
            out_path = root / 'markers.json'
            doc.save(pdf_path)
            doc.close()

            result = extract_pdf_markers(pdf_path, out_path)
            self.assertEqual(result['schema_version'], MARKER_SCHEMA_VERSION)
            self.assertEqual(result['extractor'], MARKER_EXTRACTOR)
            self.assertEqual(result['pages'][0]['status'], 'ok')
            self.assertEqual(result['pages'][1]['status'], 'no_text')
            markers = result['pages'][0]['markers']
            fais = [m for m in markers if m['kind'] == 'FAI']
            spcs = [m for m in markers if m['kind'] == 'SPC']
            self.assertEqual([m['value'] for m in fais], ['1024'])
            self.assertEqual(sorted(m['value'] for m in spcs), ['AB', 'J'])

            page_hints = load_page_markers(out_path, 1, (1200, 800))
            plan = generate_seed_candidates(page_hints, (1200, 800))
            self.assertEqual(plan['status'], 'ok')
            self.assertEqual([c['fai_number'] for c in plan['candidates']], ['1024'])
            self.assertEqual([s['value'] for s in plan['candidates'][0]['spc_candidates']], ['AB'])

    def test_pymupdf_handles_rotated_page_with_nonzero_cropbox(self):
        import fitz

        doc = fitz.open()
        page = doc.new_page(width=600, height=800)
        # Text rotated +90 CCW in unrotated coords becomes visually upright under /Rotate 90.
        page.insert_text((200, 300), 'FAI', fontsize=14, rotate=90)
        page.insert_text((218, 300), '740', fontsize=14, rotate=90)
        # Outside CropBox text must be ignored.
        page.insert_text((15, 20), 'FAI', fontsize=14, rotate=90)
        page.set_cropbox(fitz.Rect(50, 40, 550, 760))
        page.set_rotation(90)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pdf_path = root / 'rotated.pdf'
            out_path = root / 'markers.json'
            doc.save(pdf_path)
            doc.close()

            result = extract_pdf_markers(pdf_path, out_path)
            p1 = result['pages'][0]
            self.assertEqual(p1['status'], 'ok')
            self.assertEqual(p1['rotation'], 90)
            self.assertEqual(p1['size_points'], [720.0, 500.0])
            self.assertEqual(len(p1['markers']), 1)
            self.assertEqual(p1['markers'][0]['kind'], 'FAI')
            self.assertEqual(p1['markers'][0]['value'], '740')

            # Verify mapped marker box covers the actual rendered text pixels.
            with fitz.open(pdf_path) as check_doc:
                pix = check_doc[0].get_pixmap(dpi=72)
                xs, ys = [], []
                for y in range(pix.height):
                    for x in range(pix.width):
                        if pix.pixel(x, y)[0] < 200:
                            xs.append(x)
                            ys.append(y)
            box = p1['markers'][0]['bbox']
            self.assertLessEqual(box[0], min(xs))
            self.assertLessEqual(box[1], min(ys))
            self.assertGreaterEqual(box[2], max(xs))
            self.assertGreaterEqual(box[3], max(ys))

    def test_orchestrator_invalidates_legacy_v1_marker_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            legacy = root / 'legacy.json'
            legacy.write_text(json.dumps({'schema_version': 1, 'pages': []}), encoding='utf-8')
            self.assertFalse(orchestrator._can_reuse_markers(legacy))
            current = root / 'current.json'
            current.write_text(json.dumps({'schema_version': MARKER_SCHEMA_VERSION, 'pages': []}), encoding='utf-8')
            self.assertTrue(orchestrator._can_reuse_markers(current))


if __name__ == '__main__':
    unittest.main()
