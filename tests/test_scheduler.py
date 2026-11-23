import copy
import json
import unittest
import io
import threading

from aircon_control.louver import DEFAULT_CONFIG, LouverCommandBuilder
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG, LouverScheduler, LiveScheduler


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.louver = json.loads(DEFAULT_CONFIG.read_text())
        self.config = json.loads(DEFAULT_SCHEDULER_CONFIG.read_text())
        self.scheduler = LouverScheduler(self.config, self.louver)
        self.builder = LouverCommandBuilder(self.louver, 'test')

    def command(self, sector='S1', status='tracking'):
        return self.builder.build(dict(time_s=0, selected_sector=sector,
            status=status, raw_center_px=[100, 100]))

    def initialize(self):
        events = []
        for t in (0., 1., 2., 3.):
            events.extend(self.scheduler.tick(t))
        self.assertTrue(self.scheduler.settled_idle)
        return events

    def test_worst_case_interval_and_startup_unknown_pose(self):
        self.assertAlmostEqual(self.scheduler.move_s, .72)
        self.assertEqual(self.scheduler.interval_s, 1.)
        events = self.initialize()
        moves = [e for e in events if e['event'] == 'move_batch']
        self.assertEqual(len(moves), 3)
        self.assertTrue(all(len(e['moves']) == 2 for e in moves))
        self.assertTrue(all(e['fan_stop_required'] for e in moves))

    def test_heartbeat_does_not_restart_motion_and_repeat_pose_is_suppressed(self):
        self.initialize()
        self.scheduler.submit(self.command(), 3.)
        first = self.scheduler.tick(3.)
        ready_at = self.scheduler.active['ready_at']
        events = first[:]
        for t in (3.1, 3.3, 3.6, 3.9, 4.01, 4.2):
            self.scheduler.submit(self.command(), t)
            events.extend(self.scheduler.tick(t))
            if t < 4:
                self.assertEqual(self.scheduler.active['ready_at'], ready_at)
        self.assertEqual(sum(e['event'] == 'move_batch' for e in events), 1)
        self.assertEqual(self.scheduler.pose[0], 60)

    def test_latest_goal_replaces_intermediate_goal(self):
        self.initialize()
        self.scheduler.submit(self.command('S1'), 3.)
        self.scheduler.tick(3.)
        self.scheduler.submit(self.command('S2'), 3.1)
        self.scheduler.tick(3.1)
        self.scheduler.submit(self.command('S3'), 3.9)
        events = self.scheduler.tick(4.)
        batch = next(e for e in events if e['event'] == 'move_batch')
        self.assertEqual(batch['target_louver_deg'], [0, 0, 60, 0, 0, 0])
        self.assertNotIn('L2', [m['louver'] for m in batch['moves']])

    def test_expired_pending_target_is_not_executed(self):
        self.initialize()
        self.scheduler.submit(self.command('S1'), 3.)
        self.scheduler.tick(3.)
        pending = self.command('S2')
        pending['valid_for_ms'] = 500  # Exercise a short explicit TTL independently of the default.
        self.scheduler.submit(pending, 3.1)
        events = self.scheduler.tick(3.7)
        # Fan stop was already required by the active batch: do not resend it.
        self.assertTrue(self.scheduler.fan_stop)
        self.assertFalse(any(e['event'] == 'move_batch' for e in events))
        events = self.scheduler.tick(4.)
        batch = next(e for e in events if e['event'] == 'move_batch')
        self.assertEqual(batch['target_louver_deg'], [0]*6)
        self.assertEqual(batch['reason'], 'command_expired')

    def test_default_target_survives_half_a_second_but_expires_after_1200_ms(self):
        self.initialize()
        self.scheduler.submit(self.command('S1'), 3.)
        self.scheduler.tick(3.)
        self.scheduler.tick(4.05)  # Allow the existing one-second movement/settling interval to finish.
        self.assertEqual(self.scheduler.pose[0], 60)
        self.assertFalse(self.scheduler.fan_stop)
        events = self.scheduler.tick(4.21)
        batch = next(event for event in events if event['event'] == 'move_batch')
        self.assertEqual(batch['target_louver_deg'], [0]*6)
        self.assertEqual(batch['reason'], 'command_expired')

    def test_idle_cancels_pending_without_interrupting_active_batch(self):
        self.initialize()
        self.scheduler.submit(self.command('S1'), 3.)
        self.scheduler.tick(3.)
        self.scheduler.submit(self.command('S2'), 3.1)
        self.scheduler.submit(self.command(status='target_lost'), 3.2)
        self.assertFalse(any(e['event']=='move_batch' for e in self.scheduler.tick(3.2)))
        events = self.scheduler.tick(4.)
        self.assertEqual(next(e for e in events if e['event']=='move_batch')['target_louver_deg'], [0]*6)

    def test_stop_drains_to_idle_and_rejects_new_input(self):
        self.initialize()
        self.scheduler.submit(self.command(), 3.)
        self.scheduler.tick(3.)
        self.scheduler.stop(3.1)
        self.scheduler.tick(4.)
        self.scheduler.tick(5.)
        self.assertTrue(self.scheduler.settled_idle)
        with self.assertRaises(ValueError):
            self.scheduler.submit(self.command(), 5.1)

    def test_limits_deadband_and_sequence_validation(self):
        self.initialize()
        cmd = self.command()
        cmd['louver_deg'][0] = 1
        self.scheduler.submit(cmd, 3.)
        self.assertFalse(any(e['event']=='move_batch' for e in self.scheduler.tick(3.)))
        with self.assertRaises(ValueError):
            self.scheduler.submit(cmd, 3.1)
        bad = self.command()
        bad['louver_deg'][0] = 76
        with self.assertRaises(ValueError):
            self.scheduler.submit(bad, 3.2)

    def test_config_rejects_invalid_and_slower_spec_extends_interval(self):
        cfg = copy.deepcopy(self.config)
        cfg['servo_seconds_per_60deg'] = .24
        self.assertGreater(LouverScheduler(cfg, self.louver).interval_s, 1.)
        cfg['max_simultaneous_moves'] = 0
        with self.assertRaises(ValueError):
            LouverScheduler(cfg, self.louver)

    def test_live_worker_expires_input_without_camera_callbacks(self):
        self.scheduler.pose = [0]*6
        self.config['tick_ms'] = 5
        self.scheduler.config['tick_ms'] = 5
        output = io.StringIO()
        worker = LiveScheduler(self.scheduler, output)
        command = self.command()
        command['louver_deg'] = [0]*6
        command['valid_for_ms'] = 20
        worker.submit(command)
        worker.start()
        try:
            threading.Event().wait(.15)
        finally:
            worker.close()
        events = [json.loads(s) for s in output.getvalue().splitlines()]
        self.assertTrue(any(e['event']=='fan_stop_requested' and
                            e['reason']=='command_expired' for e in events))


if __name__ == '__main__':
    unittest.main()
