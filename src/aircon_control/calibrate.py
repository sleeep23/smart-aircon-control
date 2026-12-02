"""Interactive servo calibration: jog raw pulses on one louver and save measured points.

The web console refuses hardware output until a louver has measured ``points``; this tool
produces them. It drives exactly one louver, with the servo map's pulse limits, and writes
an updated copy of the servo map (it never edits the input file in place)::

    aircon-calibrate --backend pi-pca9685 --louver L3 --output calib/pca_servo_config.json
    aircon-calibrate --backend arduino --serial-port /dev/ttyACM0 --louver L1 --output calib/arduino_config.json

Commands at the prompt::

    1500        send a 1500 us pulse (stays within min/max_pulse_us)
    + / -       step the last pulse by --step-us (default 10)
    p 30        record "this pulse = 30 deg opening" (closed is 0 deg)
    u           undo the last recorded point
    w           write the output config with this louver's points
    q           stop pulses and quit

Record at least the closed position and the maximum opening (``louver_config`` min/max_deg).
Set ``calibration_verified`` to true by hand only after every mapped louver is measured.
"""
import argparse
import copy
import json
from pathlib import Path

from .arduino_bridge import DEFAULT_ARDUINO_CONFIG, ArduinoSerialBackend, validate_arduino
from .gpio_adapter import DEFAULT_GPIO_CONFIG, GpioServoBackend, validate_gpio
from .louver import DEFAULT_CONFIG, LOUVERS
from .pca_servo import DEFAULT_PCA_SERVO_CONFIG, PcaServoBackend, validate_pca_servo

BACKENDS = {
    'pi-pca9685': (DEFAULT_PCA_SERVO_CONFIG, 'channel', validate_pca_servo),
    'arduino': (DEFAULT_ARDUINO_CONFIG, 'pin', validate_arduino),
    'gpio': (DEFAULT_GPIO_CONFIG, 'bcm_pin', validate_gpio),
}


def jog_config(config, louver):
    """A copy that maps only ``louver`` across the whole pulse range, so raw pulses can be sent."""
    if config['louvers'].get(louver) is None:
        raise ValueError(f'{louver} has no pin/channel in this servo map')
    jog = copy.deepcopy(config)
    jog['louvers'] = {name: None for name in LOUVERS}
    jog['louvers'][louver] = dict(jog_point_map(config, louver))
    jog['calibration_verified'] = True
    return jog


def jog_point_map(config, louver):
    item = copy.deepcopy(config['louvers'][louver])
    item['points'] = [dict(louver_deg=0, pulse_us=config['min_pulse_us']),
                      dict(louver_deg=180, pulse_us=config['max_pulse_us'])]
    return item


def apply_points(config, louver, points, validate):
    result = copy.deepcopy(config)
    result['louvers'][louver]['points'] = sorted(copy.deepcopy(points), key=lambda p: p['louver_deg'])
    result['calibration_verified'] = False  # flip by hand once every mapped louver is measured
    validate(result)
    return result


class Session:
    def __init__(self, backend, config, louver, pin_field, *, step_us=10):
        self.backend, self.config, self.louver = backend, config, louver
        self.pin = config['louvers'][louver][pin_field]
        self.step = step_us
        self.pulse = None
        self.points = []

    def send(self, pulse):
        pulse = max(self.config['min_pulse_us'], min(self.config['max_pulse_us'], round(pulse)))
        self.backend.write(self.pin, pulse)
        self.pulse = pulse
        return pulse

    def handle(self, line):
        """Returns (message, done)."""
        parts = line.split()
        if not parts:
            return '', False
        head = parts[0].lower()
        if head == 'q':
            return 'stop', True
        if head in ('+', '-'):
            if self.pulse is None:
                return '먼저 펄스 값을 입력하세요 (예: 1500)', False
            return f'pulse {self.send(self.pulse + (self.step if head == "+" else -self.step))} us', False
        if head == 'p' and len(parts) == 2:
            if self.pulse is None:
                return '먼저 펄스를 보내세요', False
            try:
                deg = float(parts[1])
            except ValueError:
                return '각도는 숫자로 (예: p 30)', False
            if not 0 <= deg <= 180 or any(p['louver_deg'] == deg for p in self.points):
                return '각도는 0–180, 중복 없이', False
            self.points.append(dict(louver_deg=deg, pulse_us=self.pulse))
            return f'recorded {deg} deg = {self.pulse} us ({len(self.points)} points)', False
        if head == 'u':
            return (f'removed {self.points.pop()}' if self.points else 'no points'), False
        try:
            return f'pulse {self.send(float(head))} us', False
        except ValueError:
            return '알 수 없는 명령 (도움말: 펄스 숫자, +, -, p <deg>, u, w, q)', False


def _backend(name, jog, args):
    if name == 'pi-pca9685':
        return PcaServoBackend(jog, enable_hardware=True, scope='live')
    if name == 'arduino':
        return ArduinoSerialBackend(jog, enable_hardware=True, port=args.serial_port, scope='live')
    return GpioServoBackend(jog, enable_hardware=True, scope='live')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--backend', choices=sorted(BACKENDS), required=True)
    parser.add_argument('--config', type=Path, help='Servo map to start from (default: the backend default)')
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--louver', choices=LOUVERS, required=True)
    parser.add_argument('--serial-port', help='Arduino serial device')
    parser.add_argument('--step-us', type=int, default=10)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    default, pin_field, validate = BACKENDS[args.backend]
    config = json.loads((args.config or default).read_text())
    validate(config)
    limits = json.loads(args.louver_config.read_text())
    index = LOUVERS.index(args.louver)
    jog = jog_config(config, args.louver)
    print(f'{args.louver}: {pin_field}={config["louvers"][args.louver][pin_field]}, '
          f'pulse {config["min_pulse_us"]}–{config["max_pulse_us"]} us, '
          f'record {limits["min_deg"][index]}–{limits["max_deg"][index]} deg. 서보를 지켜보며 1500부터 시작하세요.')
    backend = _backend(args.backend, jog, args)
    session = Session(backend, config, args.louver, pin_field, step_us=args.step_us)
    try:
        while True:
            line = input('> ').strip()
            if line.lower() == 'w':
                try:
                    result = apply_points(config, args.louver, session.points, validate)
                    covered = session.points and min(p['louver_deg'] for p in session.points) <= limits['min_deg'][index] \
                        and max(p['louver_deg'] for p in session.points) >= limits['max_deg'][index]
                except ValueError as exc:
                    print(f'저장 불가: {exc}')
                    continue
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(result, indent=2)+'\n')
                print(f'wrote {args.output}' + ('' if covered else
                      ' (주의: louver_config min/max_deg를 덮지 않습니다 — 웹 시작이 거부됩니다)'))
                continue
            message, done = session.handle(line)
            if message:
                print(message)
            if done:
                break
    finally:
        backend.close()


if __name__ == '__main__':
    main()
