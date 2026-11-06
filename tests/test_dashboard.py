"""Dashboard read models must not change control ownership or claim feedback."""
import json
from pathlib import Path
import tempfile
import unittest

from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.louver import DEFAULT_CONFIG
from aircon_control.manual import ManualController
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG


class DashboardDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.controller = ManualController(*(json.loads(path.read_text()) for path in
            (DEFAULT_CONFIG, DEFAULT_SCHEDULER_CONFIG, DEFAULT_PCA_CONFIG)), Path(self.temp.name)/'run')
        for now in (0., 1., 2., 3.):
            self.controller.scheduler.submit(self.controller._command(now), now)
            self.controller._record(self.controller.scheduler.tick(now))

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def test_logs_preserve_batch_angles_and_result_without_claiming_writes(self):
        page = self.controller.transmissions(limit=1)
        self.assertEqual(page['total'], 3)
        self.assertEqual(page['next_before'], 2)
        row = page['items'][0]
        self.assertEqual(row['id'], 3)
        self.assertEqual(row['moves'], row['event']['moves'])
        self.assertEqual(row['moves'], [dict(louver=o['louver'], opening_deg=o['opening_deg']) for o in row['adapter']['operations']])
        self.assertEqual(row['status'], 'blocked_missing_calibration')
        self.assertTrue(row['dry_run'])
        self.assertEqual(row['writes_performed'], 0)
        self.assertIn('+00:00', row['recorded_at'])
        self.assertNotIn('measured_deg', row)
        older = self.controller.transmissions(before=page['next_before'], limit=1)
        self.assertEqual(older['items'][0]['id'], 2)
        self.assertEqual(older['next_before'], 1)

    def test_reading_dashboard_does_not_generate_commands_or_change_mode(self):
        previous = self.controller.builder.sequence
        state = self.controller.state()
        self.controller.transmissions()
        self.controller.state()
        self.assertEqual(self.controller.builder.sequence, previous)
        self.assertEqual(state['control_mode'], 'manual')
        self.assertEqual(state['requested_command']['louver_deg'], [0]*6)
        self.assertEqual(len(state['recent_transmissions']), 3)
        self.assertNotIn('event', state['recent_transmissions'][0])

    def test_log_cursors_and_limits_are_bounded(self):
        for params in [dict(limit=0), dict(limit=101), dict(before=-1), dict(before=4), dict(limit=True)]:
            with self.assertRaises(ValueError):
                self.controller.transmissions(**params)
        self.assertEqual(self.controller.transmissions(before=0)['items'], [])
