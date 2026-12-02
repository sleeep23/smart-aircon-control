"""Direct GPIO servo adapter. Importing/dry-run never opens GPIO devices."""
import argparse
import copy
import hashlib
import json
from pathlib import Path

from .hardware_adapter import interpolate_pulse
from .louver import DEFAULT_CONFIG, LOUVERS, number, validate_config


DEFAULT_GPIO_CONFIG = Path(__file__).with_name('gpio_config.json')
# Raspberry Pi 5 (RP1), Pi 4 (BCM2711), Pi 3/Zero 2 (BCM2835) header GPIO controllers.
GPIO_CHIP_LABELS = ('pinctrl-rp1', 'pinctrl-bcm2711', 'pinctrl-bcm2835')
# bench: one detached servo (L1) from the manual web page only.
# live:  every mapped, calibrated louver, from manual web or the camera pipeline.
ACTUATION_SCOPES = ('bench', 'live')


def physical_louvers(config, scope):
    """Louvers a hardware backend may drive in ``scope``; raises if the map does not fit."""
    if scope not in ACTUATION_SCOPES:
        raise ValueError('Unknown actuation scope')
    if config['calibration_verified'] is not True:
        raise ValueError('Hardware requires verified measured calibration')
    mapped = [name for name in LOUVERS if config['louvers'][name] is not None]
    if scope == 'bench' and mapped != ['L1']:
        raise ValueError('Bench output is restricted to L1 (L2..L6 must be null)')
    if not mapped:
        raise ValueError('Live output needs at least one mapped louver')
    if any(not config['louvers'][name]['points'] for name in mapped):
        raise ValueError('Every mapped louver needs measured calibration points')
    return tuple(mapped)


def validate_gpio(config):
    validate_servo_map(config, fields={'gpiochip'}, pin_field='bcm_pin', pin_range=(0, 27))
    if config['gpiochip'] is not None and (type(config['gpiochip']) is not int or config['gpiochip'] < 0):
        raise ValueError('Invalid gpiochip')


def validate_servo_map(config, *, fields, pin_field, pin_range):
    """Shared pulse/calibration/pin checks for direct-PWM backends (Pi GPIO, Arduino)."""
    if set(config) != {'frame_width_us', 'min_pulse_us', 'max_pulse_us',
                       'max_simultaneous_moves', 'calibration_verified', 'louvers'} | set(fields):
        raise ValueError('Unexpected servo output config fields')
    for key in ('frame_width_us', 'min_pulse_us', 'max_pulse_us'):
        if not number(config[key]):
            raise ValueError('Pulse settings must be finite numbers')
    if not 0 < config['min_pulse_us'] < config['max_pulse_us'] < config['frame_width_us']:
        raise ValueError('Invalid GPIO pulse bounds')
    if not 16000 <= config['frame_width_us'] <= 25000:
        raise ValueError('Servo frame period must be 16-25 ms')
    if type(config['calibration_verified']) is not bool:
        raise ValueError('calibration_verified must be boolean')
    if type(config['max_simultaneous_moves']) is not int or not 1 <= config['max_simultaneous_moves'] <= 6:
        raise ValueError('Invalid simultaneous move limit')
    if not isinstance(config['louvers'], dict) or set(config['louvers']) != set(LOUVERS):
        raise ValueError('Expected L1..L6 output mappings')
    pins = set()
    for item in config['louvers'].values():
        if item is None:
            continue
        if not isinstance(item, dict) or set(item) != {pin_field, 'points'}:
            raise ValueError(f'Expected {pin_field} and points')
        pin = item[pin_field]
        if type(pin) is not int or not pin_range[0] <= pin <= pin_range[1] or pin in pins:
            raise ValueError(f'Invalid or duplicate {pin_field}')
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
    """Direct lgpio PWM; no gpiozero chip rewriting or startup position pulse."""
    def __init__(self, config, *, enable_hardware=False, scope='bench'):
        validate_gpio(config)
        if enable_hardware is not True or not config['calibration_verified']:
            raise ValueError('Explicit enable and measured GPIO calibration required')
        self.louvers = physical_louvers(config, scope)
        self.pins = {config['louvers'][name]['bcm_pin'] for name in self.louvers}
        import lgpio
        self.gpio = lgpio
        self.config = copy.deepcopy(config)
        self.claimed = set()
        self.handle = None
        candidates = ([config['gpiochip']] if config['gpiochip'] is not None else
                      sorted(int(p.name.removeprefix('gpiochip')) for p in Path('/dev').glob('gpiochip*')))
        matches = []
        try:
            for chip in candidates:
                try:
                    handle = lgpio.gpiochip_open(chip)
                except Exception:
                    if config['gpiochip'] is not None:
                        raise
                    continue
                try:
                    info = lgpio.gpio_get_chip_info(handle)
                    if info[3] in GPIO_CHIP_LABELS:
                        matches.append((chip, handle))
                        handle = None
                finally:
                    if handle is not None:
                        lgpio.gpiochip_close(handle)
            if len(matches) != 1:
                raise ValueError('Expected one accessible Raspberry Pi header GPIO chip '
                                 f'({", ".join(GPIO_CHIP_LABELS)}); configure gpiochip explicitly')
            self.chip, self.handle = matches.pop()
        finally:
            for _, handle in matches:
                lgpio.gpiochip_close(handle)

    def write(self, pin, pulse_us):
        if (self.handle is None or pin not in self.pins or not number(pulse_us)
                or not self.config['min_pulse_us'] <= pulse_us <= self.config['max_pulse_us']):
            raise ValueError('Invalid GPIO pulse output')
        if pin not in self.claimed:
            self.gpio.gpio_claim_output(self.handle, pin, 0)
            self.claimed.add(pin)
        self.gpio.tx_pwm(self.handle, pin, 1e6/self.config['frame_width_us'],
                         pulse_us/self.config['frame_width_us']*100)

    def close(self):
        if self.handle is None:
            return
        try:
            for pin in self.claimed:
                try:
                    # Keep a valid frequency when stopping PWM (zero duty).
                    self.gpio.tx_pwm(self.handle, pin, 1e6/self.config['frame_width_us'], 0)
                    self.gpio.gpio_write(self.handle, pin, 0)
                finally:
                    self.gpio.gpio_free(self.handle, pin)
        finally:
            self.gpio.gpiochip_close(self.handle)
            self.handle = None
            self.claimed.clear()


