import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from aircon_control.arduino_bridge import (DEFAULT_ARDUINO_CONFIG, ArduinoAdapter, ArduinoSerialBackend,
                                           validate_arduino)
from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.louver import DEFAULT_CONFIG
from aircon_control.manual import ManualController
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG


class FakeArduino:
    """Python mirror of firmware/aircon_servo_bridge.ino's line protocol."""

    def __init__(self, min_us=1000, max_us=2000, protocol='AIRCON-SERVO 1'):
        self.min_us, self.max_us, self.protocol = min_us, max_us, protocol
        self.replies = [b'BOOT AIRCON-SERVO\n']
        self.received, self.pulses = [], {}
        self.closed = False
        self.lock = threading.Lock()

    def write(self, data):
        with self.lock:
            line = data.decode().strip()
            self.received.append(line)
            parts = line.split()
            if line == 'V':
                reply = f'OK V {self.protocol} {self.min_us} {self.max_us}'
            elif line in ('H', 'X'):
                reply = f'OK {line}'
                if line == 'X':
                    self.pulses.clear()
            elif parts[0] == 'S' and len(parts) == 3:
                pin, pulse = int(parts[1]), int(parts[2])
                if not 2 <= pin <= 13:
                    reply = 'ERR pin'
                elif not self.min_us <= pulse <= self.max_us:
                    reply = 'ERR range'
                else:
                    self.pulses[pin] = pulse
                    reply = f'OK S {pin} {pulse}'
            else:
                reply = 'ERR command'
            self.replies.append((reply+'\n').encode())

    def readline(self):
        with self.lock:
            return self.replies.pop(0) if self.replies else b''

    def reset_input_buffer(self):
        with self.lock:
            self.replies.clear()

    def close(self):
        self.closed = True


def calibrated(**overrides):
    config = json.loads(DEFAULT_ARDUINO_CONFIG.read_text())
    config['louvers']['L1']['points'] = [dict(louver_deg=0, pulse_us=1100), dict(louver_deg=75, pulse_us=1850)]
    config['calibration_verified'] = True
    config['serial_port'] = '/dev/fake'
    config.update(overrides)
    return config


def backend(fake, config=None, scope='bench'):
    return ArduinoSerialBackend(config or calibrated(), enable_hardware=True, serial_factory=lambda: fake,
                                boot_wait_s=0, reply_timeout_s=.05, scope=scope)


class ConfigTests(unittest.TestCase):
    def test_default_config_is_valid_and_dry_run_only(self):
        config = json.loads(DEFAULT_ARDUINO_CONFIG.read_text())
        validate_arduino(config)
        with self.assertRaises(ValueError):
            ArduinoSerialBackend(config, enable_hardware=True, serial_factory=FakeArduino)

    def test_rejects_serial_pins_bad_baud_and_watchdog(self):
        for change in (lambda c: c['louvers']['L1'].update(pin=1), lambda c: c.update(baud=1234),
                       lambda c: c.update(watchdog_ms=50), lambda c: c['louvers'].update(L2=dict(pin=9, points=None))):
            config = json.loads(DEFAULT_ARDUINO_CONFIG.read_text())
            change(config)
            with self.assertRaises(ValueError):
                validate_arduino(config)

    def test_hardware_requires_explicit_enable_and_l1_only(self):
        with self.assertRaises(ValueError):
            ArduinoSerialBackend(calibrated(), enable_hardware=False, serial_factory=FakeArduino)
        config = calibrated()
        config['louvers']['L2'] = dict(pin=10, points=copy.deepcopy(config['louvers']['L1']['points']))
        with self.assertRaises(ValueError):
            ArduinoSerialBackend(config, enable_hardware=True, serial_factory=FakeArduino)


class BackendTests(unittest.TestCase):
    def test_handshake_write_and_detach_on_close(self):
        fake = FakeArduino()
        bridge = backend(fake)
        bridge.write(9, 1475.4)
        self.assertEqual(fake.pulses, {9: 1475})
        bridge.close()
        self.assertEqual(fake.pulses, {})
        self.assertTrue(fake.closed)
        self.assertEqual(fake.received[0], 'V')
        self.assertEqual(fake.received[-1], 'X')

    def test_host_side_limits_and_firmware_errors(self):
        bridge = backend(FakeArduino())
        for pin, pulse in [(10, 1500), (9, 999), (9, float('nan'))]:
            with self.assertRaises(ValueError):
                bridge.write(pin, pulse)
        bridge.close()
        narrow = FakeArduino(min_us=1200)
        with self.assertRaises(ValueError):
            backend(narrow)
        self.assertTrue(narrow.closed)
        with self.assertRaises(ValueError):
            backend(FakeArduino(protocol='OTHER 1'))

    def test_heartbeat_keeps_firmware_watchdog_fed(self):
        fake = FakeArduino()
        bridge = backend(fake, calibrated(watchdog_ms=300))
        time.sleep(.35)
        bridge.close()
        self.assertGreaterEqual(fake.received.count('H'), 2)


class ManualArduinoTests(unittest.TestCase):
    def test_manual_bench_mode_drives_l1_through_arduino(self):
        fake = FakeArduino()
        with tempfile.TemporaryDirectory() as tmp:
            with patch('aircon_control.manual.ArduinoSerialBackend',
                       lambda config, enable_hardware, port, scope: backend(fake, config, scope)):
                controller = ManualController(
                    json.loads(DEFAULT_CONFIG.read_text()), json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()),
                    json.loads(DEFAULT_PCA_CONFIG.read_text()), Path(tmp)/'logs', backend='arduino',
                    arduino_config=calibrated(), enable_hardware=True, bench_servo_only=True)
                try:
                    controller.start()
                    controller.set_target('L1', 60)
                    deadline = time.monotonic()+5
                    while time.monotonic() < deadline and fake.pulses.get(9) != 1700:
                        controller.heartbeat()
                        time.sleep(.05)
                    state = controller.state()
                finally:
                    controller.close()
        self.assertEqual(fake.pulses, {})  # detached on close
        self.assertIn('S 9 1700', fake.received)  # 60 deg -> 1100 + 60/75*750
        self.assertTrue(state['hardware_enabled'])
        self.assertEqual(state['louver_outputs']['L1']['arduino_pin'], 9)

    def test_camera_mode_stays_dry_run_and_adapter_records_backend(self):
        adapter = ArduinoAdapter(json.loads(DEFAULT_CONFIG.read_text()), json.loads(DEFAULT_ARDUINO_CONFIG.read_text()))
        self.assertEqual(adapter.backend_label, 'arduino')
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            ManualController(json.loads(DEFAULT_CONFIG.read_text()), json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()),
                             json.loads(DEFAULT_PCA_CONFIG.read_text()), Path(tmp)/'logs', backend='arduino',
                             enable_hardware=True, bench_servo_only=False)


if __name__ == '__main__':
    unittest.main()
