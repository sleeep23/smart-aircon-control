"""Latest-goal scheduler with conservative timed batches; no hardware writes."""
import copy
import hashlib
import json
import math
from pathlib import Path
import threading
import time

from .louver import number, LOUVERS


DEFAULT_SCHEDULER_CONFIG = Path(__file__).with_name('scheduler_config.json')


class LouverScheduler:
    def __init__(self, config, louver_config):
        expected = {'servo_seconds_per_60deg', 'max_servo_travel_deg',
                    'load_time_multiplier', 'settle_ms', 'transport_margin_ms',
                    'minimum_batch_interval_ms', 'max_simultaneous_moves',
                    'angle_deadband_deg', 'tick_ms'}
        if set(config) != expected or not all(number(v) for v in config.values()):
            raise ValueError('Invalid scheduler settings')
        if min(config.values()) <= 0 or config['max_servo_travel_deg'] > 180:
            raise ValueError('Scheduler settings must be positive; travel <= 180')
        if type(config['max_simultaneous_moves']) is not int or not 1 <= config['max_simultaneous_moves'] <= 6:
            raise ValueError('max_simultaneous_moves must be an integer in [1,6]')
        self.config = copy.deepcopy(config)
        self.louver_config = copy.deepcopy(louver_config)
        self.louver_config_sha256 = hashlib.sha256(
            json.dumps(louver_config, sort_keys=True, allow_nan=False).encode()).hexdigest()
        self.source_mode = None
        self.config_sha256 = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        move_ms = config['servo_seconds_per_60deg']*config['max_servo_travel_deg']/60*1000*config['load_time_multiplier']
        self.move_s = move_ms/1000
        budget_ms = move_ms+config['settle_ms']+config['transport_margin_ms']
        self.interval_s = math.ceil(max(budget_ms, config['minimum_batch_interval_ms'])/10)*.01
        self.pose = [None]*6  # Unknown at startup: explicitly schedule an idle pose first.
        self.active = None
        self.latest = None
        self.received_at = None
        self.last_sequence = 0
        self.session = None
        self.previous_tick = None
        self.event_sequence = 0
        self.fan_stop = None
        self.stopping = False

    def submit(self, command, now):
        self._time(now)
        if self.stopping:
            raise ValueError('Scheduler is stopping')
        if command.get('mode') not in ('target', 'idle'):
            raise ValueError('Invalid command mode')
        angles = command.get('louver_deg')
        if not isinstance(angles, list) or len(angles) != 6 or not all(number(a) for a in angles):
            raise ValueError('Expected six finite angles')
        for i, angle in enumerate(angles):
            if not self.louver_config['min_deg'][i] <= angle <= self.louver_config['max_deg'][i]:
                raise ValueError('Angle outside louver limits')
        if command.get('louver_order') != list(LOUVERS):
            raise ValueError('Invalid louver ordering')
        if command.get('dry_run') is not True or command.get('actuation_permitted') is not False:
            raise ValueError('Only dry-run commands are supported')
        if type(command.get('sequence')) is not int or command['sequence'] < 1:
            raise ValueError('Invalid sequence')
        if not isinstance(command.get('session_id'), str) or not command['session_id']:
            raise ValueError('Missing session')
        if type(command.get('valid_for_ms')) is not int or command['valid_for_ms'] <= 0:
            raise ValueError('Invalid TTL')
        if self.session is not None and command['session_id'] != self.session:
            raise ValueError('Create a new scheduler for a new command session')
        if command['sequence'] <= self.last_sequence:
            raise ValueError('Duplicate or out-of-order command')
        if self.received_at is not None and now < self.received_at:
            raise ValueError('Receipt time went backwards')
        self.session, self.last_sequence = command['session_id'], command['sequence']
        self.latest, self.received_at = copy.deepcopy(command), now
        self.source_mode = command.get('source_mode', 'unknown')
        # A same-goal heartbeat refreshes freshness, never the active motion timer.

    @staticmethod
    def _time(now):
        if not number(now) or now < 0:
            raise ValueError('Invalid scheduler clock')

    def stop(self, now):
        self._time(now)
        self.stopping = True
        self.latest = None
        return self.tick(now)

    def _event(self, now, kind, **fields):
        self.event_sequence += 1
        return dict(schema_version=1, event_sequence=self.event_sequence,
                    scheduler_time_s=now, event=kind, dry_run=True,
                    actuation_permitted=False, session_id=self.session,
                    source_mode=self.source_mode or 'unknown',
                    louver_config_sha256=self.louver_config_sha256,
                    scheduler_config_sha256=self.config_sha256, **fields)

    def tick(self, now):
        self._time(now)
        if self.previous_tick is not None and now < self.previous_tick:
            raise ValueError('Scheduler clock went backwards')
        self.previous_tick = now
        events = []
        if self.active is not None and now >= self.active['ready_at']-1e-9:
            for index, angle in self.active['changes']:
                self.pose[index] = angle
            events.append(self._event(now, 'estimated_batch_complete',
                batch_id=self.active['batch_id'], position_feedback=False))
            self.active = None
        fresh = (not self.stopping and self.latest is not None and
                 now-self.received_at < self.latest['valid_for_ms']/1000)
        ready_pose = all(a is not None for a in self.pose)
        targeting = fresh and self.latest['mode'] == 'target' and ready_pose
        goal = self.latest['louver_deg'][:] if targeting else self.louver_config['idle_deg'][:]
        reason = ('target' if targeting else 'stopping' if self.stopping else
                  'startup_homing_estimate' if not ready_pose else
                  'command_expired' if not fresh else 'idle_request')
        need_stop = not targeting
        # Fan stop is an immediate logical request; do not interrupt active servo motion.
        if need_stop and self.fan_stop is not True:
            self.fan_stop = True
            events.append(self._event(now, 'fan_stop_requested', reason=reason,
                                      acknowledged=False))
        if self.active is not None:
            return events
        changed = [i for i, (old, new) in enumerate(zip(self.pose, goal))
                   if old is None or abs(old-new) > self.config['angle_deadband_deg']]
        # Close/decrease old openings before opening a different outlet.
        changed.sort(key=lambda i: (0 if self.pose[i] is None or goal[i] < self.pose[i] else 1, i))
        if changed:
            indexes = changed[:self.config['max_simultaneous_moves']]
            batch_id = self.event_sequence+1
            changes = [(i, goal[i]) for i in indexes]
            self.active = dict(changes=changes, batch_id=batch_id,
                               ready_at=now+self.interval_s, move_until=now+self.move_s)
            self.fan_stop = True  # A future hardware adapter must enforce the interlock.
            events.append(self._event(now, 'move_batch', batch_id=batch_id,
                reason=reason, source_sequence=self.latest['sequence'] if fresh else None,
                louver_order=list(LOUVERS), target_louver_deg=goal,
                moves=[dict(louver=LOUVERS[i], opening_deg=a) for i, a in changes],
                estimated_move_until_s=self.active['move_until'],
                next_batch_not_before_s=self.active['ready_at'],
                batch_interval_ms=round(self.interval_s*1000),
                fan_stop_required=True, position_feedback=False))
        elif targeting and self.fan_stop is True:
            self.fan_stop = False
            events.append(self._event(now, 'fan_resume_candidate',
                source_sequence=self.latest['sequence'],
                reason='estimated_pose_matches_latest_fresh_goal',
                acknowledged=False))
        return events

    @property
    def settled_idle(self):
        return self.active is None and all(a is not None and abs(a-b) <= self.config['angle_deadband_deg']
            for a, b in zip(self.pose, self.louver_config['idle_deg']))


