import json
import unittest

from aircon_control.louver import DEFAULT_CONFIG
from aircon_control.trial import TrialRunner, add_wind, summarize

TARGETS = dict(recognition_rate=.9, max_confusions_per_10=1, response_rate=.9, direction_rate=.8,
               success_s=1., response_s=3., min_wind_ratio=1.)


class FakeClock:
    def __init__(self):
        self.now = 0.

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def scripted(clock, script):
    """script(t) -> state at fake time t (seconds since start)."""
    return lambda: script(clock.now)


def state(t, *, sector=None, distractor=False, batch_at=None, louver='L3', move_until=None):
    seen = {'selected_sector': sector} if sector else {}
    if distractor:
        seen['sector_plan'] = {'S4': 45}
    rows = []
    count = 7
    if batch_at is not None and t >= batch_at:
        count = 8
        rows = [dict(id=8, moves=[dict(louver=louver, opening_deg=60)])]
    phase = 'moving_estimate' if move_until is not None and batch_at is not None and batch_at <= t < move_until \
        else 'ready_estimate'
    return dict(transmission_count=count, recent_transmissions=rows, phase=phase, hardware_enabled=True,
                vision=dict(decision=seen))


class TrialTests(unittest.TestCase):
    def runner(self, clock, script):
        return TrialRunner(scripted(clock, script), json.loads(DEFAULT_CONFIG.read_text()),
                           window_s=4, poll_s=.05, clock=clock, sleep=clock.sleep)

    def test_times_detect_command_and_settle(self):
        clock = FakeClock()
        script = lambda t: state(t, sector='S3' if t >= .4 else None, batch_at=.6, move_until=1.5)  # noqa: E731
        row = self.runner(clock, script).run_one('S3')
        self.assertAlmostEqual(row['detect_s'], .4, delta=.06)
        self.assertAlmostEqual(row['command_s'], .6, delta=.06)
        self.assertAlmostEqual(row['settled_s'], 1.5, delta=.06)
        self.assertTrue(row['recognized'] and row['responded'])
        self.assertFalse(row['confused'])

    def test_late_detection_wrong_louver_and_distractor(self):
        clock = FakeClock()
        script = lambda t: state(t, sector='S3' if t >= 1.5 else None, distractor=t < 1,  # noqa: E731
                                 batch_at=.2, louver='L5')
        row = self.runner(clock, script).run_one('S3', distractor='S4')
        self.assertFalse(row['recognized'])
        self.assertTrue(row['confused'])
        self.assertIsNone(row['command_s'])
        self.assertFalse(row['responded'])

    def test_summary_against_targets(self):
        rows = []
        for i in range(10):
            row = dict(expected_sector='S1' if i % 2 else 'S3', distractor='S4', recognized=i != 0,
                       responded=True, confused=i == 3, detect_s=.3, command_s=.5, settled_s=1.2 + i/10,
                       hardware_enabled=True, directed=None)
            rows.append(add_wind(row, 1.2, .3 if i < 8 else 1.5, 1.))
        summary = summarize(rows, TARGETS)
        self.assertEqual(summary['recognition_rate'], .9)
        self.assertEqual(summary['confusions'], 1)
        self.assertEqual(summary['direction_rate'], .8)
        self.assertEqual(summary['pass'], dict(recognition=True, confusion=True, response=True, direction=True))
        self.assertEqual(summary['per_sector']['S3']['trials'], 5)
        self.assertEqual(summary['settled_s']['max'], 2.1)


if __name__ == '__main__':
    unittest.main()
