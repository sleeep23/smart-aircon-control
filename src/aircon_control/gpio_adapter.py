"""Direct GPIO servo adapter. Importing/dry-run never opens GPIO devices."""
import argparse
import copy
import hashlib
import json
from pathlib import Path

from .hardware_adapter import interpolate_pulse
from .louver import DEFAULT_CONFIG, LOUVERS, number, validate_config


DEFAULT_GPIO_CONFIG = Path(__file__).with_name('gpio_config.json')


def validate_gpio(config):
    if set(config) != {'frame_width_us', 'min_pulse_us', 'max_pulse_us',
                       'max_simultaneous_moves', 'gpiochip', 'calibration_verified', 'louvers'}:
        raise ValueError('Unexpected GPIO config fields')
    for key in ('frame_width_us', 'min_pulse_us', 'max_pulse_us'):
        if not number(config[key]):
            raise ValueError('Pulse settings must be finite numbers')
    if not 0 < config['min_pulse_us'] < config['max_pulse_us'] < config['frame_width_us']:
        raise ValueError('Invalid GPIO pulse bounds')
    if not 16000 <= config['frame_width_us'] <= 25000:
        raise ValueError('Servo frame period must be 16-25 ms')
    if type(config['calibration_verified']) is not bool:
        raise ValueError('calibration_verified must be boolean')
    if config['gpiochip'] is not None and (type(config['gpiochip']) is not int or config['gpiochip'] < 0):
        raise ValueError('Invalid gpiochip')
    if type(config['max_simultaneous_moves']) is not int or not 1 <= config['max_simultaneous_moves'] <= 6:
        raise ValueError('Invalid simultaneous move limit')
    if not isinstance(config['louvers'], dict) or set(config['louvers']) != set(LOUVERS):
        raise ValueError('Expected L1..L6 GPIO mappings')
    pins = set()
    for item in config['louvers'].values():
        if item is None:
            continue
        if not isinstance(item, dict) or set(item) != {'bcm_pin', 'points'}:
            raise ValueError('Expected bcm_pin and points')
        pin = item['bcm_pin']
        if type(pin) is not int or not 0 <= pin <= 27 or pin in pins:
            raise ValueError('Invalid or duplicate BCM GPIO pin')
        pins.add(pin)
        points = item['points']
        if points is None:
            if config['calibration_verified']:
                raise ValueError('Verified GPIO mappings need measured calibration points')
            continue
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError('At least two measured points required')
        for point in points:
            if (not isinstance(point, dict) or set(point) != {'louver_deg', 'pulse_us'}
                or not number(point['louver_deg']) or not 0 <= point['louver_deg'] <= 180
                or not number(point['pulse_us'])
                or not config['min_pulse_us'] <= point['pulse_us'] <= config['max_pulse_us']):
                raise ValueError('Invalid GPIO calibration point')
        angles = [p['louver_deg'] for p in points]
        pulses = [p['pulse_us'] for p in points]
        if any(b <= a for a, b in zip(angles, angles[1:])):
            raise ValueError('Calibration angles must strictly increase')
        if not (all(b > a for a, b in zip(pulses, pulses[1:])) or
                all(b < a for a, b in zip(pulses, pulses[1:]))):
            raise ValueError('Pulse calibration must be monotonic')
    if not pins:
        raise ValueError('At least one GPIO mapping required')


class GpioServoBackend:
    def __init__(self, config, *, enable_hardware=False):
        validate_gpio(config)
        if enable_hardware is not True or not config['calibration_verified']:
            raise ValueError('Explicit enable and measured GPIO calibration required')
        from gpiozero import Servo
        from gpiozero.pins.lgpio import LGPIOFactory
        self.config = copy.deepcopy(config)
        self.factory = LGPIOFactory() if config['gpiochip'] is None else LGPIOFactory(chip=config['gpiochip'])
        self.servos = {}
        try:
            for item in config['louvers'].values():
                if item is not None:
                    pin = item['bcm_pin']
                    self.servos[pin] = Servo(pin, initial_value=None,
                        min_pulse_width=config['min_pulse_us']/1e6,
                        max_pulse_width=config['max_pulse_us']/1e6,
                        frame_width=config['frame_width_us']/1e6, pin_factory=self.factory)
        except Exception:
            self.close()
            raise

    def write(self, pin, pulse_us):
        if pin not in self.servos or not number(pulse_us) or not self.config['min_pulse_us'] <= pulse_us <= self.config['max_pulse_us']:
            raise ValueError('Invalid GPIO pulse output')
        low, high = self.config['min_pulse_us'], self.config['max_pulse_us']
        self.servos[pin].value = 2*(pulse_us-low)/(high-low)-1

    def close(self):
        for servo in self.servos.values():
            servo.close()  # Signal stops; this is not a measured mechanical return.
        self.servos.clear()
        self.factory.close()


