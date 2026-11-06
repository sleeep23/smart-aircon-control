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

    def test_log_api_and_download_and_invalid_cursor(self):
        code, data = self.request('/api/logs?limit=50')
        self.assertEqual(code, 200)
        self.assertIn('items', data)
        self.assertEqual(self.request('/api/logs?limit=101')[0], 400)
        self.assertEqual(self.request('/api/logs?before=-1')[0], 400)
        with urllib.request.urlopen(self.base+'/api/logs/transmissions.jsonl', timeout=3) as response:
            self.assertIn('attachment', response.headers['Content-Disposition'])
            self.assertEqual(int(response.headers['Content-Length']), len(response.read()))
        self.assertEqual(self.request('/api/logs/not-allowed.jsonl')[0], 404)

    def test_bundled_dashboard_and_asset_paths(self):
        import re
        with urllib.request.urlopen(self.base+'/', timeout=3) as response:
            html = response.read().decode()
            self.assertIn('lang="ko"', html)
            self.assertIn('style-src-attr', response.headers['Content-Security-Policy'])
        assets = re.findall(r'(?:src|href)="(/assets/[^\"]+)"', html)
        self.assertEqual(len(assets), 2)
        for asset in assets:
            with urllib.request.urlopen(self.base+asset, timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertGreater(len(response.read()), 100)
        self.assertEqual(self.request('/assets/../manual.py')[0], 404)

    def test_rotated_logs_download_and_paging_match_retained_records(self):
        from aircon_control.log_storage import LogPolicy
        with tempfile.TemporaryDirectory() as directory:
            controller = ManualController(json.loads(DEFAULT_CONFIG.read_text()),
                json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()), json.loads(DEFAULT_PCA_CONFIG.read_text()),
                Path(directory)/'rotating', log_policy=LogPolicy(file_bytes=4096, backups=1))
            for tick in range(20):
                controller.target = {'louver': 'L1', 'opening_deg': 20 if tick % 2 else 60}
                controller.lease_until = 1000.
                controller.scheduler.submit(controller._command(float(tick)), float(tick))
                controller._record(controller.scheduler.tick(float(tick)))
            server = make_server(controller, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{server.server_port}'
            try:
                with urllib.request.urlopen(base+'/api/logs', timeout=3) as response:
                    page = json.load(response)
                self.assertGreater(page['pruned'], 0)
                with urllib.request.urlopen(base+'/api/logs/transmissions.jsonl', timeout=3) as response:
                    body = response.read()
                    self.assertEqual(len(body), int(response.headers['Content-Length']))
                rows = [json.loads(line) for line in body.splitlines()]
                self.assertEqual([r['id'] for r in rows], [r['id'] for r in page['items'][::-1]])
                self.assertEqual(page['retained'], len(rows))
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
                controller.close()
