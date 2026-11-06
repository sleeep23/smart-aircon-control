"""Single-owner manual service; dry-run default, explicit detached-servo GPIO mode."""
import copy
from collections import deque
from datetime import datetime, timezone
from itertools import islice
import json
from pathlib import Path
import threading
import time

from .louver import LOUVERS, LouverCommandBuilder, number
from .scheduler import LouverScheduler
from .hardware_adapter import HardwareAdapter
from .gpio_adapter import DEFAULT_GPIO_CONFIG, GpioAdapter, GpioServoBackend


class ManualController:
    def __init__(self, louver_config, scheduler_config, pca_config, log_dir, *,
                 backend='pca9685', gpio_config=None, enable_hardware=False, bench_servo_only=False):
        self.builder = LouverCommandBuilder(louver_config)
        self.scheduler = LouverScheduler(scheduler_config, louver_config)
        if backend not in ('pca9685', 'gpio'):
            raise ValueError('Unknown output backend')
        if enable_hardware and (backend != 'gpio' or not bench_servo_only):
            raise ValueError('Physical output currently supports explicit GPIO bench-servo mode only')
        self.backend_name = backend
        self.gpio_config = gpio_config or json.loads(DEFAULT_GPIO_CONFIG.read_text())
        self.adapter = (GpioAdapter(louver_config, self.gpio_config) if backend == 'gpio'
                        else HardwareAdapter(louver_config, pca_config))
        if enable_hardware and (not self.gpio_config['calibration_verified'] or
                sum(item is not None for item in self.gpio_config['louvers'].values()) != 1):
            raise ValueError('GPIO bench mode requires measured calibration and exactly one configured servo')
        self.enable_hardware = enable_hardware
        self.gpio_backend = None
        self.lock = threading.RLock()
        self.end = threading.Event()
        self.target = None
        self.lease_until = 0.
        self.last_batch = None
        self.last_adapter = None
        self.last_event = None
        self.events = 0
        self.transmission_count = 0
        self.recent_transmissions = deque(maxlen=6)
        self.error = None
        self.started = False
        self.directory = Path(log_dir)
        self.directory.mkdir(parents=True, exist_ok=False)
        self.event_log = (self.directory/'scheduled_events.jsonl').open('w')
        self.adapter_log = (self.directory/'adapter_events.jsonl').open('w')
        self.transmission_log = (self.directory/'transmissions.jsonl').open('w')
        for name, config in [('louver', louver_config), ('scheduler', scheduler_config), ('pca', pca_config)]:
            (self.directory/f'{name}_config_used.json').write_text(json.dumps(config, indent=2))
        if backend == 'gpio':
            (self.directory/'gpio_config_used.json').write_text(json.dumps(self.gpio_config, indent=2))
        self.thread = threading.Thread(target=self._run, daemon=True)

    def set_target(self, louver, angle):
        with self.lock:
            if self.error or self.end.is_set():
                raise ValueError('Controller unavailable')
            if louver not in LOUVERS or not number(angle):
                raise ValueError('Invalid louver or angle')
            if self.backend_name == 'gpio' and self.gpio_config['louvers'][louver] is None:
                raise ValueError('This louver has no GPIO mapping')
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
            event = copy.deepcopy(event)
            if self.gpio_backend is not None:
                event.update(dry_run=False, actuation_permitted=True, bench_servo_only=True)
            record = (self.adapter.consume(event, now_s=time.monotonic()) if self.gpio_backend is not None
                      else self.adapter.consume(event))
            self.event_log.write(json.dumps(event)+'\n')
            self.adapter_log.write(json.dumps(record)+'\n')
            self.last_event = event
            self.events += 1
            if event['event'] == 'move_batch':
                self.last_batch = event
                self.last_adapter = record
                self.transmission_count += 1
                summary = dict(id=self.transmission_count, recorded_at=datetime.now(timezone.utc).isoformat(),
                    moves=event['moves'], status=record['status'], dry_run=record['dry_run'],
                    writes_performed=record['writes_performed'], source_mode=event['source_mode'])
                self.recent_transmissions.append(summary)
                self.transmission_log.write(json.dumps(dict(**summary, event=event, adapter=record))+'\n')
        self.event_log.flush()
        self.adapter_log.flush()
        self.transmission_log.flush()

    def transmissions(self, before=None, limit=50):
        """Newest-first cursor page over this session's persisted move batches."""
        with self.lock:
            total = self.transmission_count
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be between 1 and 100')
        if before is None:
            before = total
        if type(before) is not int or not 0 <= before <= total:
            raise ValueError('Invalid log cursor')
        start = max(0, before-limit)
        with (self.directory/'transmissions.jsonl').open() as file:
            rows = [json.loads(line) for line in islice(file, start, before)]
        return dict(items=rows[::-1], total=total, next_before=start if start else None)

    def start(self):
        if self.enable_hardware:
            self.gpio_backend = GpioServoBackend(self.gpio_config, enable_hardware=True)
            self.adapter.backend = self.gpio_backend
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
            if self.gpio_backend is not None:
                try:
                    self.gpio_backend.close()
                finally:
                    self.gpio_backend = None

    def state(self):
        with self.lock:
            now = time.monotonic()
            active = copy.deepcopy(self.scheduler.active)
            phase = ('error' if self.error else 'moving_estimate' if active and now < active['move_until']
                     else 'settling' if active else 'ready_estimate')
            return dict(control_mode='manual', dry_run=self.gpio_backend is None,
                hardware_enabled=self.gpio_backend is not None, output_backend=self.backend_name,
                available_louvers=[name for name in LOUVERS if self.backend_name != 'gpio' or self.gpio_config['louvers'][name] is not None],
                target=copy.deepcopy(self.target),
                requested_command=copy.deepcopy(self.scheduler.latest),
                angle_deadband_deg=self.scheduler.config['angle_deadband_deg'],
                recent_transmissions=copy.deepcopy(list(self.recent_transmissions)[::-1]),
                transmission_count=self.transmission_count,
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
            self.transmission_log.close()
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
            if self.gpio_backend is not None:
                self.gpio_backend.close()
            self.event_log.close()
            self.adapter_log.close()
            self.transmission_log.close()
