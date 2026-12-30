import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from web_backend import extraction
from web_backend.store import ScanStore


class ExtractionRequestTests(unittest.TestCase):
    def capture_request(self, *args):
        response_payload = {'choices': [{'message': {'content': '{"fields":{}}'}}]}
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(response_payload).encode()

        class Opener:
            def open(self, request, timeout):
                captured.update(json.loads(request.data))
                return Response()

        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'crop.png'
            image.write_bytes(b'image bytes')
            with patch.object(extraction.urllib.request, 'build_opener', return_value=Opener()):
                result = extraction._call_model(image, 'http://example.test', 'model', 'key', *args)
        self.assertEqual(result, '{"fields":{}}')
        return captured

    def test_request_disables_thinking_and_preserves_json_settings(self):
        captured = self.capture_request()
        self.assertEqual(captured['chat_template_kwargs'], {'enable_thinking': False})
        self.assertEqual(captured['temperature'], 0)
        self.assertEqual(captured['max_tokens'], 1600)
        self.assertEqual(captured['response_format'], {'type': 'json_object'})
        self.assertIn('红色矩形框', captured['messages'][0]['content'])
        self.assertIn('红色矩形框', captured['messages'][1]['content'][0]['text'])

    def test_manual_unmarked_prompt_uses_the_same_model_and_field_rules(self):
        marked = self.capture_request()
        unmarked = self.capture_request(None, True)
        system, user = unmarked.pop('messages')
        self.assertEqual(user['content'][1], marked.pop('messages')[1]['content'][1])
        self.assertEqual(unmarked, marked)
        for prompt in (system['content'], user['content'][0]['text']):
            self.assertIn('target_status', prompt)
            self.assertNotIn('红框', prompt)
            self.assertNotIn('红色矩形框', prompt)
        self.assertIn('几何公差特殊规则', system['content'])
        self.assertIn('有符号偏差', system['content'])

    def test_worker_selects_manual_mode_only_for_manual_rows_without_marker(self):
        for manual, marker in ((False, None), (True, '[1,2,3,4]'), (True, None)):
            with self.subTest(manual=manual, marker=marker):
                record = {
                    'run_id': 'run', 'crop_sha256': 'sha', 'crop_version': 3,
                    'effective_crop_path': 'crop.png', 'is_manual': manual, 'marker_bbox': marker,
                }
                store = Mock(spec=extraction.ScanStore)
                with patch.object(extraction, '_call_model', return_value='{"fields":{}}') as call:
                    extraction.EXTRACTION_QUEUED.inc()
                    extraction._run_extraction(store, record, 'id', 'endpoint', 'model', 'key', None)
                args = (Path('crop.png'), 'endpoint', 'model', 'key', None)
                unmarked = manual and not marker
                call.assert_called_once_with(*(args + (True,) if unmarked else args))
                result, status = store.apply_extraction.call_args.args[-2:]
                expected_version = extraction.MANUAL_PROMPT_VERSION if unmarked else extraction.PROMPT_VERSION
                self.assertEqual(result['prompt_version'], expected_version)
                self.assertEqual(status, 'needs_review' if unmarked else 'completed')

    def test_single_unmarked_target_keeps_dimension_and_requires_review_without_number(self):
        for number, review in (('222', False), (None, True), ('?', True)):
            with self.subTest(number=number):
                fields = {'nominal': {'status': 'found', 'value': '1.25'}}
                if number:
                    fields['fai'] = {'status': 'found', 'value': number}
                response = json.dumps({'target_status': 'single', 'fields': fields})
                values, _, needs_review = extraction._parse_response(response, manual_unmarked=True)
                self.assertEqual(values['nominal'], '1.25')
                self.assertEqual(values.get('fai'), None if review else number)
                self.assertEqual(needs_review, review)

    def test_uncertain_target_discards_even_conflicting_found_fields(self):
        fields = {'fai': {'status': 'found', 'value': '222'}, 'nominal': {'status': 'found', 'value': '1.25'}}
        for target in ('ambiguous', 'none', 'unknown', None):
            with self.subTest(target=target):
                response = json.dumps({'target_status': target, 'fields': fields})
                values, normalized, review = extraction._parse_response(response, manual_unmarked=True)
                self.assertTrue(review)
                self.assertEqual(values, {})
                self.assertIsNone(normalized['nominal']['value'])

    def test_legacy_manual_response_requires_an_unambiguous_numeric_fai(self):
        number = {'fai': {'status': 'found', 'value': '022'}}
        for fields, review in (
            (number, False),
            ({**number, 'spc': {'status': 'ambiguous'}}, True),
            ({**number, 'spc': {'status': 'found', 'value': '1'}}, True),
            ({'fai': {'status': 'found', 'value': '1/2'}}, True),
            ({'nominal': {'status': 'found', 'value': '1.25'}}, True),
        ):
            with self.subTest(fields=fields):
                response = json.dumps({'fields': fields})
                values, _, needs_review = extraction._parse_response(response, manual_unmarked=True)
                self.assertEqual(values, {} if review else {'fai': '022'})
                self.assertEqual(needs_review, review)

    def test_prompts_specify_pure_letter_spc_rule_for_marked_and_manual_modes(self):
        marked = self.capture_request()
        unmarked = self.capture_request(None, True)
        for captured in (marked, unmarked):
            system_text = captured['messages'][0]['content']
            user_text = captured['messages'][1]['content'][0]['text']
            self.assertIn('A–Z', system_text)
            self.assertIn('AA–ZZ', system_text)
            self.assertIn('AAA–ZZZ', system_text)
            self.assertIn('绝不会出现数字', system_text)
            self.assertIn('不含数字', user_text)

    def test_parse_response_accepts_and_uppercases_valid_letter_spc_codes(self):
        for raw, expected in (
            ('A', 'A'),
            ('Z', 'Z'),
            ('AA', 'AA'),
            ('ab', 'AB'),
            ('ZZ', 'ZZ'),
            ('aaa', 'AAA'),
            (' zzz ', 'ZZZ'),
        ):
            with self.subTest(raw=raw):
                payload = {
                    'fields': {
                        'fai': {'status': 'found', 'value': '9', 'evidence': 'FAI 9', 'confidence': 1.0},
                        'spc': {'status': 'found', 'value': raw, 'evidence': f'SPC {raw}', 'confidence': 0.95},
                    }
                }
                values, normalized, needs_review = extraction._parse_response(json.dumps(payload))
                self.assertFalse(needs_review)
                self.assertEqual(values['spc'], expected)
                self.assertEqual(normalized['spc']['status'], 'found')
                self.assertEqual(normalized['spc']['value'], expected)
                self.assertEqual(normalized['spc']['confidence'], 0.95)

    def test_parse_response_rejects_numeric_or_invalid_spc_and_marks_review(self):
        for invalid in ('1', '0', '12', 'A1', '1A', 'A-1', 'ABCD', 'SPC', 'spc', 'FAI', '关键'):
            with self.subTest(invalid=invalid):
                payload = {
                    'fields': {
                        'fai': {'status': 'found', 'value': '9', 'evidence': 'FAI 9', 'confidence': 1.0},
                        'spc': {'status': 'found', 'value': invalid, 'evidence': f'SPC {invalid}', 'confidence': 0.9},
                        'nominal': {'status': 'found', 'value': '0.88', 'evidence': '0.88', 'confidence': 1.0},
                    }
                }
                values, normalized, needs_review = extraction._parse_response(json.dumps(payload))
                self.assertTrue(needs_review)
                self.assertNotIn('spc', values)
                self.assertEqual(values['fai'], '9')
                self.assertEqual(values['nominal'], '0.88')
                self.assertEqual(normalized['spc']['status'], 'unreadable')
                self.assertIsNone(normalized['spc']['value'])
                self.assertEqual(normalized['spc']['confidence'], 0.0)
                self.assertEqual(normalized['spc']['evidence'], f'SPC {invalid}')

    def test_manual_unmarked_single_target_enforces_spc_letter_rule(self):
        valid_payload = json.dumps({
            'target_status': 'single',
            'fields': {
                'fai': {'status': 'found', 'value': '222'},
                'spc': {'status': 'found', 'value': 'ab'},
            },
        })
        values, _, needs_review = extraction._parse_response(valid_payload, manual_unmarked=True)
        self.assertEqual(values, {'fai': '222', 'spc': 'AB'})
        self.assertFalse(needs_review)

        invalid_payload = json.dumps({
            'target_status': 'single',
            'fields': {
                'fai': {'status': 'found', 'value': '222'},
                'spc': {'status': 'found', 'value': 'A1'},
            },
        })
        values, normalized, needs_review = extraction._parse_response(invalid_payload, manual_unmarked=True)
        self.assertEqual(values, {'fai': '222'})
        self.assertEqual(normalized['spc']['status'], 'unreadable')
        self.assertIsNone(normalized['spc']['value'])
        self.assertTrue(needs_review)

    def test_select_page1_metadata_crops_filters_fallback_and_plain_title_views(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            crop_dir = root / 'stage1_parallel' / 'crop1'
            crop_dir.mkdir(parents=True)
            for name in ('m1.png', 'm2.png', 'm3.png', 'm4.png'):
                (crop_dir / name).write_bytes(b'png')
            (root / 'stage1_parallel' / 'fallback.png').write_bytes(b'png')

            modules = [
                {'description': '未分区', 'crop_path': 'stage1_parallel/fallback.png'},
                {'description': '中部零件视图，含下方 TOP VIEW 标题', 'crop_path': 'stage1_parallel/crop1/m1.png'},
                {'description': '右下角标题栏，包含公司名、比例等信息', 'crop_path': 'stage1_parallel/crop1/m2.png'},
                {'description': '右上角修订记录表', 'crop_path': 'stage1_parallel/crop1/m3.png'},
            ]
            rev, title = extraction.select_page1_metadata_crops(modules, root)
            self.assertEqual(rev, crop_dir / 'm3.png')
            self.assertEqual(title, crop_dir / 'm2.png')

            # Only fallback -> neither selected.
            rev2, title2 = extraction.select_page1_metadata_crops([modules[0]], root)
            self.assertIsNone(rev2)
            self.assertIsNone(title2)

    def test_page1_metadata_selects_each_crop_independently_and_sends_at_most_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = ScanStore(root / 'db.sqlite', 'test')
            pdf, page = root / 'source.pdf', root / 'page.png'
            rev, title = root / 'stage1-rev.png', root / 'stage1-title.png'
            pdf_rev, pdf_title = root / 'pdf-rev.png', root / 'pdf-title.png'
            for path in (pdf, page, rev, title, pdf_rev, pdf_title, root / 'fallback.png'):
                path.touch()
            modules = [
                {'description': '修订记录表', 'crop_path': rev.name},
                {'description': '标题栏', 'crop_path': title.name},
            ]
            cases = [
                ('both', modules, (pdf_rev, pdf_title), (pdf_rev, pdf_title)),
                ('visual-rev', modules, (None, pdf_title), (rev, pdf_title)),
                ('pdf-error', modules, OSError('unreadable'), (rev, title)),
                ('missing', [{'description': '标题栏', 'crop_path': 'fallback.png'}], (None, None), None),
            ]
            for run_id, visual, located, expected in cases:
                store.create_run(run_id, pdf.name, pdf, root)
                with self.subTest(run_id=run_id), \
                     patch.object(extraction, 'crop_page1_metadata', side_effect=[located]), \
                     patch.object(extraction, '_model_config', return_value=('http://example.test', 'm', 'k')), \
                     patch.object(extraction, '_call_page1_metadata_model', return_value='{}') as model:
                    extraction.extract_page1_metadata(store, run_id, visual, root, pdf_path=pdf, page_path=page)
                    if expected is None:
                        model.assert_not_called()
                    else:
                        model.assert_called_once()
                        self.assertEqual(model.call_args.args[:2], expected)

    def test_page1_metadata_recovers_missing_revision_table_on_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pdf, page = root / 'source.pdf', root / 'page.png'
            rev, title = root / 'pdf-rev.png', root / 'stage1-title.png'
            for path in (pdf, page, rev, title):
                path.touch()
            store = ScanStore(root / 'db.sqlite', 'test')
            store.create_run('resume', pdf.name, pdf, root)
            store.fill_page1_metadata('resume', {'project': 'Saved', 'revision': '01'})
            cached = [{'description': '标题栏', 'crop_path': title.name}]
            response = '{"project":"Changed","revision":"01","author":"A_B","date":"01/14/25"}'
            with patch.object(extraction, 'crop_page1_metadata', return_value=(rev, None)) as locate, \
                 patch.object(extraction, '_model_config', return_value=('http://example.test', 'm', 'k')), \
                 patch.object(extraction, '_call_page1_metadata_model', return_value=response) as model:
                filled = extraction.extract_page1_metadata(
                    store, 'resume', cached, root, pdf_path=pdf, page_path=page,
                )
                self.assertEqual(filled, ['author', 'drawing_date'])
                self.assertEqual(extraction.extract_page1_metadata(
                    store, 'resume', cached, root, pdf_path=pdf, page_path=page,
                ), [])
                locate.assert_called_once()
                model.assert_called_once()
                self.assertEqual(model.call_args.args[:2], (rev, title))
            run = store.get_run('resume')
            self.assertEqual((run['project'], run['revision'], run['author'], run['drawing_date']),
                             ('Saved', '01', 'A_B', '01/14/25'))

    def test_page1_metadata_request_enables_thinking_and_sends_both_images(self):
        response_payload = {
            'choices': [{
                'message': {
                    'content': '<think>对照两图，最新为 B 行。</think>{"project":"DWG, ASSY, X3095","revision":"B","author":"DGHILARDI","date":"05/19/25"}'
                }
            }]
        }
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(response_payload).encode()

        class Opener:
            def open(self, request, timeout):
                captured.update(json.loads(request.data))
                return Response()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rev = root / 'rev.png'
            title = root / 'title.png'
            rev.write_bytes(b'rev-bytes')
            title.write_bytes(b'title-bytes')
            with patch.object(extraction.urllib.request, 'build_opener', return_value=Opener()):
                content = extraction._call_page1_metadata_model(
                    rev, title, 'http://example.test', 'model', 'key',
                )
        self.assertEqual(captured['chat_template_kwargs'], {'enable_thinking': True})
        self.assertNotIn('response_format', captured)
        self.assertEqual(captured['max_tokens'], 4096)
        user_parts = captured['messages'][1]['content']
        image_parts = [part for part in user_parts if part['type'] == 'image_url']
        self.assertEqual(len(image_parts), 2)
        parsed = extraction._parse_page1_metadata_response(content, has_revision=True, has_title=True)
        self.assertEqual(parsed, {
            'project': 'DWG, ASSY, X3095',
            'revision': 'B',
            'author': 'DGHILARDI',
            'date': '05/19/25',
        })

    def test_parse_page1_metadata_response_guards_missing_crop_and_multiline_title(self):
        raw = '<think>thinking...</think>```json\n{"project":"DWG, ASSY,\\nTOPCASE, X3095","revision":"01","author":"APPLE PD","date":"12/18/24"}\n```'
        # Without revision table, author/date from title block must be dropped.
        only_title = extraction._parse_page1_metadata_response(raw, has_revision=False, has_title=True)
        self.assertEqual(only_title, {'project': 'DWG, ASSY, TOPCASE, X3095', 'revision': '01'})
        # Without title block, project must be dropped.
        only_rev = extraction._parse_page1_metadata_response(raw, has_revision=True, has_title=False)
        self.assertEqual(only_rev, {'revision': '01', 'author': 'APPLE PD', 'date': '12/18/24'})

    def test_fill_page1_metadata_respects_user_locks_and_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = ScanStore(root / 'db.sqlite', 'test')
            store.create_run('run', 'a.pdf', root / 'a.pdf', root)
            store.update_run('run', status='processing')
            rec_id = store.upsert_refined_record('run', {
                'page_index': 2, 'candidate_key': 'k1', 'page_width': 100, 'page_height': 100,
                'final_bbox_full_image': [0, 0, 10, 10], 'status': 'finished',
                'refined_crop_path_absolute': str(root / 'c.png'),
                'page_image': str(root / 'p.png'),
            })
            # User locks project at run level (even blank) and edits author on rec_id.
            store.update_run_metadata('run', 'project', 'MANUAL-PROJ')
            store.update_record_fields('run', rec_id, {'author': 'ROW-USER'})
            self.assertTrue(store.needs_page1_metadata('run'))

            filled = store.fill_page1_metadata('run', {
                'project': 'AUTO-PROJ',
                'revision': 'B',
                'author': 'DGHILARDI',
                'date': '05/19/25',
            })
            self.assertEqual(filled, ['revision', 'author', 'drawing_date'])
            run = store.get_run('run')
            self.assertEqual(run['project'], 'MANUAL-PROJ')
            self.assertEqual(run['revision'], 'B')
            self.assertEqual(run['author'], 'DGHILARDI')
            self.assertEqual(run['drawing_date'], '05/19/25')
            self.assertFalse(store.needs_page1_metadata('run'))

            rec = store.get_record('run', rec_id)
            self.assertEqual(rec['project'], 'MANUAL-PROJ')
            self.assertEqual(rec['revision'], 'B')
            self.assertEqual(rec['author'], 'ROW-USER')  # Row-level edit preserved.
            self.assertEqual(rec['drawing_date'], '05/19/25')

            # Cancelled run rejects late fills.
            store.create_run('run2', 'b.pdf', root / 'b.pdf', root)
            store.request_cancellation('run2')
            self.assertFalse(store.needs_page1_metadata('run2'))
            self.assertEqual(store.fill_page1_metadata('run2', {'revision': 'A'}), [])

    def test_page1_metadata_active_state_starts_on_send_and_clears_after_fill_or_error(self):
        from fastapi.testclient import TestClient
        import web_backend.app as app_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            crop_dir = root / 'stage1_parallel' / 'crop1'
            crop_dir.mkdir(parents=True)
            (crop_dir / 'rev.png').write_bytes(b'rev')
            (crop_dir / 'title.png').write_bytes(b'title')
            store = ScanStore(root / 'db.sqlite', 'test')
            store.create_run('run-glow', 'a.pdf', root / 'a.pdf', root)
            store.update_run('run-glow', status='processing')
            modules = [
                {'description': '右上角修订记录表', 'crop_path': 'stage1_parallel/crop1/rev.png'},
                {'description': '右下角标题栏', 'crop_path': 'stage1_parallel/crop1/title.png'},
            ]
            observed: dict[str, list[str]] = {}

            class Response:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    return json.dumps({
                        'choices': [{
                            'message': {
                                'content': '{"project":"DWG, X3095","revision":"B","author":"DGHILARDI","date":"05/19/25"}'
                            }
                        }]
                    }).encode()

            class Opener:
                def open(self, request, timeout):
                    observed['during_send'] = extraction.page1_metadata_extracting_fields('run-glow')
                    with patch.object(app_module, 'STORE', store):
                        from tests._auth_helper import login_admin
                        client = TestClient(app_module.app)
                        login_admin(client)
                        observed['api_active'] = client.get('/api/runs/run-glow').json()['progress']['metadata_extracting_fields']
                    return Response()

            self.assertEqual(extraction.page1_metadata_extracting_fields('run-glow'), [])
            with patch.object(extraction, '_model_config', return_value=('http://example.test', 'm', 'k')), \
                 patch.object(extraction, 'get_enabled_proxy_url', return_value=None), \
                 patch.object(extraction.urllib.request, 'build_opener', return_value=Opener()):
                filled = extraction.extract_page1_metadata(store, 'run-glow', modules, root)

            self.assertEqual(observed['during_send'], ['project', 'revision', 'author', 'drawing_date'])
            self.assertEqual(observed['api_active'], ['project', 'revision', 'author', 'drawing_date'])
            self.assertEqual(filled, ['project', 'revision', 'author', 'drawing_date'])
            self.assertEqual(extraction.page1_metadata_extracting_fields('run-glow'), [])

            # Error path also clears active state cleanly, and single-crop only marks its allowed fields.
            store.create_run('run-err', 'b.pdf', root / 'b.pdf', root)
            store.update_run('run-err', status='processing')
            observed_err: list[str] = []

            class FailingOpener:
                def open(self, request, timeout):
                    observed_err.extend(extraction.page1_metadata_extracting_fields('run-err'))
                    raise RuntimeError('network down')

            with patch.object(extraction, '_model_config', return_value=('http://example.test', 'm', 'k')), \
                 patch.object(extraction, 'get_enabled_proxy_url', return_value=None), \
                 patch.object(extraction.urllib.request, 'build_opener', return_value=FailingOpener()):
                with self.assertRaises(RuntimeError):
                    extraction.extract_page1_metadata(store, 'run-err', [modules[1]], root)

            self.assertEqual(observed_err, ['project', 'revision'])
            self.assertEqual(extraction.page1_metadata_extracting_fields('run-err'), [])

            # Cancelled run hides active fields via API immediately.
            with extraction._METADATA_EXTRACTING_LOCK:
                extraction._METADATA_EXTRACTING['run-err'] = ['project']
            try:
                store.request_cancellation('run-err')
                with patch.object(app_module, 'STORE', store):
                    from tests._auth_helper import login_admin
                    client = TestClient(app_module.app)
                    login_admin(client)
                    self.assertEqual(client.get('/api/runs/run-err').json()['progress']['metadata_extracting_fields'], [])
            finally:
                with extraction._METADATA_EXTRACTING_LOCK:
                    extraction._METADATA_EXTRACTING.pop('run-err', None)


if __name__ == '__main__':
    unittest.main()
