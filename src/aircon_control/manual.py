"""Single-owner manual command service. Dry-run only, no camera or I2C imports."""
import copy
import json
from pathlib import Path
import threading
import time

from .louver import LOUVERS, LouverCommandBuilder, number
from .scheduler import LouverScheduler
from .hardware_adapter import HardwareAdapter


class ManualController:
    def __init__(self, louver_config, scheduler_config, pca_config, log_dir):
        self.builder = LouverCommandBuilder(louver_config)
        self.scheduler = LouverScheduler(scheduler_config, louver_config)
        self.adapter = HardwareAdapter(louver_config, pca_config)
        self.lock = threading.RLock()
        self.end = threading.Event()
        self.target = None
        self.lease_until = 0.
        self.last_batch = None
        self.last_adapter = None
        self.last_event = None
        self.events = 0
        self.error = None
        self.started = False
        self.directory = Path(log_dir)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.event_log = (self.directory/'scheduled_events.jsonl').open('w')
        self.adapter_log = (self.directory/'pca9685_dry_run.jsonl').open('w')
        for name, config in [('louver', louver_config), ('scheduler', scheduler_config), ('pca', pca_config)]:
            (self.directory/f'{name}_config_used.json').write_text(json.dumps(config, indent=2))
        self.thread = threading.Thread(target=self._run, daemon=True)

    def set_target(self, louver, angle):
        with self.lock:
            if self.error or self.end.is_set():
                raise ValueError('Controller unavailable')
            if louver not in LOUVERS or not number(angle):
                raise ValueError('Invalid louver or angle')
            index = LOUVERS.index(louver)
            if not self.builder.config['min_deg'][index] <= angle <= self.builder.config['max_deg'][index]:
                raise ValueError('Angle outside configured louver range')
            self.target = {'louver': louver, 'opening_deg': angle}
            self.lease_until = time.monotonic()+1.5

    def release(self):
        with self.lock:
            self.target = None
            self.lease_until = 0.

    def heartbeat(self):
        with self.lock:
            if self.target is None or self.lease_until < time.monotonic():
                raise ValueError('Manual lease expired; submit target again')
            self.lease_until = time.monotonic()+1.5

    def _command(self, now):
        valid = self.target is not None and now < self.lease_until
        command = self.builder.build({'time_s': now, 'status': 'target_lost',
                                      'geometry': 'manual_louver_selection'})
        command['source_mode'] = 'manual_web'
        if valid:
            angles = self.builder.config['idle_deg'][:]
            angles[LOUVERS.index(self.target['louver'])] = self.target['opening_deg']
            command.update(mode='target', reason='manual_web_lease',
                           target_louver=self.target['louver'], louver_deg=angles,
                           fan_stop_required=False)
        return command

    def _record(self, events):
        for event in events:
            record = self.adapter.consume(event)
            self.event_log.write(json.dumps(event)+'\n')
            self.adapter_log.write(json.dumps(record)+'\n')
            self.last_event = event
            self.events += 1
            if event['event'] == 'move_batch':
                self.last_batch = event
                self.last_adapter = record
        self.event_log.flush()
        self.adapter_log.flush()

    def start(self):
        self.started = True
        self.thread.start()

    def _run(self):
        try:
            while not self.end.is_set():
                with self.lock:
                    now = time.monotonic()
                    if self.target is not None and now >= self.lease_until:
                        self.target = None
                    self.scheduler.submit(self._command(now), now)
                    self._record(self.scheduler.tick(now))
                self.end.wait(self.scheduler.config['tick_ms']/1000)
        except Exception as exc:
            self.error = str(exc)
            self.end.set()

    def state(self):
        with self.lock:
            now = time.monotonic()
            active = copy.deepcopy(self.scheduler.active)
            phase = ('error' if self.error else 'moving_estimate' if active and now < active['move_until']
                     else 'settling' if active else 'ready_estimate')
            return dict(control_mode='manual', dry_run=True, hardware_enabled=False,
                target=copy.deepcopy(self.target),
                lease_remaining_s=max(0, self.lease_until-now) if self.target else 0,
                phase=phase, batch_interval_s=self.scheduler.interval_s,
                next_batch_in_s=max(0, active['ready_at']-now) if active else 0,
                active_moves=[dict(louver=LOUVERS[i], opening_deg=a) for i, a in active['changes']] if active else [],
                settled_estimate_deg=self.scheduler.pose[:], last_batch=self.last_batch,
                adapter=self.last_adapter, event_count=self.events, error=self.error,
                limits={name: [self.builder.config['min_deg'][i], self.builder.config['max_deg'][i]]
                        for i, name in enumerate(LOUVERS)})

    def close(self):
        self.end.set()
        if not self.started:
            self.event_log.close()
            self.adapter_log.close()
            return
        if self.thread.is_alive():
            self.thread.join(timeout=2)
        try:
            with self.lock:
                if not self.error:
                    self._record(self.scheduler.stop(time.monotonic()))
            while not self.error and not self.scheduler.settled_idle:
                time.sleep(self.scheduler.config['tick_ms']/1000)
                with self.lock:
                    self._record(self.scheduler.tick(time.monotonic()))
        finally:
            self.event_log.close()
            self.adapter_log.close()
