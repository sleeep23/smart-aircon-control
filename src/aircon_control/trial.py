"""Measured trials against a running ``aircon-web``: recognition, response time, airflow direction.

Run ``aircon-web`` (auto mode) on this machine, then in a second terminal::

    aircon-trial --kind recognition --positions S1 S3 S5 --repeats 10 --distractor S4 \\
        --output runs/trial_recognition
    aircon-trial --kind direction --positions S1 S3 S5 --repeats 10 --anemometer \\
        --output runs/trial_direction

Each trial: the operator places the person (or cap) at the position and presses Enter (t0).
The tool polls ``/api/state`` for ``--window-s`` seconds and records, relative to t0:

* ``detect_s``   first time the expected sector is selected (or planned) by the vision policy
* ``command_s``  first move batch sent after t0 that opens the expected sector's louver
* ``settled_s``  first poll after that batch where the scheduler's motion estimate is over
                 (time-based estimate, no position feedback)
* ``confused``   the distractor sector (heat source) was selected at any time in the window

With ``--anemometer`` the operator then types the target and opposite wind speeds.
Rows are appended to ``trials.csv`` as they finish; ``summary.json`` compares the totals with
the targets passed on the command line. t0 is a key press, so expect ~0.2 s of human error.
"""
import argparse
import csv
import json
from pathlib import Path
import statistics
import time
import urllib.request

from .local_config import resolve_web_port
from .louver import DEFAULT_CONFIG, LOUVERS, SECTORS

FIELDS = ['trial', 'expected_sector', 'target_louver', 'distractor', 'detect_s', 'command_s', 'settled_s',
          'recognized', 'responded', 'confused', 'target_wind_mps', 'opposite_wind_mps', 'directed',
          'hardware_enabled']


def seen_sectors(decision):
    plan = decision.get('sector_plan') or {}
    selected = decision.get('selected_sector')
    return set(plan) | ({selected} if selected else set())


class TrialRunner:
    def __init__(self, fetch_state, louver_config, *, window_s=5., success_s=1., response_s=3., poll_s=.05,
                 clock=time.monotonic, sleep=time.sleep):
        self.fetch = fetch_state
        self.mapping = louver_config['sector_to_louver']
        self.idle = dict(zip(LOUVERS, louver_config['idle_deg']))
        self.window_s, self.success_s, self.response_s, self.poll_s = window_s, success_s, response_s, poll_s
        self.clock, self.sleep = clock, sleep

    def run_one(self, expected, distractor=None):
        if expected not in SECTORS or (distractor is not None and distractor not in SECTORS):
            raise ValueError('Sectors must be S1..S6')
        louver = self.mapping[expected]
        before = self.fetch().get('transmission_count', 0)
        t0 = self.clock()
        detect = command = settled = None
        confused, hardware = False, None
        while True:
            state = self.fetch()
            elapsed = self.clock()-t0
            hardware = state.get('hardware_enabled')
            seen = seen_sectors((state.get('vision') or {}).get('decision') or {})
            if detect is None and expected in seen:
                detect = elapsed
            if distractor is not None and distractor in seen:
                confused = True
            if command is None and any(
                    row.get('id', 0) > before and any(m['louver'] == louver and m['opening_deg'] > self.idle[louver]
                                                      for m in row.get('moves', []))
                    for row in state.get('recent_transmissions', [])):
                command = elapsed
            elif command is not None and settled is None and state.get('phase') in ('settling', 'ready_estimate'):
                settled = elapsed
            if elapsed >= self.window_s:
                break
            self.sleep(self.poll_s)
        return dict(expected_sector=expected, target_louver=louver, distractor=distractor,
                    detect_s=detect, command_s=command, settled_s=settled,
                    recognized=detect is not None and detect <= self.success_s,
                    responded=settled is not None and settled <= self.response_s,
                    confused=confused, target_wind_mps=None, opposite_wind_mps=None, directed=None,
                    hardware_enabled=hardware)


def add_wind(row, target, opposite, min_ratio):
    row.update(target_wind_mps=target, opposite_wind_mps=opposite,
               directed=target > opposite*min_ratio if opposite > 0 else target > 0)
    return row


