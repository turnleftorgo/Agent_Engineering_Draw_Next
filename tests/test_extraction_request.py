import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from web_backend import extraction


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


if __name__ == '__main__':
    unittest.main()
