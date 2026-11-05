import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aircon_control.louver import DEFAULT_CONFIG
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG
from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.manual import ManualController
from aircon_control.algorithms import load_algorithm


class ManualTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.controller = ManualController(json.loads(DEFAULT_CONFIG.read_text()),
            json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()),
            json.loads(DEFAULT_PCA_CONFIG.read_text()), Path(self.temp.name)/'logs')

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def test_manual_selection_does_not_depend_on_camera_direction_map(self):
        with patch('aircon_control.manual.time.monotonic', return_value=10):
            self.controller.set_target('L4', 45)
        command = self.controller._command(10.1)
        self.assertEqual(command['louver_deg'], [0, 0, 0, 45, 0, 0])
        self.assertEqual(command['source_mode'], 'manual_web')
        self.assertFalse(command['actuation_permitted'])

    def test_expired_lease_and_explicit_release_make_idle(self):
        with patch('aircon_control.manual.time.monotonic', return_value=10):
            self.controller.set_target('L1', 60)
        self.assertEqual(self.controller._command(12)['mode'], 'idle')
        self.controller.release()
        self.assertEqual(self.controller._command(10.1)['mode'], 'idle')

    def test_heartbeat_requires_current_lease(self):
        with self.assertRaises(ValueError):
            self.controller.heartbeat()
        with patch('aircon_control.manual.time.monotonic', return_value=10):
            self.controller.set_target('L2', 30)
        with patch('aircon_control.manual.time.monotonic', return_value=11):
            self.controller.heartbeat()
        self.assertEqual(self.controller.lease_until, 12.5)
        with patch('aircon_control.manual.time.monotonic', return_value=13):
            with self.assertRaises(ValueError):
                self.controller.heartbeat()

    def test_manual_invalid_inputs(self):
        for louver, angle in [('L7', 30), ('L1', 76), ('L2', -1), ('L3', float('nan')), ('L4', True)]:
            with self.assertRaises(ValueError):
                self.controller.set_target(louver, angle)

    def test_manual_status_has_no_actual_motor_feedback(self):
        state = self.controller.state()
        self.assertTrue(state['dry_run'])
        self.assertFalse(state['hardware_enabled'])
        self.assertEqual(state['settled_estimate_deg'], [None]*6)

    def test_algorithm_plugin_contract(self):
        algorithm = load_algorithm('aircon_control.algorithms:RedCapAlgorithm')
        self.assertTrue(callable(algorithm.process))
