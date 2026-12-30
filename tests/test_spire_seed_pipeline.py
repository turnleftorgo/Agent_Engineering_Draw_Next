"""Offline integration: real pipeline, observations and events; only model responses mocked."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

from PIL import Image

import qwen_module_fai_pipeline as pipeline
from web_backend import orchestrator
from web_backend.store import ScanStore


class SeedPipelineTests(unittest.TestCase):
    def test_stage3_request_uses_historical_fast_defaults_without_thinking(self):
        defaults = pipeline.build_parser().parse_args(['page.png'])
        self.assertEqual(defaults.recovery_temperature, 0.1)
        self.assertEqual(defaults.recovery_max_tokens, 2048)
        client = MagicMock()
        message = MagicMock()
        message.content = '{"action":"finish","expand_sides":[],"reason":"complete","confidence":0.9}'
        message.model_dump.return_value = {'content': message.content}
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason='stop')], usage=None)
        decision = pipeline.call_recovery_agent(client, 'MCEG-DeepSeek-R1', 'inspect',
            ['data:image/png;base64,AA=='], defaults.recovery_max_tokens,
            defaults.recovery_temperature)
        self.assertEqual(decision.action, 'finish')
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs['temperature'], 0.1)
        self.assertEqual(kwargs['max_tokens'], 2048)
        self.assertEqual(kwargs['extra_body'], {'chat_template_kwargs': {'enable_thinking': False}})
        for forbidden in ('reasoning_effort', 'top_p', 'presence_penalty', 'frequency_penalty'):
            self.assertNotIn(forbidden, kwargs)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.image = self.root / 'page.png'
        Image.new('RGB', (1000, 800), 'white').save(self.image)
        self.cache = self.root / 'spire.json'
        self.output = self.root / 'pipeline'
        self.events = self.root / 'events.jsonl'
        self.args = pipeline.build_parser().parse_args([
            str(self.image), '-o', str(self.output), '--spire-markers', str(self.cache),
            '--events-file', str(self.events), '--endpoint', 'http://unused', '--model', 'mock',
            '--recovery-model', 'mock', '--api-key', 'mock'])

    def write_markers(self, status='ok', extra=None):
        markers = [{'id': 'p001_001', 'kind': 'FAI', 'value': '10', 'bbox': [490, 390, 510, 410]},
                   {'id': 'p001_002', 'kind': 'SPC', 'value': 'J', 'bbox': [515, 390, 535, 410]}]
        self.cache.write_text(json.dumps({'pages': [{'page_index': 1, 'status': status,
            'size_points': [1000, 800], 'markers': markers + (extra or [])}]}))

    def run_pipeline(self, action='finish', sides=None):
        # Two overlapping modules. Another marker lies outside both to exercise fallback.
        raw = json.dumps({'objects': [
            {'id': 1, 'bbox': [300, 300, 700, 700], 'description': 'large'},
            {'id': 2, 'bbox': [450, 450, 550, 550], 'description': 'small'}]})
        decision = pipeline.RecoveryDecision(action, sides or [], 'mock complete', .9, 0, '{}', {})
        with patch.object(pipeline, 'create_openai_client', return_value=None), \
             patch.object(pipeline, 'call_vision_once', return_value=(raw, {})) as stage1, \
             patch.object(pipeline, 'request_recovery_decision', return_value=decision) as stage3:
            code = pipeline.run(self.args)
        summary = json.loads((self.output / 'pipeline_results.json').read_text())
        events = [json.loads(line) for line in self.events.read_text().splitlines()]
        return code, summary, events, stage1.call_count, stage3.call_count

    def test_stage2_never_calls_model_and_fallback_retains_uncovered_markers(self):
        self.write_markers(extra=[{'id': 'p001_003', 'kind': 'FAI', 'value': '10',
                                  'bbox': [890, 690, 910, 710]}])
        code, summary, events, front_calls, recovery_calls = self.run_pipeline()
        self.assertEqual(code, 0)
        self.assertEqual(front_calls, 1)  # Only Stage 1 uses the front model.
        self.assertEqual(recovery_calls, 2)
        self.assertEqual(summary['module_count'], 3)
        self.assertEqual(summary['fai_cluster_count'], 2)
        self.assertEqual([m['valid_cluster_count'] for m in summary['stage2']], [0, 1, 1])
        self.assertTrue(all(m['model_requests'] == 0 for m in summary['stage2']))
        ready = [e for e in events if e['type'] == 'refined_crop_ready']
        self.assertEqual(len(ready), 2)
        self.assertEqual(len({e['candidate_key'] for e in ready}), 2)
        first = summary['stage3']['results'][0]
        self.assertEqual(first['initial_bbox_full_image'], [400, 300, 600, 500])
        self.assertEqual(first['rounds'][0]['context_bbox'], [300, 200, 700, 600])
        self.assertIsNone(first['spc_code'])
        detail = self.output / 'stage3_recovery' / first['candidate_key']
        with Image.open(detail / 'initial_crop.png') as crop:
            self.assertEqual(crop.size, (200, 200))
            self.assertEqual(set(crop.getdata()), {(255, 255, 255)})
        with Image.open(detail / 'round_01/observation.png') as observation:
            self.assertEqual(observation.size, (400, 400))
        self.assertEqual(self.args.recovery_max_rounds, 6)
        self.assertEqual(self.args.recovery_step_norm, 250)

    def test_exhausted_recovery_preserves_crop_and_reports_review(self):
        self.write_markers()
        self.args.recovery_max_rounds = 1
        code, summary, events, _, _ = self.run_pipeline('expand', ['right'])
        self.assertEqual(code, 4)
        self.assertEqual(summary['status'], 'partial_error')
        self.assertIn('人工审核', summary['message'])
        ready = [e for e in events if e['type'] == 'refined_crop_ready']
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0]['status'], 'max_rounds_exhausted')
        self.assertFalse(ready[0]['valid'])
        self.assertTrue((self.output / ready[0]['refined_crop_path']).is_file())

    def test_no_text_never_calls_any_model_and_publishes_page(self):
        self.write_markers('no_text')
        with patch.object(pipeline, 'create_openai_client', side_effect=AssertionError('model client created')):
            self.assertEqual(pipeline.run(self.args), 4)
        summary = json.loads((self.output / 'pipeline_results.json').read_text())
        self.assertEqual(summary['status'], 'unsupported')
        self.assertIn('文字层', summary['message'])
        self.assertEqual(summary['stage3']['submitted_crop_count'], 0)
        self.assertEqual(json.loads(self.events.read_text())['type'], 'stage1_complete')

    def test_manual_selection_uses_optional_marker_and_keeps_unmarked_crops_clean(self):
        from fastapi.testclient import TestClient
        import web_backend.app as app_module
        self.write_markers(extra=[{'id': 'p001_003', 'kind': 'FAI', 'value': '11',
                                  'bbox': [690, 390, 710, 410]}])
        (self.root / 'spire_markers.json').write_bytes(self.cache.read_bytes())
        pages = self.root / 'pages'
        pages.mkdir()
        (pages / 'page-1.png').write_bytes(self.image.read_bytes())
        store = ScanStore(self.root / 'db.sqlite', 'test')
        store.create_run('r', 'a.pdf', self.root / 'a.pdf', self.root)
        with patch.object(app_module, 'STORE', store), \
             patch.object(app_module, 'BACKEND_INSTANCE_ID', 'test'), \
             patch.object(app_module, '_queue_extraction_safely', return_value=True) as queue, \
             patch.object(pipeline, 'create_openai_client', side_effect=AssertionError('Stage 2 model')):
            from tests._auth_helper import login_admin
            client = TestClient(app_module.app)
            login_admin(client)
            url = '/api/runs/r/pages/1/audit/detect'
            for box, fai, marker in (
                ([450, 350, 550, 450], '10', [490, 390, 510, 410]),
                ([10, 10, 100, 100], None, None),
                ([400, 300, 800, 500], None, None),
            ):
                with self.subTest(box=box):
                    response = client.post(url, json={'bbox': box})
                    self.assertEqual(response.status_code, 200, response.text)
                    record = response.json()
                    self.assertTrue(record['is_manual'])
                    self.assertEqual(record['fai'], fai)
                    self.assertIsNone(record['spc'])
                    self.assertEqual(record['marker_bbox'], marker)
                    self.assertEqual(record['effective_bbox'], box)
                    queue.assert_called_with(store, 'r', record['id'], priority=True)
                    saved = store.get_record('r', record['id'])
                    with Image.open(saved['effective_crop_path']) as crop:
                        # The source page is white. Only a unique FAI gets a red frame.
                        if marker:
                            self.assertIn((220, 0, 0), {color for _, color in crop.getcolors()})
                        else:
                            self.assertEqual(crop.getextrema(), ((255, 255),) * 3)
            self.assertEqual(client.post(url, json={'bbox': [0, 0, 11, 30]}).status_code, 422)
            self.assertEqual(queue.call_count, 3)
            self.assertEqual(len(store.list_records('r')), 3)

    def test_scheduler_preserves_page_warning_after_extraction(self):
        import time
        from web_backend import task_queue
        store = ScanStore(self.root / 'db.sqlite', 'test')
        store.create_run('r', 'a.pdf', self.root / 'a.pdf', self.root)
        queue = task_queue.TaskQueue(store, self.root, lambda *args: None, max_concurrent_runs=1)

        def process(*args, **kwargs):
            store.update_run('r', status='extracting', error='第 1 页：目标范围未确认完整')

        with patch.object(task_queue, 'process_pdf_run', side_effect=process):
            queue.start()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if store.get_run('r')['status'] in {'completed', 'partial_failed', 'failed'}:
                        break
                    time.sleep(0.02)
            finally:
                queue.stop()
        self.assertEqual(store.get_run('r')['status'], 'partial_failed')
        self.assertIn('目标范围', store.get_run('r')['error'])

    def test_backend_does_not_treat_unsupported_page_as_success(self):
        pdf = self.root / 'source.pdf'
        pdf.write_bytes(b'%PDF-1.4\n')
        store = ScanStore(self.root / 'db.sqlite', 'test')
        store.create_run('r', 'source.pdf', pdf, self.root)

        def command(page_path, output_dir, *unused):
            path = str(output_dir / 'pipeline_results.json')
            body = json.dumps({'status': 'unsupported', 'message': 'PDF 本页没有可提取文字层'})
            return [sys.executable, '-c', f'from pathlib import Path; Path({path!r}).write_text({body!r}); raise SystemExit(4)']

        with patch.object(orchestrator, 'render_pdf', return_value=[self.image]), \
             patch.object(orchestrator, 'prepare_spire_markers', return_value=None), \
             patch.object(orchestrator, 'build_pipeline_command', side_effect=command):
            orchestrator.process_pdf_run(store, 'r')
            orchestrator.wait_for_stage1('r', timeout=5.0)
        run = store.get_run('r')
        self.assertEqual(run['status'], 'failed')
        self.assertIn('第 1 页', run['error'])
        self.assertIn('文字层', run['error'])


if __name__ == '__main__':
    unittest.main()
