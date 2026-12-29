import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import qwen_module_fai_pipeline as pipeline
from web_backend.store import ScanStore
from web_backend import orchestrator


class ParallelPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ScanStore(self.root / 'db.sqlite', 'test')
        self.store.create_run('run', 'test.pdf', self.root / 'test.pdf', self.root)
        self.module_event = {
            'page_index': 1, 'page_width': 1000, 'page_height': 800,
            'modules': [
                {'bbox_pixels': [0, 0, 1000, 800]},
                {'bbox_pixels': [300, 300, 600, 600]},
            ],
        }

    def record(self, key, marker):
        return self.store.upsert_refined_record('run', {
            'page_index': 1, 'candidate_key': key, 'module_index': 0,
            'fai_number': key, 'page_width': 1000, 'page_height': 800,
            'final_bbox_full_image': [0, 0, 1000, 800],
            'marker_bbox_full_image': marker,
            'refined_crop_path_absolute': str(self.root / 'crop.png'),
            'page_image': str(self.root / 'page.png'), 'status': 'finished',
        })

    def test_module_association_before_and_after_crop(self):
        first = self.record('first', [400, 400, 420, 420])
        self.assertIsNone(self.store.get_record('run', first)['module_index'])
        self.store.save_stage1_progress('run', self.module_event)
        self.assertEqual(self.store.get_record('run', first)['module_index'], 2)
        second = self.record('second', [700, 700, 720, 720])
        self.assertEqual(self.store.get_record('run', second)['module_index'], 1)
        self.assertEqual(len(self.store.list_records('run')), 2)

    def test_stage3_seeds_do_not_wait_for_stage1(self):
        image = self.root / 'page.png'
        Image.new('RGB', (1000, 800), 'white').save(image)
        marker_file = self.root / 'spire.json'
        marker_file.write_text(json.dumps({'pages': [{'page_index': 1, 'status': 'ok',
            'size_points': [1000, 800], 'markers': [
                {'id': 'p001_001', 'kind': 'FAI', 'value': '10', 'bbox': [490, 390, 510, 410]}]}]}))
        output = self.root / 'output'
        events = self.root / 'events.jsonl'
        args = pipeline.build_parser().parse_args([str(image), '-o', str(output),
            '--spire-markers', str(marker_file), '--events-file', str(events), '--seeds-only'])
        decision = pipeline.RecoveryDecision('finish', [], 'ok', .9, 0, '{}', {})
        with patch.object(pipeline, 'create_openai_client', return_value=None), \
             patch.object(pipeline, 'stage1_detect_modules', side_effect=AssertionError('stage1 must be independent')), \
             patch.object(pipeline, 'request_recovery_decision', return_value=decision):
            self.assertEqual(pipeline.run(args), 0)
        ready = [json.loads(line) for line in events.read_text().splitlines()]
        ready = [event for event in ready if event['type'] == 'refined_crop_ready']
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0]['module_index'], 0)
        self.assertEqual(ready[0]['marker_bbox_full_image'], [490, 390, 510, 410])

    def test_stage1_adds_whole_page_fallback_for_uncovered_marker(self):
        image = self.root / 'page.png'
        Image.new('RGB', (1000, 800), 'white').save(image)
        markers = self.root / 'spire.json'
        markers.write_text(json.dumps({'pages': [{'page_index': 1, 'status': 'ok',
            'size_points': [1000, 800], 'markers': [
                {'id': 'p001_001', 'kind': 'FAI', 'value': '10', 'bbox': [800, 600, 820, 620]}]}]}))
        events = self.root / 'events.jsonl'
        output = self.root / 'stage1'
        args = pipeline.build_parser().parse_args([str(image), '-o', str(output),
            '--spire-markers', str(markers), '--events-file', str(events), '--stage1-only'])
        raw = json.dumps({'objects': [{'id': 1, 'bbox': [0, 0, 500, 500], 'description': 'part'}]})
        with patch.object(pipeline, 'create_openai_client', return_value=None), \
             patch.object(pipeline, 'call_vision_once', return_value=(raw, {})):
            self.assertEqual(pipeline.run(args), 0)
        event = json.loads(events.read_text())
        self.assertEqual(len(event['modules']), 2)
        self.assertEqual(event['modules'][1]['description'], '未分区')
        self.assertTrue((output / event['modules'][1]['crop_path']).is_file())

    def test_resume_skips_saved_candidates_and_recovers_only_missing(self):
        image = self.root / 'page.png'
        Image.new('RGB', (1000, 800), 'white').save(image)
        markers = self.root / 'spire.json'
        markers.write_text(json.dumps({'pages': [{'page_index': 1, 'status': 'ok',
            'size_points': [1000, 800], 'markers': [
                {'id': 'p001_001', 'kind': 'FAI', 'value': '10', 'bbox': [490, 390, 510, 410]},
                {'id': 'p001_002', 'kind': 'FAI', 'value': '11', 'bbox': [690, 390, 710, 410]}]}]}))
        skipped = self.root / 'skip.json'
        skipped.write_text(json.dumps(['page_0001_FAI_10_p001_001']))
        events = self.root / 'events.jsonl'
        args = pipeline.build_parser().parse_args([str(image), '-o', str(self.root / 'output'),
            '--spire-markers', str(markers), '--events-file', str(events), '--seeds-only',
            '--skip-candidates-file', str(skipped)])
        decision = pipeline.RecoveryDecision('finish', [], 'ok', .9, 0, '{}', {})
        with patch.object(pipeline, 'create_openai_client', return_value=None), \
             patch.object(pipeline, 'request_recovery_decision', return_value=decision) as recovery:
            self.assertEqual(pipeline.run(args), 0)
        ready = [json.loads(line) for line in events.read_text().splitlines()]
        ready = [event for event in ready if event['type'] == 'refined_crop_ready']
        self.assertEqual([event['fai_number'] for event in ready], ['11'])
        self.assertEqual(recovery.call_count, 1)

    def test_refined_crop_is_submitted_while_page_is_processing(self):
        pdf = self.root / 'test.pdf'
        pdf.write_bytes(b'%PDF-1.4\n')
        page = self.root / 'page-1.png'
        Image.new('RGB', (100, 100), 'white').save(page)
        observations = []

        def command(page_path, output, events, page_index, page_total, markers):
            crop = output / 'crop.png'
            Image.new('RGB', (20, 20), 'white').save(crop)
            event = {'type': 'refined_crop_ready', 'page_index': 1,
                'page_width': 100, 'page_height': 100, 'candidate_key': 'fai-1',
                'fai_number': '1', 'module_index': 0, 'status': 'finished',
                'output_dir': str(output), 'refined_crop_path': 'crop.png',
                'page_image': str(page_path), 'final_bbox_full_image': [0, 0, 20, 20],
                'marker_bbox_full_image': [2, 2, 6, 6]}
            script = (f'from pathlib import Path; import time; '
                      f'Path({str(events)!r}).write_text({json.dumps(event)!r} + "\\n"); '
                      f'time.sleep(0.6); '
                      f'Path({str(output / "pipeline_results.json")!r}).write_text({json.dumps({"status": "ok"})!r})')
            return [sys.executable, '-c', script]

        with patch.object(orchestrator, 'render_pdf', return_value=[page]), \
             patch.object(orchestrator, 'prepare_spire_markers', return_value=None), \
             patch.object(orchestrator, 'submit_stage1') as stage1, \
             patch.object(orchestrator, 'build_pipeline_command', side_effect=command):
            orchestrator.process_pdf_run(self.store, 'run',
                lambda run_id, record_id: observations.append((self.store.get_run(run_id)['status'], record_id)))
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0][0], 'processing')
        self.assertEqual(stage1.call_count, 1)
        self.assertEqual(self.store.get_run('run')['status'], 'extracting')

    def test_stage1_runs_only_for_page_one_while_recording_all_page_dimensions(self):
        pdf = self.root / 'test.pdf'
        pdf.write_bytes(b'%PDF-1.4\n')
        page1 = self.root / 'page-1.png'
        page2 = self.root / 'page-2.png'
        page3 = self.root / 'page-3.png'
        Image.new('RGB', (400, 300), 'white').save(page1)
        Image.new('RGB', (500, 350), 'white').save(page2)
        Image.new('RGB', (600, 420), 'white').save(page3)

        def noop_command(page_path, output, events, page_index, page_total, markers):
            script = (
                f'from pathlib import Path; '
                f'Path({str(output / "pipeline_results.json")!r}).write_text(\'{{"status": "ok"}}\')'
            )
            return [sys.executable, '-c', script]

        with patch.object(orchestrator, 'render_pdf', return_value=[page1, page2, page3]), \
             patch.object(orchestrator, 'prepare_spire_markers', return_value=None), \
             patch.object(orchestrator, 'submit_stage1', wraps=orchestrator.submit_stage1) as stage1, \
             patch.object(orchestrator, 'build_pipeline_command', side_effect=noop_command), \
             patch.object(orchestrator, 'extract_page1_metadata', return_value=[]) as extract, \
             ThreadPoolExecutor(max_workers=1) as executor, \
             patch.object(orchestrator, '_STAGE1_EXECUTOR', executor):
            orchestrator.process_pdf_run(self.store, 'run')

        self.assertEqual(stage1.call_count, 1)
        # submit_stage1(store, run_id, page_path, output_dir, page_index, ...)
        self.assertEqual(stage1.call_args.args[4], 1)
        # No visual detections: the metadata worker must still have both originals.
        extract.assert_called_once()
        self.assertEqual(extract.call_args.kwargs, {'pdf_path': pdf, 'page_path': page1})
        self.assertEqual(extract.call_args.args[2][0]['crop_path'], 'stage1_parallel/fallback.png')
        progress = self.store.get_progress('run')
        dims = {page['page_index']: (page['page_width'], page['page_height']) for page in progress['pages']}
        self.assertEqual(dims, {1: (400, 300), 2: (500, 350), 3: (600, 420)})

    def test_resume_passes_originals_to_metadata_when_cached_modules_lack_revision_table(self):
        pdf = self.root / 'test.pdf'
        pdf.write_bytes(b'%PDF-1.4\n')
        page = self.root / 'pages' / 'page-1.png'
        page.parent.mkdir()
        Image.new('RGB', (1000, 800), 'white').save(page)
        output = self.root / 'pipeline' / 'page_0001'
        output.mkdir(parents=True)
        (output / 'pipeline_results.json').write_text('{"status":"ok"}')
        (self.root / 'spire_markers.json').write_text('{"schema_version":2,"pages":[]}')
        modules = [{'description': '标题栏', 'crop_path': 'stage1_parallel/crop1/title.png'}]
        self.store.save_stage1_progress('run', {**self.module_event, 'modules': modules})
        self.store.fill_page1_metadata('run', {'project': 'Window', 'revision': '01'})
        self.store.update_run('run', status='interrupted', total_pages=1)
        self.assertTrue(self.store.resume_run('run'))

        with patch.object(orchestrator, 'submit_stage1') as stage1, \
             patch.object(orchestrator.subprocess, 'Popen', side_effect=AssertionError('unexpected rerun')) as popen, \
             patch.object(orchestrator, 'extract_page1_metadata', return_value=[]) as extract, \
             ThreadPoolExecutor(max_workers=1) as executor, \
             patch.object(orchestrator, '_STAGE1_EXECUTOR', executor):
            orchestrator.process_pdf_run(self.store, 'run')

        stage1.assert_not_called()
        popen.assert_not_called()
        extract.assert_called_once_with(self.store, 'run', modules, output, pdf_path=pdf, page_path=page)
        self.assertEqual(orchestrator.stage1_pending('run'), 0)


if __name__ == '__main__':
    unittest.main()
