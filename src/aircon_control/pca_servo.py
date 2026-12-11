"""Raspberry Pi + PCA9685 servo board as a direct-pulse backend (recommended on a Pi 4).

The Pi runs camera, vision and scheduler; the PCA9685 generates all six servo pulses in
hardware over I2C, so there is no software-PWM jitter and servo power stays on the
board's V+ terminal instead of the Pi's 5 V pin. Importing this module or running
dry-run never opens the I2C bus.

Same event gates as the GPIO and Arduino backends (``gpio_adapter``): explicit
``--enable-hardware`` plus ``--bench-servo-only`` (L1 only) or ``--live-actuation``
(every mapped, calibrated louver), and ``calibration_verified`` with measured points.
"""
import copy
from pathlib import Path

from .gpio_adapter import GpioAdapter, physical_louvers, validate_servo_map
from .louver import number

DEFAULT_PCA_SERVO_CONFIG = Path(__file__).with_name('pca_servo_config.json')


def validate_pca_servo(config):
    validate_servo_map(config, fields={'i2c_address', 'reference_clock_speed_hz'},
                       pin_field='channel', pin_range=(0, 15))
    if type(config['i2c_address']) is not int or not 0x08 <= config['i2c_address'] <= 0x77:
        raise ValueError('Invalid I2C address')
    if type(config['reference_clock_speed_hz']) is not int or config['reference_clock_speed_hz'] <= 0:
        raise ValueError('Invalid reference clock')
    if not 40 <= 1e6/config['frame_width_us'] <= 60:
        raise ValueError('PCA9685 servo frame must be 40-60 Hz')


class PcaServoAdapter(GpioAdapter):
    """Same validation and authorization gates as the GPIO adapter; pins are PCA channels."""
    pin_field, backend_label = 'channel', 'pca9685'

    @staticmethod
    def validate(config):
        validate_pca_servo(config)


class PcaServoBackend:
    def __init__(self, config, *, enable_hardware=False, scope='bench', pca_factory=None):
        validate_pca_servo(config)
        if enable_hardware is not True or not config['calibration_verified']:
            raise ValueError('Explicit enable and measured PCA9685 calibration required')
        self.louvers = physical_louvers(config, scope)
        self.channels = {config['louvers'][name]['channel'] for name in self.louvers}
        self.config = copy.deepcopy(config)
        if pca_factory is None:
            try:
                import board
                import busio
                from adafruit_pca9685 import PCA9685
            except ImportError as exc:
                raise ValueError('Install the hardware extra: python -m pip install -e ".[hardware]"') from exc
            pca_factory = lambda: PCA9685(busio.I2C(board.SCL, board.SDA), address=config['i2c_address'],  # noqa: E731
                                          reference_clock_speed=config['reference_clock_speed_hz'])
        self.pca = pca_factory()
        try:
            self.pca.frequency = round(1e6/config['frame_width_us'])
            # The prescaler rounds the frequency; convert pulses with the period actually set.
            self.period_us = 1e6/self.pca.frequency
        except Exception:
            self.pca.deinit()
            raise
        self.claimed = set()

    def write(self, channel, pulse_us):
        if (self.pca is None or channel not in self.channels or not number(pulse_us)
                or not self.config['min_pulse_us'] <= pulse_us <= self.config['max_pulse_us']):
            raise ValueError('Invalid PCA9685 pulse output')
        duty = round(pulse_us/self.period_us*0xFFFF)
        if not 1 <= duty <= 0xFFFE:
            raise ValueError('Pulse is not representable on PCA9685')
        self.pca.channels[channel].duty_cycle = duty
        self.claimed.add(channel)

    def close(self):
        if self.pca is None:
            return
        try:
            for channel in self.claimed:
                self.pca.channels[channel].duty_cycle = 0  # stop pulses; the louver does not return by itself
        finally:
            self.pca.deinit()
            self.pca = None
            self.claimed.clear()
