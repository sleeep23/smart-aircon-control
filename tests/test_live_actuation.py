"""Live actuation scope: camera auto mode and manual web driving every calibrated louver."""
import copy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from aircon_control.algorithms import RedCapAlgorithm
from aircon_control.gpio_adapter import DEFAULT_GPIO_CONFIG, GpioAdapter, GpioServoBackend, physical_louvers
from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.live import LiveController
from aircon_control.louver import DEFAULT_CONFIG, LOUVERS, LouverCommandBuilder
from aircon_control.manual import ManualController
from aircon_control.pca_servo import DEFAULT_PCA_SERVO_CONFIG, PcaServoAdapter, PcaServoBackend, validate_pca_servo
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG, LouverScheduler
from aircon_control.sources import Frame

POINTS = [dict(louver_deg=0, pulse_us=1000), dict(louver_deg=75, pulse_us=2000)]


def configs():
    return [json.loads(p.read_text()) for p in (DEFAULT_CONFIG, DEFAULT_SCHEDULER_CONFIG, DEFAULT_PCA_CONFIG)]


def pca_calibrated(louvers=LOUVERS):
    # Synthetic test values only; never installed as default calibration.
    config = json.loads(DEFAULT_PCA_SERVO_CONFIG.read_text())
    for name in LOUVERS:
        if name in louvers:
            config['louvers'][name]['points'] = copy.deepcopy(POINTS)
        else:
            config['louvers'][name] = None
    config['calibration_verified'] = True
    return config


class FakeChannel:
    def __init__(self):
        self.duty_cycle = None


class FakePca:
    def __init__(self):
        self.channels = [FakeChannel() for _ in range(16)]
        self._frequency = None
        self.deinited = False

    @property
    def frequency(self):
        return self._frequency

    @frequency.setter
    def frequency(self, value):
        self._frequency = value

    def deinit(self):
        self.deinited = True


class RecordingBackend:
    def __init__(self):
        self.writes = []
        self.closed = False

    def write(self, pin, pulse_us):
        self.writes.append((pin, pulse_us))

    def close(self):
        self.closed = True


class ScopeTests(unittest.TestCase):
    def test_bench_is_l1_only_and_live_takes_every_mapped_louver(self):
        self.assertEqual(physical_louvers(pca_calibrated(['L1']), 'bench'), ('L1',))
        with self.assertRaises(ValueError):
            physical_louvers(pca_calibrated(), 'bench')
        self.assertEqual(physical_louvers(pca_calibrated(), 'live'), LOUVERS)
        self.assertEqual(physical_louvers(pca_calibrated(['L2', 'L5']), 'live'), ('L2', 'L5'))
        unverified = pca_calibrated()
        unverified['calibration_verified'] = False
        for scope in ('bench', 'live', 'other'):
            with self.assertRaises(ValueError):
                physical_louvers(unverified if scope != 'other' else pca_calibrated(), scope)

    def batch(self, louver_config, source_mode, sector='S1'):
        scheduler = LouverScheduler(json.loads(DEFAULT_SCHEDULER_CONFIG.read_text()), louver_config)
        command = LouverCommandBuilder(louver_config, 'scope-test').build(dict(
            time_s=0, status='tracking', selected_sector=sector, raw_center_px=[1, 1]))
        command['source_mode'] = source_mode
        scheduler.submit(command, 0)
        return next(e for e in scheduler.tick(0) if e['event'] == 'move_batch')

    def test_live_adapter_accepts_camera_events_only_with_live_stamp(self):
        louver = json.loads(DEFAULT_CONFIG.read_text())
        backend = Mock()
        adapter = PcaServoAdapter(louver, pca_calibrated(), backend=backend, scope='live')
        event = self.batch(louver, 'live_camera', 'S1')
        event.update(dry_run=False, actuation_permitted=True)
        with self.assertRaises(ValueError):  # no live scope stamp
            adapter.consume(dict(event), now_s=.1)
        event['actuation_scope'] = 'live'
        record = adapter.consume(event, now_s=.1)
        self.assertEqual(record['writes_performed'], len(event['moves']))
        backend.write.assert_any_call(0, 1000)  # first batch homes L1 (channel 0) to idle 0 deg

    def test_bench_adapter_still_refuses_camera_events(self):
        louver = json.loads(DEFAULT_CONFIG.read_text())
        gpio = json.loads(DEFAULT_GPIO_CONFIG.read_text())
        gpio['louvers']['L1']['points'] = copy.deepcopy(POINTS)
        gpio['calibration_verified'] = True
        backend = Mock()
        adapter = GpioAdapter(louver, gpio, backend=backend)
        event = self.batch(louver, 'live_camera')
        event.update(dry_run=False, actuation_permitted=True, bench_servo_only=True, actuation_scope='bench')
        with self.assertRaises(ValueError):
            adapter.consume(event, now_s=.1)
        backend.write.assert_not_called()