class LiveScheduler:
    """Independent tick thread so acquisition stalls still expire the latest goal."""
    def __init__(self, scheduler, output):
        self.scheduler, self.output = scheduler, output
        self.lock = threading.Lock()
        self.end = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def _write(self, events):
        for event in events:
            self.output.write(json.dumps(event, allow_nan=False)+'\n')
        self.output.flush()

    def submit(self, command):
        with self.lock:
            if self.error:
                raise RuntimeError('Scheduler worker failed') from self.error
            self.scheduler.submit(command, time.monotonic())

    def _run(self):
        try:
            while not self.end.is_set():
                with self.lock:
                    self._write(self.scheduler.tick(time.monotonic()))
                self.end.wait(self.scheduler.config['tick_ms']/1000)
        except Exception as exc:
            self.error = exc
            self.end.set()

    def close(self):
        self.end.set()
        self.thread.join()
        if self.error:
            raise RuntimeError('Scheduler worker failed') from self.error
        with self.lock:
            self._write(self.scheduler.stop(time.monotonic()))
        while not self.scheduler.settled_idle:
            time.sleep(self.scheduler.config['tick_ms']/1000)
            self._write(self.scheduler.tick(time.monotonic()))


class SchedulerRecorder:
    def __init__(self, scheduler_config, louver_config, output_path, live=False):
        self.scheduler = LouverScheduler(scheduler_config, louver_config)
        self.output = Path(output_path).open('x')
        self.worker = LiveScheduler(self.scheduler, self.output) if live else None
        self.next_tick = 0.
        self.last_input = -1.
        if self.worker:
            self.worker.start()

    def _write(self, events):
        for event in events:
            self.output.write(json.dumps(event, allow_nan=False)+'\n')

    def submit(self, command):
        if self.worker:
            self.worker.submit(command)
            return
        now = command['source_time_s']
        if not number(now) or now < self.last_input:
            raise ValueError('Replay time went backwards')
        step = self.scheduler.config['tick_ms']/1000
        while self.next_tick < now-1e-9:
            self._write(self.scheduler.tick(self.next_tick))
            self.next_tick += step
        self.scheduler.submit(command, now)
        self._write(self.scheduler.tick(now))
        self.next_tick = now+step
        self.last_input = now

    def close(self):
        try:
            if self.worker:
                self.worker.close()
            else:
                now = max(0., self.last_input)
                self._write(self.scheduler.stop(now))
                while not self.scheduler.settled_idle:
                    now += self.scheduler.config['tick_ms']/1000
                    self._write(self.scheduler.tick(now))
        finally:
            self.output.close()
