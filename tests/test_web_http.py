import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from aircon_control.louver import DEFAULT_CONFIG
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG
from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.manual import ManualController
from aircon_control.web_server import make_server


class WebHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.controller = ManualController(json.loads(DEFAULT_CONFIG.read_text()),
            json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()), json.loads(DEFAULT_PCA_CONFIG.read_text()),
            Path(cls.temp.name)/'logs')
        cls.server = make_server(cls.controller, 0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.controller.close()
        cls.temp.cleanup()

    def request(self, path, body=None, headers=None):
        request = urllib.request.Request(self.base+path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def headers(self):
        _, data = self.request('/api/session')
        return {'X-Control-Token': data['token'], 'Content-Type': 'application/json'}

    def test_missing_session_and_cross_origin_rejected(self):
        target = {'louver': 'L1', 'opening_deg': 45}
        self.assertEqual(self.request('/api/manual/target', target)[0], 403)
        self.assertEqual(self.request('/api/manual/target', target,
            {**self.headers(), 'Origin': 'http://untrusted.invalid'})[0], 403)

    def test_invalid_angles_and_unknown_fields_rejected(self):
        for target in [{'louver': 'L1', 'opening_deg': 99},
                       {'louver': 'L2', 'opening_deg': True},
                       {'louver': 'L1', 'opening_deg': 30, 'extra': 1}]:
            self.assertEqual(self.request('/api/manual/target', target, self.headers())[0], 400)

    def test_target_then_release_remains_dry_run(self):
        headers = self.headers()
        code, state = self.request('/api/manual/target', {'louver': 'L3', 'opening_deg': 45}, headers)
        self.assertEqual(code, 200)
        self.assertEqual(state['target'], {'louver': 'L3', 'opening_deg': 45})
        self.assertTrue(state['dry_run'])
        self.assertFalse(state['hardware_enabled'])
        code, state = self.request('/api/manual/stop', {}, headers)
        self.assertEqual(code, 200)
        self.assertIsNone(state['target'])
