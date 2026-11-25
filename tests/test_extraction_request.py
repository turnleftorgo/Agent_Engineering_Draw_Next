import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from web_backend import extraction


class ExtractionRequestTests(unittest.TestCase):
    def test_request_disables_thinking_and_preserves_json_settings(self):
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
                result = extraction._call_model(image, 'http://example.test', 'model', 'key')
        self.assertEqual(result, '{"fields":{}}')
        self.assertEqual(captured['chat_template_kwargs'], {'enable_thinking': False})
        self.assertEqual(captured['temperature'], 0)
        self.assertEqual(captured['max_tokens'], 1600)
        self.assertEqual(captured['response_format'], {'type': 'json_object'})


if __name__ == '__main__':
    unittest.main()