class GpioAdapter:
    def __init__(self, louver_config, gpio_config, *, backend=None):
        validate_config(louver_config)
        validate_gpio(gpio_config)
        self.louver, self.config = copy.deepcopy(louver_config), copy.deepcopy(gpio_config)
        self.backend = backend
        if backend is not None and not gpio_config['calibration_verified']:
            raise ValueError('Hardware requires verified measured calibration')
        for i, name in enumerate(LOUVERS):
            item = gpio_config['louvers'][name]
            if item and item['points']:
                if item['points'][0]['louver_deg'] > louver_config['min_deg'][i] or item['points'][-1]['louver_deg'] < louver_config['max_deg'][i]:
                    raise ValueError('GPIO calibration must cover configured louver limits')
        self.last_sequence, self.last_time, self.busy_until = 0, -1., -1.
        self.session = None
        self.config_hash = hashlib.sha256(json.dumps(louver_config, sort_keys=True, allow_nan=False).encode()).hexdigest()

    def consume(self, event, *, now_s=None):
        seq, now, session = event.get('event_sequence'), event.get('scheduler_time_s'), event.get('session_id')
        if type(seq) is not int or seq <= self.last_sequence or not number(now) or now < self.last_time:
            raise ValueError('Invalid or out-of-order GPIO event')
        if not isinstance(session, str) or not session or (self.session is not None and session != self.session):
            raise ValueError('Invalid event session')
        if event.get('schema_version') != 1 or event.get('louver_config_sha256') != self.config_hash:
            raise ValueError('Unknown schema or missing/mismatched louver configuration hash')
        kind = event.get('event')
        if kind not in ('move_batch', 'estimated_batch_complete', 'fan_stop_requested', 'fan_resume_candidate'):
            raise ValueError('Unknown scheduler event')
        record = dict(event_sequence=seq, source_event=kind, adapter_backend='gpio',
            dry_run=self.backend is None, writes_performed=0, operations=[],
            missing_calibration=[], skipped_unmapped=[], status='not_a_servo_write')
        if kind == 'move_batch':
            moves, goal = event.get('moves'), event.get('target_louver_deg')
            ready = event.get('next_batch_not_before_s')
            if (not isinstance(moves, list) or not 1 <= len(moves) <= self.config['max_simultaneous_moves']
                or event.get('louver_order') != list(LOUVERS) or not isinstance(goal, list) or len(goal) != 6
                or not number(ready) or ready <= now or now < self.busy_until-1e-7):
                raise ValueError('Invalid GPIO batch or overlapping motion')
            for i, angle in enumerate(goal):
                if not number(angle) or not self.louver['min_deg'][i] <= angle <= self.louver['max_deg'][i]:
                    raise ValueError('Goal angle out of range')
            seen = set()
            for move in moves:
                name, angle = move.get('louver'), move.get('opening_deg')
                if name not in LOUVERS or name in seen or not number(angle) or angle != goal[LOUVERS.index(name)]:
                    raise ValueError('Invalid GPIO move')
                seen.add(name)
                item = self.config['louvers'][name]
                if item is None:
                    record['skipped_unmapped'].append(name)
                    continue
                pulse = interpolate_pulse(item['points'], angle) if item['points'] else None
                if pulse is None:
                    record['missing_calibration'].append(name)
                record['operations'].append(dict(louver=name, opening_deg=angle,
                    bcm_pin=item['bcm_pin'], pulse_us=pulse,
                    duty_fraction=pulse/self.config['frame_width_us'] if pulse is not None else None))
            record['status'] = ('blocked_missing_calibration' if record['missing_calibration'] else
                                'would_write' if record['operations'] else 'skipped_unmapped')
            if self.backend is not None and record['operations']:
                if (event.get('dry_run') is not False or event.get('actuation_permitted') is not True
                    or event.get('source_mode') != 'manual_web' or event.get('bench_servo_only') is not True
                    or event.get('fan_stop_required') is not True or not number(now_s) or not now <= now_s < ready
                    or record['missing_calibration']):
                    raise ValueError('GPIO hardware event not authorized, fresh, or calibrated')
                try:
                    for op in record['operations']:
                        self.backend.write(op['bcm_pin'], op['pulse_us'])
                        record['writes_performed'] += 1
                    record['status'] = 'written_no_position_feedback'
                except Exception as exc:
                    raise RuntimeError(f'GPIO write failed after {record["writes_performed"]} writes; physical state unknown') from exc
            self.busy_until = ready
        self.session, self.last_sequence, self.last_time = session, seq, now
        return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--gpio-config', type=Path, default=DEFAULT_GPIO_CONFIG)
    args = parser.parse_args()
    adapter = GpioAdapter(json.loads(args.louver_config.read_text()), json.loads(args.gpio_config.read_text()))
    records = [adapter.consume(json.loads(s)) for s in args.events.read_text().splitlines() if s.strip()]
    with args.output.open('x') as output:
        for record in records:
            output.write(json.dumps(record, allow_nan=False)+'\n')
    print(f'GPIO dry-run: {len(records)} events, 0 hardware writes')


if __name__ == '__main__':
    main()
