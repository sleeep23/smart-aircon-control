import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request

import cv2
import numpy as np

from aircon_control.algorithms import RedCapAlgorithm
from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.live import LiveController
from aircon_control.louver import DEFAULT_CONFIG
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG
from aircon_control.sources import Frame
from aircon_control.web_server import make_server


class MarkerSource:
    def __init__(self):
        self.closed = False

    def __iter__(self):
        for i in range(20):
            image = np.zeros((240, 320, 3), dtype=np.uint8)
            cv2.circle(image, (240, 120), 9, (0, 0, 255), -1)
            yield Frame(i, i*.05, image)

    def close(self):
        self.closed = True


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.source = MarkerSource()
        self.configs = [json.loads(path.read_text()) for path in
                       (DEFAULT_CONFIG, DEFAULT_SCHEDULER_CONFIG, DEFAULT_PCA_CONFIG)]
        self.controller = LiveController(*self.configs, Path(self.temp.name)/'logs',
            source_factory=lambda: self.source, algorithm=RedCapAlgorithm())

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def wait_for(self, predicate):
        until = time.monotonic()+4
        while time.monotonic() < until:
            if predicate():
                return
            time.sleep(.01)
        self.fail('Timed out waiting for live state')

    def test_marker_to_angles_stream_and_eof_idle(self):
        self.controller.set_mode('auto')
        self.controller.start()
        self.wait_for(lambda: self.controller.state()['vision']['decision'] is not None and
                      self.controller.state()['vision']['decision']['selected_sector'] == 'S1')
        state = self.controller.state()
        self.assertTrue(state['dry_run'])
        self.assertFalse(state['hardware_enabled'])
        self.wait_for(lambda: self.controller.state()['requested_command']['mode'] == 'target')
        self.assertEqual(self.controller.state()['requested_command']['louver_deg'], [60, 0, 0, 0, 0, 0])
        server = make_server(self.controller, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            with urllib.request.urlopen(base+'/api/session', timeout=3) as response:
                token = json.load(response)['token']
            request = urllib.request.Request(base+'/api/control/mode', data=b'{"mode":"manual"}',
                headers={'X-Control-Token': token, 'Content-Type': 'application/json'})
            with urllib.request.urlopen(request, timeout=3) as response:
                self.assertEqual(json.load(response)['control_mode'], 'manual')
            self.controller.set_mode('auto')
            with urllib.request.urlopen(f'http://127.0.0.1:{server.server_port}/stream.mjpg', timeout=3) as response:
                self.assertIn('multipart', response.headers['Content-Type'])
                self.assertEqual(response.readline(), b'--frame\r\n')
                self.assertEqual(response.readline(), b'Content-Type: image/jpeg\r\n')
                length = int(response.readline().split(b':')[1])
                response.readline()
                image = cv2.imdecode(np.frombuffer(response.read(length), dtype=np.uint8), cv2.IMREAD_COLOR)
                self.assertEqual(image.shape, (240, 320, 3))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.wait_for(lambda: self.controller.state()['vision']['status'] == 'ended')
        self.wait_for(lambda: self.controller.state()['requested_command']['mode'] == 'idle')
        self.assertTrue(self.controller.state()['vision']['stale'])
        self.assertTrue(self.source.closed)

    def test_mode_ownership_and_stale_observation(self):
        for i in range(1, 7):
            self.controller.set_target(f'L{i}', 30)
            self.assertEqual(self.controller._command(time.monotonic())['louver_deg'][i-1], 30)
        self.controller.set_mode('auto')
        with self.assertRaises(ValueError):
            self.controller.set_target('L1', 20)
        self.controller.camera_status = 'running'
        self.controller.decision = dict(status='tracking', selected_sector='S2', raw_center_px=[100, 50])
        self.controller.observed_at = 10
        self.assertEqual(self.controller._command(10.1)['target_louver'], 'L2')
        self.assertEqual(self.controller._command(11.19)['target_louver'], 'L2')
        self.assertEqual(self.controller._command(11.21)['mode'], 'idle')
        self.controller.set_mode('manual')
        self.assertEqual(self.controller._command(11.21)['mode'], 'idle')
        self.assertIsNone(self.controller.target)
        with self.assertRaises(ValueError):
            self.controller.set_mode('invalid')

    def test_hardware_rejected_before_backend_construction(self):
        with patch('aircon_control.manual.GpioServoBackend') as backend:
            with self.assertRaises(ValueError):
                LiveController(*self.configs, Path(self.temp.name)/'other', source_factory=lambda: self.source,
                    algorithm=RedCapAlgorithm(), enable_hardware=True)
            backend.assert_not_called()

    def test_recent_preview_does_not_revalidate_a_slow_control_observation(self):
        self.controller.set_mode('auto')
        self.controller.camera_status = 'running'
        self.controller.observed_at = 0.
        self.controller.preview_updated_at = 1.2
        self.controller.decision = dict(status='tracking', selected_sector='S3', raw_center_px=[100, 50])
        with patch('aircon_control.live.time.monotonic', return_value=1.3):
            vision = self.controller.state()['vision']
        self.assertFalse(vision['preview_stale'])
        self.assertTrue(vision['stale'])
        self.assertEqual(self.controller._command(1.3)['mode'], 'idle')

    def test_yolo_latency_is_accepted_until_1200_ms_and_loss_still_idles(self):
        self.controller.set_mode('auto')
        self.controller.camera_status = 'running'
        self.controller.observed_at = 0.
        self.controller.preview_updated_at = .5
        self.controller.decision = dict(status='tracking', selected_sector='S3', raw_center_px=[100, 50])
        self.assertEqual(self.controller._command(.564)['target_louver'], 'L3')
        self.assertEqual(self.controller._command(1.199)['target_louver'], 'L3')
        self.assertEqual(self.controller._command(1.2)['mode'], 'idle')
        self.controller.decision = dict(status='target_lost', selected_sector='S3', raw_center_px=[100, 50])
        self.assertEqual(self.controller._command(.7)['mode'], 'idle')

    def test_source_failure_keeps_manual_available_and_auto_idle(self):
        def broken():
            raise RuntimeError('Camera unavailable')
        self.controller.source_factory = broken
        self.controller.start()
        self.wait_for(lambda: self.controller.state()['vision']['status'] == 'error')
        self.controller.set_target('L6', 25)
        self.assertEqual(self.controller._command(time.monotonic())['louver_deg'][5], 25)
        self.controller.set_mode('auto')
        self.assertEqual(self.controller._command(time.monotonic())['mode'], 'idle')
        self.assertEqual(self.controller.state()['vision']['error'], 'Camera unavailable')

    def test_slow_inference_skips_overwritten_frames(self):
        delegate = RedCapAlgorithm()
        class SlowAlgorithm:
            def process(self, frame):
                time.sleep(.15)
                return delegate.process(frame)
        self.controller.algorithm = SlowAlgorithm()
        self.controller.start()
        self.wait_for(lambda: self.source.closed)
        self.wait_for(lambda: self.controller.jpeg_sequence == self.controller.raw_sequence)
        self.assertEqual(self.controller.raw_sequence, 20)
        self.assertLess(self.controller.processed, 15)
        self.assertEqual(self.controller.state()['vision']['decision']['frame_index'], 19)
