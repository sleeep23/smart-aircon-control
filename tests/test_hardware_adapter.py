import copy
import json
import unittest
from unittest.mock import Mock, patch

from aircon_control.hardware_adapter import HardwareAdapter, Pca9685Backend, DEFAULT_PCA_CONFIG
from aircon_control.louver import DEFAULT_CONFIG, LouverCommandBuilder
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG, LouverScheduler


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.louver = json.loads(DEFAULT_CONFIG.read_text())
        self.pca = json.loads(DEFAULT_PCA_CONFIG.read_text())

    def calibrated(self):
        for i in range(6):
            self.louver['servo_calibration'][f'L{i+1}'] = dict(pca_channel=i, points=[
                dict(louver_deg=0, pulse_us=1000), dict(louver_deg=75, pulse_us=2000)])

    def batch(self):
        builder = LouverCommandBuilder(self.louver, 'test')
        scheduler = LouverScheduler(json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()), self.louver)
        scheduler.submit(builder.build(dict(time_s=0, status='tracking', selected_sector='S1',
                                             raw_center_px=[1, 1]), 'live_camera'), 0)
        return next(e for e in scheduler.tick(0) if e['event']=='move_batch')

    def test_missing_calibration_produces_null_operations_without_importing_hardware(self):
        with patch.dict('sys.modules', {'adafruit_pca9685': None, 'board': None, 'busio': None}):
            result = HardwareAdapter(self.louver, self.pca).consume(self.batch())
        self.assertEqual(result['status'], 'blocked_missing_calibration')
        self.assertEqual(result['missing_calibration'], ['L1', 'L2'])
        self.assertEqual(result['writes_performed'], 0)
        self.assertIsNone(result['operations'][0]['pulse_us'])

    def test_interpolation_quantization_and_only_batch_channels(self):
        self.calibrated()
        event = self.batch()
        event['moves'][0]['opening_deg'] = event['target_louver_deg'][0] = 37.5
        result = HardwareAdapter(self.louver, self.pca).consume(event)
        self.assertEqual(result['status'], 'would_write')
        self.assertEqual(len(result['operations']), 2)
        op = result['operations'][0]
        self.assertEqual(op['pulse_us'], 1500)
        self.assertEqual(op['duty_cycle_u16'], op['pca_counts_12bit'] << 4)
        self.assertLess(abs(op['quantized_pulse_us']-1500), 5)

    def test_reverse_direction_calibration(self):
        self.calibrated()
        self.louver['servo_calibration']['L1']['points'] = [
            dict(louver_deg=0, pulse_us=2000), dict(louver_deg=75, pulse_us=1000)]
        result = HardwareAdapter(self.louver, self.pca).consume(self.batch())
        self.assertEqual(result['operations'][0]['pulse_us'], 2000)

    def test_partial_calibration_blocks_whole_batch(self):
        self.calibrated()
        self.louver['servo_calibration']['L2'] = None
        result = HardwareAdapter(self.louver, self.pca).consume(self.batch())
        self.assertEqual(result['status'], 'blocked_missing_calibration')
        self.assertEqual(result['writes_performed'], 0)

    def test_invalid_event_batch_and_angles(self):
        self.calibrated()
        event = self.batch()
        bad = copy.deepcopy(event)
        bad['moves'][0]['opening_deg'] = 76
        with self.assertRaises(ValueError):
            HardwareAdapter(self.louver, self.pca).consume(bad)
        bad = copy.deepcopy(event)
        bad['moves'].append(dict(louver='L3', opening_deg=0))
        with self.assertRaises(ValueError):
            HardwareAdapter(self.louver, self.pca).consume(bad)
        bad = copy.deepcopy(event)
        bad['moves'][1]['louver'] = 'L1'
        with self.assertRaises(ValueError):
            HardwareAdapter(self.louver, self.pca).consume(bad)

    def test_sequence_hash_and_batch_overlap_rejected(self):
        self.calibrated()
        event = self.batch()
        adapter = HardwareAdapter(self.louver, self.pca)
        adapter.consume(event)
        with self.assertRaises(ValueError):
            adapter.consume(event)
        later = copy.deepcopy(event)
        later['event_sequence'] += 1
        later['scheduler_time_s'] = .5
        with self.assertRaises(ValueError):
            adapter.consume(later)
        event['louver_config_sha256'] = 'wrong'
        with self.assertRaises(ValueError):
            HardwareAdapter(self.louver, self.pca).consume(event)

    def test_pulse_limit_rejects_before_any_write(self):
        self.calibrated()
        self.pca['max_pulse_us'] = 900
        with self.assertRaises(ValueError):
            HardwareAdapter(self.louver, self.pca).consume(self.batch())

    def test_hardware_guards_and_fake_backend_dispatch(self):
        self.calibrated()
        self.louver.update(direction_mapping_calibrated=True, servo_calibration_verified=True)
        backend = Mock(frequency_hz=50.)
        event = self.batch()
        adapter = HardwareAdapter(self.louver, self.pca, backend=backend,
                                  fan_stop_confirmed=lambda: True)
        with self.assertRaises(ValueError):
            adapter.consume(event, now_s=0.)  # Current scheduler is dry-run.
        backend.write.assert_not_called()
        event.update(dry_run=False, actuation_permitted=True)
        result = adapter.consume(event, now_s=.1)
        self.assertEqual(result['writes_performed'], 2)
        self.assertEqual(backend.write.call_count, 2)

    def test_fan_interlock_and_expired_hardware_event(self):
        self.calibrated()
        self.louver.update(direction_mapping_calibrated=True, servo_calibration_verified=True)
        backend = Mock(frequency_hz=50.)
        event = self.batch()
        event.update(dry_run=False, actuation_permitted=True)
        adapter = HardwareAdapter(self.louver, self.pca, backend=backend,
                                  fan_stop_confirmed=lambda: False)
        with self.assertRaises(ValueError):
            adapter.consume(event, now_s=.1)
        with self.assertRaises(ValueError):
            adapter.consume(event, now_s=2.)
        backend.write.assert_not_called()

    def test_low_level_writer_requires_enable_and_uses_library_channel(self):
        with self.assertRaises(ValueError):
            Pca9685Backend(None, self.pca)
        driver = Mock()
        driver.channels = [Mock() for _ in range(16)]
        module = Mock()
        module.PCA9685.return_value = driver
        with patch.dict('sys.modules', {'adafruit_pca9685': module}):
            backend = Pca9685Backend('fake-i2c', self.pca, enable_hardware=True)
            backend.write(3, 4912)
        self.assertEqual(driver.channels[3].duty_cycle, 4912)
        self.assertEqual(driver.frequency, 50)


if __name__ == '__main__':
    unittest.main()