def _stats(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return dict(n=len(values), median=round(statistics.median(values), 3),
                p90=round(values[min(len(values)-1, int(.9*len(values)))], 3), max=round(values[-1], 3))


def _rate(rows, key):
    values = [r[key] for r in rows if r[key] is not None]
    return round(sum(values)/len(values), 3) if values else None


def summarize(rows, targets):
    summary = dict(trials=len(rows), recognition_rate=_rate(rows, 'recognized'),
                   confusions=sum(bool(r['confused']) for r in rows),
                   response_rate=_rate(rows, 'responded'), direction_rate=_rate(rows, 'directed'),
                   detect_s=_stats(r['detect_s'] for r in rows), command_s=_stats(r['command_s'] for r in rows),
                   settled_s=_stats(r['settled_s'] for r in rows),
                   hardware_enabled=all(r['hardware_enabled'] for r in rows) if rows else None,
                   per_sector={}, targets=targets)
    for sector in sorted({r['expected_sector'] for r in rows}):
        subset = [r for r in rows if r['expected_sector'] == sector]
        summary['per_sector'][sector] = dict(trials=len(subset), recognized=sum(r['recognized'] for r in subset),
                                             directed=sum(bool(r['directed']) for r in subset))
    distractor_trials = sum(r['distractor'] is not None for r in rows)
    checks = {
        'recognition': (summary['recognition_rate'], lambda v: v >= targets['recognition_rate']),
        'confusion': (summary['confusions'] if distractor_trials else None,
                      lambda v: v <= targets['max_confusions_per_10']*distractor_trials/10),
        'response': (summary['response_rate'], lambda v: v >= targets['response_rate']),
        'direction': (summary['direction_rate'], lambda v: v >= targets['direction_rate']),
    }
    summary['pass'] = {name: (test(value) if value is not None else None) for name, (value, test) in checks.items()}
    return summary


def _fetch(port):
    def fetch():
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=2) as response:
            return json.load(response)
    return fetch


def _ask_float(prompt):
    while True:
        text = input(prompt).strip()
        try:
            value = float(text)
            if value >= 0:
                return value
        except ValueError:
            pass
        print('0 이상의 숫자를 입력하세요 (m/s).')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--port', type=int, help='aircon-web port (default: WEB_PORT / .env)')
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG,
                        help='Must be the same file aircon-web was started with')
    parser.add_argument('--kind', choices=['recognition', 'direction'], required=True)
    parser.add_argument('--positions', nargs='+', choices=SECTORS, required=True)
    parser.add_argument('--repeats', type=int, default=10, help='Trials per position (round-robin order)')
    parser.add_argument('--distractor', choices=SECTORS, help='Sector holding the heat source')
    parser.add_argument('--anemometer', action='store_true', help='Ask for target/opposite wind speed per trial')
    parser.add_argument('--window-s', type=float, default=5.)
    parser.add_argument('--success-s', type=float, default=1., help='Recognition counts if detected within this')
    parser.add_argument('--response-s', type=float, default=3., help='Response counts if motion settles within this')
    parser.add_argument('--min-wind-ratio', type=float, default=1., help='directed = target > opposite x ratio')
    parser.add_argument('--target-recognition', type=float, default=.9)
    parser.add_argument('--target-confusions', type=float, default=1., help='Allowed confusions per 10 trials')
    parser.add_argument('--target-response', type=float, default=.9, help='Share of trials settled in --response-s')
    parser.add_argument('--target-direction', type=float, default=.8)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.repeats < 1 or args.window_s <= 0:
        parser.error('repeats and window must be positive')
    port = resolve_web_port(args.port, args.env_file)
    runner = TrialRunner(_fetch(port), json.loads(args.louver_config.read_text()), window_s=args.window_s,
                         success_s=args.success_s, response_s=args.response_s)
    targets = dict(recognition_rate=args.target_recognition, max_confusions_per_10=args.target_confusions,
                   response_rate=args.target_response, direction_rate=args.target_direction,
                   success_s=args.success_s, response_s=args.response_s, min_wind_ratio=args.min_wind_ratio)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output/'config.json').write_text(json.dumps(vars(args) | dict(port=port, targets=targets),
                                                      default=str, indent=2, ensure_ascii=False))
    order = [p for _ in range(args.repeats) for p in args.positions]
    rows = []
    with (args.output/'trials.csv').open('w', newline='') as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        for index, sector in enumerate(order, 1):
            if input(f'[{index}/{len(order)}] {sector}에 대상을 두고 Enter (q 입력 시 중단): ').strip().lower() == 'q':
                break
            row = runner.run_one(sector, args.distractor)
            if args.anemometer:
                add_wind(row, _ask_float('  표적 구역 풍속 m/s: '), _ask_float('  반대 구역 풍속 m/s: '),
                         args.min_wind_ratio)
            row['trial'] = index
            rows.append(row)
            writer.writerow(row)
            handle.flush()
            print(f"  detect={row['detect_s']} command={row['command_s']} settled={row['settled_s']} "
                  f"recognized={row['recognized']} confused={row['confused']} directed={row['directed']}")
    summary = summarize(rows, targets)
    (args.output/'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if rows and not summary['hardware_enabled']:
        print('주의: aircon-web이 dry-run이었습니다. command/settled는 실제 루버가 아니라 스케줄러 추정입니다.')


if __name__ == '__main__':
    main()