class Pi4GpioTests(unittest.TestCase):
    def test_pi4_bcm2711_chip_is_found(self):
        gpio_config = json.loads(DEFAULT_GPIO_CONFIG.read_text())
        gpio_config['louvers']['L1']['points'] = copy.deepcopy(POINTS)
        gpio_config['calibration_verified'] = True
        lgpio = Mock()
        lgpio.gpiochip_open.side_effect = lambda chip: 100+chip
        lgpio.gpio_get_chip_info.side_effect = lambda handle: [0, 58, f'gpiochip{handle-100}', 'pinctrl-bcm2711']
        with patch.dict('sys.modules', {'lgpio': lgpio}), \
                patch('aircon_control.gpio_adapter.Path.glob', return_value=[Path('/dev/gpiochip0')]):
            backend = GpioServoBackend(gpio_config, enable_hardware=True)
        self.assertEqual(backend.chip, 0)
        backend.close()


class PcaBackendTests(unittest.TestCase):
    def test_default_config_is_valid_and_cannot_drive_hardware(self):
        config = json.loads(DEFAULT_PCA_SERVO_CONFIG.read_text())
        validate_pca_servo(config)
        with self.assertRaises(ValueError):
            PcaServoBackend(config, enable_hardware=True, scope='live', pca_factory=FakePca)

    def test_pulses_become_duty_and_close_stops_claimed_channels(self):
        fake = FakePca()
        backend = PcaServoBackend(pca_calibrated(['L1', 'L4']), enable_hardware=True, scope='live',
                                  pca_factory=lambda: fake)
        self.assertEqual(fake.frequency, 50)
        backend.write(3, 1500)
        self.assertEqual(fake.channels[3].duty_cycle, round(1500/20000*0xFFFF))
        for channel, pulse in [(1, 1500), (3, 2600), (3, float('nan'))]:
            with self.assertRaises(ValueError):
                backend.write(channel, pulse)
        backend.close()
        self.assertEqual(fake.channels[3].duty_cycle, 0)
        self.assertTrue(fake.deinited)
        with self.assertRaises(ValueError):
            backend.write(3, 1500)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fake = RecordingBackend()
        patcher = patch('aircon_control.manual.PcaServoBackend', lambda config, enable_hardware, scope: self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def wait_for(self, predicate, controller, heartbeat=False):
        until = time.monotonic()+5
        while time.monotonic() < until:
            if heartbeat:
                controller.heartbeat()
            if predicate():
                return
            time.sleep(.02)
        self.fail('Timed out waiting for hardware writes')

    def test_flag_combinations_are_rejected(self):
        log = Path(self.temp.name)/'logs'
        with self.assertRaises(ValueError):
            ManualController(*configs(), log, backend='pi-pca9685', pca_servo_config=pca_calibrated(),
                             enable_hardware=True, bench_servo_only=True, live_actuation=True)
        with self.assertRaises(ValueError):  # legacy planner cannot drive hardware
            ManualController(*configs(), log, backend='pca9685', enable_hardware=True, live_actuation=True)
        with self.assertRaises(ValueError):  # bench needs L1-only map
            ManualController(*configs(), log, backend='pi-pca9685', pca_servo_config=pca_calibrated(),
                             enable_hardware=True, bench_servo_only=True)
        with self.assertRaises(ValueError):  # camera + hardware needs live scope
            LiveController(*configs(), log, backend='pi-pca9685', pca_servo_config=pca_calibrated(['L1']),
                           enable_hardware=True, bench_servo_only=True,
                           source_factory=lambda: iter(()), algorithm=RedCapAlgorithm())

    def test_manual_live_scope_drives_any_calibrated_louver(self):
        controller = ManualController(*configs(), Path(self.temp.name)/'logs', backend='pi-pca9685',
                                      pca_servo_config=pca_calibrated(), enable_hardware=True, live_actuation=True)
        try:
            controller.start()
            controller.set_target('L4', 30)
            self.wait_for(lambda: (3, 1400) in self.fake.writes, controller, heartbeat=True)
            state = controller.state()
        finally:
            controller.close()
        self.assertTrue(self.fake.closed)
        self.assertEqual(state['actuation_scope'], 'live')
        self.assertEqual(state['louver_outputs']['L4']['output_mode'], 'hardware')
        self.assertEqual(state['louver_outputs']['L4']['pca_channel'], 3)

    def test_camera_auto_mode_moves_the_selected_louver(self):
        class MarkerSource:
            def __iter__(self):
                for i in range(200):
                    image = np.zeros((240, 320, 3), dtype=np.uint8)
                    cv2.circle(image, (240, 120), 9, (0, 0, 255), -1)
                    yield Frame(i, i*.05, image)

            def close(self):
                pass

        controller = LiveController(*configs(), Path(self.temp.name)/'logs', backend='pi-pca9685',
                                    pca_servo_config=pca_calibrated(), enable_hardware=True, live_actuation=True,
                                    source_factory=MarkerSource, algorithm=RedCapAlgorithm())
        try:
            controller.set_mode('auto')
            controller.start()
            self.wait_for(lambda: any(pulse > 1000 for _, pulse in self.fake.writes), controller)
            state = controller.state()
        finally:
            controller.close()
        target = state['requested_command']['target_louver']
        self.assertIsNotNone(target)
        channel = LOUVERS.index(target)
        self.assertIn((channel, 1800), self.fake.writes)  # open_deg 60 -> 1800 us
        self.assertTrue(state['hardware_enabled'])
        last = state['recent_transmissions'][0]
        self.assertFalse(last['dry_run'])
        self.assertTrue(self.fake.closed)


if __name__ == '__main__':
    unittest.main()