class GpioAdapter:
    pin_field, backend_label = 'bcm_pin', 'gpio'

    @staticmethod
    def validate(config):
        validate_gpio(config)

    def __init__(self, louver_config, gpio_config, *, backend=None, scope='bench'):
        validate_config(louver_config)
        self.validate(gpio_config)
        self.louver, self.config = copy.deepcopy(louver_config), copy.deepcopy(gpio_config)
        self.backend = backend
        self.scope = scope
        if scope not in ACTUATION_SCOPES:
            raise ValueError('Unknown actuation scope')
        if backend is not None:
            physical_louvers(gpio_config, scope)
        for i, name in enumerate(LOUVERS):
            item = gpio_config['louvers'][name]
            if item and item['points']:
                if item['points'][0]['louver_deg'] > louver_config['min_deg'][i] or item['points'][-1]['louver_deg'] < louver_config['max_deg'][i]:
                    raise ValueError('GPIO calibration must cover configured louver limits')
        self.last_sequence, self.last_time, self.busy_until = 0, -1., -1.
        self.session = None
        self.config_hash = hashlib.sha256(json.dumps(louver_config, sort_keys=True, allow_nan=False).encode()).hexdigest()

    def _authorized(self, event):
        """Bench: manual web only. Live: manual web or camera, with the live scope stamped by the controller."""
        if (event.get('dry_run') is not False or event.get('actuation_permitted') is not True
                or event.get('fan_stop_required') is not True
                or event.get('actuation_scope', 'bench') != self.scope):
            return False
        if self.scope == 'bench':
            return event.get('source_mode') == 'manual_web' and event.get('bench_servo_only') is True
        return event.get('source_mode') in ('manual_web', 'live_camera')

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
        record = dict(event_sequence=seq, source_event=kind, adapter_backend=self.backend_label,
            dry_run=self.backend is None, writes_performed=0, operations=[],
            missing_calibration=[], skipped_unmapped=[], channel_results=[], status='not_a_servo_write')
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
                    record['channel_results'].append(dict(louver=name, opening_deg=angle,
                        dry_run=True, status='simulated_unmapped', writes_performed=0))
                    continue
                pulse = interpolate_pulse(item['points'], angle) if item['points'] else None
                if pulse is None:
                    record['missing_calibration'].append(name)
                record['channel_results'].append(dict(louver=name, opening_deg=angle,
                    dry_run=self.backend is None, writes_performed=0,
                    status='blocked_missing_calibration' if pulse is None else 'would_write'))
                record['operations'].append(dict(louver=name, opening_deg=angle,
                    **{self.pin_field: item[self.pin_field]}, pulse_us=pulse,
                    duty_fraction=pulse/self.config['frame_width_us'] if pulse is not None else None))
            record['status'] = ('blocked_missing_calibration' if record['missing_calibration'] else
                                'would_write' if record['operations'] else 'simulated_unmapped')
            if self.backend is not None and record['operations']:
                if not self._authorized(event) or not number(now_s) or not now <= now_s < ready or record['missing_calibration']:
                    raise ValueError('Hardware event not authorized, fresh, or calibrated')
                try:
                    for op in record['operations']:
                        self.backend.write(op[self.pin_field], op['pulse_us'])
                        record['writes_performed'] += 1
                        result = next(r for r in record['channel_results'] if r['louver'] == op['louver'])
                        result.update(status='written_no_position_feedback', writes_performed=1, dry_run=False)
                    record['status'] = 'written_no_position_feedback'
                except Exception as exc:
                    raise RuntimeError(f'GPIO write failed after {record["writes_performed"]} writes; physical state unknown') from exc
            record['dry_run'] = record['writes_performed'] == 0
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
