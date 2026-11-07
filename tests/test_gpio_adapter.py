import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from aircon_control.gpio_adapter import DEFAULT_GPIO_CONFIG, GpioAdapter, GpioServoBackend, validate_gpio
from aircon_control.louver import DEFAULT_CONFIG, LouverCommandBuilder
from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG, LouverScheduler
from aircon_control.manual import ManualController


class GpioTests(unittest.TestCase):
    def setUp(self):
        self.gpio = json.loads(DEFAULT_GPIO_CONFIG.read_text())
        self.louver = json.loads(DEFAULT_CONFIG.read_text())

    def batch(self):
        scheduler = LouverScheduler(json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()), self.louver)
        command = LouverCommandBuilder(self.louver, 'gpio-test').build(dict(
            time_s=0, status='tracking', selected_sector='S1', raw_center_px=[1, 1]))
        command['source_mode'] = 'manual_web'
        scheduler.submit(command, 0)
        return next(e for e in scheduler.tick(0) if e['event']=='move_batch')

    def measured_fixture(self):
        # Synthetic test values only; never installed as default calibration.
        self.gpio['louvers']['L1']['points'] = [dict(louver_deg=0, pulse_us=1000),
                                              dict(louver_deg=75, pulse_us=2000)]

    def test_dry_run_imports_no_gpio_and_preserves_missing_calibration(self):
        with patch.dict('sys.modules', {'gpiozero': None, 'lgpio': None}):
            result = GpioAdapter(self.louver, self.gpio).consume(self.batch())
        self.assertEqual(result['operations'][0]['bcm_pin'], 18)
        self.assertIsNone(result['operations'][0]['pulse_us'])
        self.assertEqual(result['skipped_unmapped'], ['L2'])
        self.assertEqual(result['writes_performed'], 0)

    def test_interpolation_and_duplicate_rejection(self):
        self.measured_fixture()
        event = self.batch()
        event['moves'][0]['opening_deg'] = event['target_louver_deg'][0] = 37.5
        adapter = GpioAdapter(self.louver, self.gpio)
        record = adapter.consume(event)
        self.assertEqual(record['operations'][0]['pulse_us'], 1500)
        self.assertEqual(record['operations'][0]['duty_fraction'], .075)
        with self.assertRaises(ValueError):
            adapter.consume(event)

    def test_gpio_config_rejects_duplicate_pins_and_unverified_points(self):
        self.gpio['louvers']['L2'] = copy.deepcopy(self.gpio['louvers']['L1'])
        with self.assertRaises(ValueError):
            validate_gpio(self.gpio)
        self.gpio['louvers']['L2'] = None
        self.gpio['calibration_verified'] = True
        with self.assertRaises(ValueError):
            validate_gpio(self.gpio)

    def test_gpio_write_requires_fresh_explicit_bench_event(self):
        self.measured_fixture()
        self.gpio['calibration_verified'] = True
        backend = Mock()
        adapter = GpioAdapter(self.louver, self.gpio, backend=backend)
        event = self.batch()
        with self.assertRaises(ValueError):
            adapter.consume(event, now_s=.1)
        backend.write.assert_not_called()
        event.update(dry_run=False, actuation_permitted=True, bench_servo_only=True)
        with self.assertRaises(ValueError):
            adapter.consume(event, now_s=2.)
        record = adapter.consume(event, now_s=.1)
        self.assertEqual(record['writes_performed'], 1)
        backend.write.assert_called_once_with(18, 1000)

    def test_backend_uses_explicit_chip_and_zero_duty_stop(self):
        self.measured_fixture()
        self.gpio.update(calibration_verified=True, gpiochip=15)
        gpio = Mock()
        gpio.gpiochip_open.return_value = 7
        gpio.gpio_get_chip_info.return_value = [0, 54, 'gpiochip15', 'pinctrl-rp1']
        with patch.dict('sys.modules', {'lgpio': gpio, 'gpiozero': None}):
            backend = GpioServoBackend(self.gpio, enable_hardware=True)
            gpio.gpiochip_open.assert_called_once_with(15)
            gpio.gpio_claim_output.assert_not_called()
            gpio.tx_pwm.assert_not_called()
            backend.write(18, 1500)
            gpio.tx_pwm.assert_called_once_with(7, 18, 50., 7.5)
            with self.assertRaises(ValueError):
                backend.write(19, 1500)
            backend.close()
            self.assertEqual(gpio.tx_pwm.call_args.args, (7, 18, 50., 0))
            backend.close()
        gpio.gpiochip_close.assert_called_once_with(7)

    def test_backend_discovers_rp1_without_assuming_chip_number(self):
        self.measured_fixture()
        self.gpio['calibration_verified'] = True
        gpio = Mock()
        gpio.gpiochip_open.side_effect = [1, 2]
        gpio.gpio_get_chip_info.side_effect = [
            [0, 32, 'gpiochip11', 'other'], [0, 54, 'gpiochip15', 'pinctrl-rp1']]
        with patch.dict('sys.modules', {'lgpio': gpio}), patch.object(Path, 'glob', return_value=[
                Path('/dev/gpiochip11'), Path('/dev/gpiochip15')]):
            backend = GpioServoBackend(self.gpio, enable_hardware=True)
            self.assertEqual(backend.chip, 15)
            self.assertEqual(backend.handle, 2)
            backend.close()
        self.assertEqual(gpio.gpiochip_close.call_count, 2)

    def test_backend_rejects_wrong_or_ambiguous_chip_and_releases_handles(self):
        self.measured_fixture()
        self.gpio.update(calibration_verified=True, gpiochip=15)
        gpio = Mock()
        gpio.gpio_get_chip_info.return_value = [0, 16, 'gpiochip15', 'touchscreen']
        with patch.dict('sys.modules', {'lgpio': gpio}):
            with self.assertRaises(ValueError):
                GpioServoBackend(self.gpio, enable_hardware=True)
        gpio.gpiochip_close.assert_called_once()
        self.gpio['gpiochip'] = None
        gpio.reset_mock()
        gpio.gpio_get_chip_info.return_value = [0, 54, 'chip', 'pinctrl-rp1']
        with patch.dict('sys.modules', {'lgpio': gpio}), patch.object(Path, 'glob', return_value=[
                Path('/dev/gpiochip11'), Path('/dev/gpiochip15')]):
            with self.assertRaises(ValueError):
                GpioServoBackend(self.gpio, enable_hardware=True)
        self.assertEqual(gpio.gpiochip_close.call_count, 2)

    def test_physical_backend_cannot_enable_l2_instead_of_l1(self):
        self.measured_fixture()
        self.gpio['calibration_verified'] = True
        self.gpio['louvers']['L2'] = self.gpio['louvers']['L1']
        self.gpio['louvers']['L1'] = None
        with self.assertRaises(ValueError):
            GpioServoBackend(self.gpio, enable_hardware=True)
        with self.assertRaises(ValueError):
            GpioAdapter(self.louver, self.gpio, backend=Mock())

    def test_mixed_batch_only_writes_l1_and_records_virtual_l2(self):
        self.measured_fixture()
        self.gpio['calibration_verified'] = True
        backend = Mock()
        event = self.batch()
        event.update(dry_run=False, actuation_permitted=True, bench_servo_only=True)
        record = GpioAdapter(self.louver, self.gpio, backend=backend).consume(event, now_s=.1)
        backend.write.assert_called_once_with(18, 1000)
        self.assertEqual(record['channel_results'][0]['status'], 'written_no_position_feedback')
        self.assertFalse(record['channel_results'][0]['dry_run'])
        self.assertEqual(record['channel_results'][1], dict(louver='L2', opening_deg=0,
            dry_run=True, status='simulated_unmapped', writes_performed=0))

    def test_web_gpio_mode_exposes_six_inputs_and_stays_dry(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = ManualController(self.louver, json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()),
                json.loads(DEFAULT_PCA_CONFIG.read_text()), Path(folder)/'logs',
                backend='gpio', gpio_config=self.gpio)
            try:
                self.assertEqual(controller.state()['available_louvers'], ['L1', 'L2', 'L3', 'L4', 'L5', 'L6'])
                self.assertEqual(controller.state()['louver_outputs']['L1']['status'], 'blocked_missing_calibration')
                self.assertEqual(controller.state()['louver_outputs']['L2']['output_mode'], 'dry_run')
                self.assertTrue(controller.state()['dry_run'])
                for name in ('L2', 'L3', 'L4', 'L5', 'L6'):
                    controller.set_target(name, 30)
                    self.assertEqual(controller._command(0)['louver_deg'][int(name[1])-1], 30)
                controller.set_target('L1', 30)
            finally:
                controller.close()

    def test_web_rejects_unverified_physical_enable(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                ManualController(self.louver, json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()),
                    json.loads(DEFAULT_PCA_CONFIG.read_text()), Path(folder)/'logs',
                    backend='gpio', gpio_config=self.gpio, enable_hardware=True, bench_servo_only=True)

    def test_virtual_only_batch_does_not_write_even_when_l1_hardware_enabled(self):
        self.measured_fixture()
        self.gpio['calibration_verified'] = True
        event = self.batch()
        event['moves'] = [dict(louver='L6', opening_deg=30)]
        event['target_louver_deg'][5] = 30
        backend = Mock()
        record = GpioAdapter(self.louver, self.gpio, backend=backend).consume(event, now_s=.1)
        backend.write.assert_not_called()
        self.assertEqual(record['status'], 'simulated_unmapped')
        self.assertTrue(record['dry_run'])
        self.assertEqual(record['channel_results'][0]['louver'], 'L6')
