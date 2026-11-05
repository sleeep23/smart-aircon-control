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

    def test_backend_no_startup_pulse_and_normalized_value_conversion(self):
        self.measured_fixture()
        self.gpio['calibration_verified'] = True
        with self.assertRaises(ValueError):
            GpioServoBackend(self.gpio)
        servo, factory = Mock(), Mock()
        module, pins_module = Mock(), Mock()
        module.Servo.return_value = servo
        pins_module.LGPIOFactory.return_value = factory
        with patch.dict('sys.modules', {'gpiozero': module, 'gpiozero.pins.lgpio': pins_module}):
            backend = GpioServoBackend(self.gpio, enable_hardware=True)
            self.assertIsNone(module.Servo.call_args.kwargs['initial_value'])
            self.assertEqual(module.Servo.call_args.args[0], 18)
            backend.write(18, 1500)
            self.assertEqual(servo.value, 0)
            backend.close()
        servo.close.assert_called_once()
        factory.close.assert_called_once()

    def test_web_gpio_mode_only_exposes_configured_pin_and_stays_dry(self):
        with tempfile.TemporaryDirectory() as folder:
            controller = ManualController(self.louver, json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()),
                json.loads(DEFAULT_PCA_CONFIG.read_text()), Path(folder)/'logs',
                backend='gpio', gpio_config=self.gpio)
            try:
                self.assertEqual(controller.state()['available_louvers'], ['L1'])
                self.assertTrue(controller.state()['dry_run'])
                with self.assertRaises(ValueError):
                    controller.set_target('L2', 30)
                controller.set_target('L1', 30)
            finally:
                controller.close()

    def test_web_rejects_unverified_physical_enable(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                ManualController(self.louver, json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()),
                    json.loads(DEFAULT_PCA_CONFIG.read_text()), Path(folder)/'logs',
                    backend='gpio', gpio_config=self.gpio, enable_hardware=True, bench_servo_only=True)
