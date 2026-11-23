"""Arduino servo bridge: laptop runs vision/scheduler, an Arduino outputs servo PWM.

Replaces the Pi's GPIO pins with an Arduino over USB serial. Importing this module
or running dry-run never opens a serial port. The safety envelope is the same as
the Pi GPIO bench mode (``gpio_adapter``): explicit ``--enable-hardware
--bench-servo-only``, measured calibration, only L1 physically mapped, manual web
source only. Camera-driven actuation stays dry-run.

Line protocol (ASCII, ``\\n``-terminated, 115200 baud) — see
``firmware/aircon_servo_bridge/aircon_servo_bridge.ino``:

    host -> V                  arduino -> OK V AIRCON-SERVO 1 <min_us> <max_us>
    host -> S <pin> <pulse_us> arduino -> OK S <pin> <pulse_us>   | ERR <reason>
    host -> H                  arduino -> OK H                    (heartbeat)
    host -> X                  arduino -> OK X                    (detach all)

The firmware detaches every servo when no valid line arrives for its watchdog
period, so a crashed laptop or pulled cable stops the pulses (``WD`` is printed).
"""
import copy
import threading
import time
from pathlib import Path

from .gpio_adapter import GpioAdapter, validate_servo_map
from .louver import LOUVERS, number

DEFAULT_ARDUINO_CONFIG = Path(__file__).with_name('arduino_config.json')
PROTOCOL = 'AIRCON-SERVO'
PROTOCOL_VERSION = 1
SAFE_PINS = (2, 13)  # Uno/Nano digital pins; 0/1 are the USB serial line


def validate_arduino(config):
    validate_servo_map(config, fields={'serial_port', 'baud', 'watchdog_ms'}, pin_field='pin', pin_range=SAFE_PINS)
    if config['serial_port'] is not None and (not isinstance(config['serial_port'], str) or not config['serial_port']):
        raise ValueError('serial_port must be null or a device path')
    if config['baud'] not in (9600, 57600, 115200):
        raise ValueError('baud must be 9600, 57600 or 115200')
    if type(config['watchdog_ms']) is not int or not 300 <= config['watchdog_ms'] <= 5000:
        raise ValueError('watchdog_ms must be an integer in [300, 5000]')


class ArduinoAdapter(GpioAdapter):
    """Same event validation and authorization gates as the GPIO adapter."""
    pin_field, backend_label = 'pin', 'arduino'

    @staticmethod
    def validate(config):
        validate_arduino(config)


class ArduinoSerialBackend:
    def __init__(self, config, *, enable_hardware=False, port=None, serial_factory=None,
                 boot_wait_s=2., reply_timeout_s=.5):
        validate_arduino(config)
        if enable_hardware is not True or not config['calibration_verified']:
            raise ValueError('Explicit enable and measured Arduino calibration required')
        if config['louvers']['L1'] is None or any(config['louvers'][n] is not None for n in LOUVERS[1:]):
            raise ValueError('Physical Arduino output is restricted to L1')
        self.config = copy.deepcopy(config)
        port = port or config['serial_port']
        if not port:
            raise ValueError('Set serial_port in the Arduino config or pass --serial-port')
        if serial_factory is None:
            try:
                import serial
            except ImportError as exc:
                raise ValueError('Install the serial extra: python -m pip install -e ".[arduino]"') from exc
            serial_factory = lambda: serial.Serial(port, config['baud'], timeout=reply_timeout_s)  # noqa: E731
        self.lock = threading.Lock()
        self.port = serial_factory()
        self.timeout = reply_timeout_s
        self.stop = threading.Event()
        self.error = None
        try:
            time.sleep(boot_wait_s)  # opening the port resets most Arduinos
            if hasattr(self.port, 'reset_input_buffer'):
                self.port.reset_input_buffer()
            reply = self._request('V', 'OK V')
            parts = reply.split()
            if len(parts) != 6 or parts[2] != PROTOCOL or parts[3] != str(PROTOCOL_VERSION):
                raise ValueError(f'Unexpected firmware: {reply}')
            fw_min, fw_max = int(parts[4]), int(parts[5])
            if fw_min > config['min_pulse_us'] or fw_max < config['max_pulse_us']:
                raise ValueError('Firmware pulse limits are narrower than the configured range')
            self.firmware = reply
        except Exception:
            self.port.close()
            raise
        self.heartbeat = threading.Thread(target=self._heartbeat, daemon=True)
        self.heartbeat.start()

    def _request(self, line, expect):
        with self.lock:
            self.port.write((line+'\n').encode('ascii'))
            if hasattr(self.port, 'flush'):
                self.port.flush()
            deadline = time.monotonic()+self.timeout*4
            while time.monotonic() < deadline:
                raw = self.port.readline()
                if not raw:
                    continue
                reply = raw.decode('ascii', 'replace').strip()
                if reply.startswith('ERR'):
                    raise RuntimeError(f'Arduino rejected {line!r}: {reply}')
                if reply.startswith(expect):
                    return reply
                # Ignore boot banners and watchdog notices.
            raise RuntimeError(f'No reply from Arduino to {line!r}')

    def _heartbeat(self):
        period = self.config['watchdog_ms']/3000
        while not self.stop.wait(period):
            try:
                self._request('H', 'OK H')
            except Exception as exc:  # surfaced on the next write
                self.error = exc
                return

    def write(self, pin, pulse_us):
        item = self.config['louvers']['L1']
        if (self.stop.is_set() or pin != item['pin'] or not number(pulse_us)
                or not self.config['min_pulse_us'] <= pulse_us <= self.config['max_pulse_us']):
            raise ValueError('Invalid Arduino pulse output')
        if self.error is not None:
            raise RuntimeError('Arduino heartbeat failed') from self.error
        pulse = round(pulse_us)
        self._request(f'S {pin} {pulse}', f'OK S {pin} {pulse}')

    def close(self):
        if self.stop.is_set():
            return
        self.stop.set()
        try:
            self._request('X', 'OK X')
        finally:
            self.port.close()
