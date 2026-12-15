import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

import cv2
import numpy as np

from aircon_control import calibrate, web_server
from aircon_control.fusion_calibrate import CalibrationSession, make_calibration_server
from aircon_control.sources import Frame


class ClickCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'registration.json'
        self.session = CalibrationSession(Mock(), Mock(), self.path)
        self.stamp = time.monotonic()
        self.session.rgb = Frame(0, 0, np.zeros((240, 320, 3), 'uint8'), self.stamp)
        self.session.buffer.add(Frame(0, 0, np.full((24, 32), 30., 'float32'), self.stamp))

    def points(self):
        self.session.command(dict(action='freeze'))
        for p, q in zip([[0, 0], [319, 0], [319, 239], [0, 239]], [[0, 0], [31, 0], [31, 23], [0, 23]]):
            self.session.command(dict(action='point', side='rgb', point=p))
            self.session.command(dict(action='point', side='thermal', point=q))

    def test_freeze_click_cancel_delete_reset_and_save_load(self):
        with self.assertRaisesRegex(ValueError, 'Freeze'):
            self.session.command(dict(action='point', side='rgb', point=[10, 10]))
        self.session.command(dict(action='freeze'))
        with self.assertRaisesRegex(ValueError, 'RGB point first'):
            self.session.command(dict(action='point', side='thermal', point=[1, 1]))
        self.session.command(dict(action='point', side='rgb', point=[10.25, 20.75]))
        self.assertEqual(self.session.state()['pending'], [10.25, 20.75])
        self.session.command(dict(action='undo'))
        self.assertIsNone(self.session.pending)
        self.points()
        self.session.command(dict(action='compute'))
        self.assertLess(self.session.calibration.rms_error_px, .001)
        self.assertFalse(self.path.exists())
        self.session.command(dict(action='save'))
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['rgb_size'], [320, 240])
        self.assertEqual(saved['thermal_size'], [32, 24])
        image = cv2.imdecode(np.frombuffer(self.session.image('overlay'), 'uint8'), cv2.IMREAD_COLOR)
        self.assertEqual(image.shape[:2], (240, 320))
        self.session.command(dict(action='delete', index=2))
        with self.assertRaises(ValueError):
            self.session.command(dict(action='compute'))
        self.session.command(dict(action='reset'))
        self.assertEqual(self.session.points, [])
        self.session.command(dict(action='load', data=saved))
        self.assertEqual(len(self.session.points), 4)
        self.session.command(dict(action='live'))
        self.assertFalse(self.session.state()['frozen'])

    def test_bad_points_never_overwrite_output(self):
        self.path.write_text('original')
        self.session.command(dict(action='freeze'))
        for i in range(4):
            self.session.command(dict(action='point', side='rgb', point=[i*10, i*10]))
            self.session.command(dict(action='point', side='thermal', point=[i, i]))
        with self.assertRaises(ValueError):
            self.session.command(dict(action='save'))
        self.assertEqual(self.path.read_text(), 'original')

    def test_http_loopback_assets_token_and_point_command(self):
        self.points()
        server = make_calibration_server(self.session, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            with urllib.request.urlopen(base+'/api/session') as response:
                token = json.load(response)['token']
            for route in ('/', '/calibration.js', '/calibration.css', '/rgb.jpg', '/thermal.jpg'):
                with urllib.request.urlopen(base+route) as response:
                    self.assertEqual(response.status, 200)
                    self.assertTrue(response.read())
            for headers in ({}, {'X-Control-Token': token, 'Origin': 'https://example.org'}):
                request = urllib.request.Request(base+'/api/calibrate', data=b'{"action":"compute"}', headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(request)
                self.assertEqual(exc.exception.code, 403)
            request = urllib.request.Request(base+'/api/calibrate', data=b'{"action":"compute"}', headers={'X-Control-Token': token})
            with urllib.request.urlopen(request) as response:
                self.assertIsNotNone(json.load(response)['calibration'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


class CommandCompatibilityTests(unittest.TestCase):
    def test_click_cli_and_existing_servo_cli_dispatch(self):
        with patch('sys.argv', ['aircon-calibrate', '--camera', '0', '--thermal-serial', 'mock', '--output', 'calibration.json']), \
                patch('aircon_control.fusion_calibrate.run') as run:
            calibrate.main()
            self.assertEqual(run.call_args.args[0].camera, 0)
        with patch('sys.argv', ['aircon-calibrate', '--backend', 'pi-pca9685', '--louver', 'L1', '--output', 'calib.json']), \
                patch.object(calibrate, '_backend') as backend, patch('builtins.input', return_value='q'), patch('builtins.print'):
            calibrate.main()
            backend.assert_called_once()
            backend.return_value.close.assert_called_once()

    def run_web(self, argv):
        algorithm = Mock(metadata={})
        controller = Mock()
        server = Mock(server_port=8080)
        server.serve_forever.side_effect = KeyboardInterrupt
        with patch('sys.argv', ['aircon-web', *argv]), patch.object(web_server, 'algorithm_from_args', return_value=algorithm) as builder, \
                patch('aircon_control.live.LiveController', return_value=controller) as constructor, \
                patch.object(web_server, 'make_server', return_value=server), patch('builtins.print'):
            web_server._main()
            return builder.call_args.args[0], constructor.call_args, algorithm

    def test_legacy_command_and_new_dual_input_command(self):
        args, call, algorithm = self.run_web(['--camera', '0', '--algorithm', 'yolo26n_v2', '--strategy', 'direct'])
        self.assertEqual(args.strategy, 'direct')
        self.assertFalse(call.kwargs['enable_hardware'])
        algorithm.attach_thermal.assert_not_called()
        args, call, algorithm = self.run_web(['--camera', '0', '--thermal-serial', 'mock', '--algorithm', 'yolo26n_thermal_v3',
                                             '--fusion-calibration', 'calibration.json', '--allocation-interval-s', '30',
                                             '--min-airflow-s', '30', '--wait-scale-s', '60'])
        self.assertEqual(args.wait_scale_s, 60)
        self.assertEqual(call.kwargs['sensor'], 'rgb')
        self.assertFalse(call.kwargs['enable_hardware'])
        algorithm.attach_thermal.assert_called_once()
        # New mode still supports one target without thermal/calibration.
        _, _, algorithm = self.run_web(['--camera', '0', '--algorithm', 'yolo26n_thermal_v3'])
        algorithm.attach_thermal.assert_not_called()

    def test_dual_inputs_remain_rejected_outside_fusion_and_bench_guards_unchanged(self):
        commands = [
            ['--camera', '0', '--thermal-serial', 'mock', '--algorithm', 'thermal_v2'],
            ['--camera', '0', '--thermal-serial', 'mock', '--algorithm', 'yolo26n_v2'],
            ['--camera', '0', '--algorithm', 'yolo26n_thermal_v3', '--enable-hardware', '--bench-servo-only'],
            ['--camera', '0', '--algorithm', 'yolo26n_thermal_v3', '--live-actuation'],
            ['--video', 'example.mp4', '--algorithm', 'yolo26n_thermal_v3'],
        ]
        for command in commands:
            with self.subTest(command=command), patch('sys.argv', ['aircon-web', *command]), \
                    patch.object(web_server, 'algorithm_from_args') as builder, patch('sys.stderr'):
                with self.assertRaises(SystemExit) as exc:
                    web_server._main()
                self.assertEqual(exc.exception.code, 2)
                builder.assert_not_called()


if __name__ == '__main__':
    unittest.main()
