import copy
import json
import unittest

from aircon_control.louver import DEFAULT_CONFIG, LouverCommandBuilder


class LouverTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(DEFAULT_CONFIG.read_text())
        self.decision = dict(time_s=1., frame_index=15, status='tracking',
                             selected_sector='S2', raw_center_px=[100, 200],
                             geometry='virtual_image_sectors')

    def test_mapping_and_louver_specific_opening(self):
        self.config['sector_to_louver']['S2'] = 'L5'
        self.config['sector_to_louver']['S5'] = 'L2'
        self.config['open_deg'][4] = 55
        cmd = LouverCommandBuilder(self.config).build(self.decision)
        self.assertEqual(cmd['target_louver'], 'L5')
        self.assertEqual(cmd['louver_deg'], [0, 0, 0, 0, 55, 0])
        self.assertFalse(cmd['actuation_permitted'])
        self.assertTrue(cmd['dry_run'])

    def test_default_command_lifetime_is_1200_ms(self):
        cmd = LouverCommandBuilder(self.config).build(self.decision)
        self.assertEqual(cmd['valid_for_ms'], 1200)

    def test_all_unusable_states_ignore_stale_sector(self):
        builder = LouverCommandBuilder(self.config)
        for state in ('waiting', 'target_lost', 'center_deadzone', 'stopped', 'unknown'):
            decision = dict(self.decision, status=state)
            cmd = builder.build(decision)
            self.assertEqual(cmd['mode'], 'idle')
            self.assertEqual(cmd['louver_deg'], [0]*6)
            self.assertIsNone(cmd['target_louver'])
            self.assertTrue(cmd['fan_stop_required'])
        self.assertEqual(builder.sequence, 5)

    def test_missing_center_or_unconfirmed_sector_is_idle(self):
        for change in ({'raw_center_px': None}, {'selected_sector': None},
                       {'selected_sector': 'S9'}, {'raw_center_px': [float('nan'), 1]}):
            cmd = LouverCommandBuilder(self.config).build(dict(self.decision, **change))
            self.assertEqual(cmd['mode'], 'idle')

    def test_terminal_command_and_sequence(self):
        builder = LouverCommandBuilder(self.config, session_id='test')
        first = builder.build(self.decision)
        last = builder.build(self.decision, stop_reason='run_completed')
        self.assertEqual((first['sequence'], last['sequence']), (1, 2))
        self.assertEqual(last['session_id'], 'test')
        self.assertEqual(last['mode'], 'idle')

    def test_reject_invalid_config(self):
        for key, value in [('open_deg', [90]*6), ('open_deg', [float('nan')]*6),
                           ('idle_deg', [0]*5), ('valid_for_ms', True),
                           ('servo_calibration_verified', True),
                           ('direction_mapping_calibrated', 'false')]:
            config = copy.deepcopy(self.config)
            config[key] = value
            with self.assertRaises(ValueError):
                LouverCommandBuilder(config)
        self.config['sector_to_louver']['S2'] = 'L1'
        with self.assertRaises(ValueError):
            LouverCommandBuilder(self.config)

    def test_servo_points_can_be_configured_without_enabling_actuation(self):
        self.config['servo_calibration']['L1'] = dict(pca_channel=0, points=[
            dict(louver_deg=0, pulse_us=1700), dict(louver_deg=75, pulse_us=900)])
        cmd = LouverCommandBuilder(self.config).build(self.decision)
        self.assertFalse(cmd['actuation_permitted'])
        self.assertNotIn('pulse_us', cmd)


if __name__ == '__main__':
    unittest.main()
