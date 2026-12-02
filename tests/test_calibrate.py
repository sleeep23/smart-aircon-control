import json
import unittest

from aircon_control.calibrate import Session, apply_points, jog_config
from aircon_control.louver import LOUVERS
from aircon_control.pca_servo import DEFAULT_PCA_SERVO_CONFIG, PcaServoBackend, validate_pca_servo

from test_live_actuation import FakePca


class CalibrateTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads(DEFAULT_PCA_SERVO_CONFIG.read_text())

    def test_jog_maps_only_the_chosen_louver(self):
        jog = jog_config(self.config, 'L3')
        self.assertEqual([n for n in LOUVERS if jog['louvers'][n]], ['L3'])
        self.assertFalse(self.config['calibration_verified'])  # input untouched

    def test_session_jogs_records_and_writes_unverified_points(self):
        fake = FakePca()
        backend = PcaServoBackend(jog_config(self.config, 'L3'), enable_hardware=True, scope='live',
                                  pca_factory=lambda: fake)
        session = Session(backend, self.config, 'L3', 'channel', step_us=20)
        self.assertIn('먼저', session.handle('p 0')[0])
        session.handle('1000')
        session.handle('-')
        session.handle('p 0')
        session.handle('9999')  # clamped to max_pulse_us
        self.assertEqual(session.pulse, 2500)
        session.handle('1900')
        session.handle('+')
        session.handle('p 75')
        self.assertEqual(session.points, [dict(louver_deg=0., pulse_us=980), dict(louver_deg=75., pulse_us=1920)])
        self.assertEqual(fake.channels[2].duty_cycle, round(1920/20000*0xFFFF))
        result = apply_points(self.config, 'L3', session.points, validate_pca_servo)
        self.assertEqual(result['louvers']['L3']['points'][1]['pulse_us'], 1920)
        self.assertFalse(result['calibration_verified'])
        self.assertTrue(session.handle('q')[1])
        with self.assertRaises(ValueError):
            apply_points(self.config, 'L3', session.points[:1], validate_pca_servo)


if __name__ == '__main__':
    unittest.main()
