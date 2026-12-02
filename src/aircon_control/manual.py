"""Single-owner louver service; dry-run default, explicit bench (L1) or live (all calibrated) output."""
import copy
from collections import deque
from datetime import datetime, timezone
import json
import threading
import time

from .louver import LOUVERS, LouverCommandBuilder, number
from .scheduler import LouverScheduler
from .log_storage import LogStore
from .hardware_adapter import HardwareAdapter
from .gpio_adapter import DEFAULT_GPIO_CONFIG, GpioAdapter, GpioServoBackend, physical_louvers
from .arduino_bridge import DEFAULT_ARDUINO_CONFIG, ArduinoAdapter, ArduinoSerialBackend
from .pca_servo import DEFAULT_PCA_SERVO_CONFIG, PcaServoAdapter, PcaServoBackend

# Backends that take a per-louver {pin, points} servo map and can drive hardware.
SERVO_BACKENDS = {'gpio': 'bcm_pin', 'arduino': 'pin', 'pi-pca9685': 'channel'}


class ManualController:
    def __init__(self, louver_config, scheduler_config, pca_config, log_dir, *,
                 backend='pca9685', gpio_config=None, enable_hardware=False, bench_servo_only=False, log_policy=None,
                 arduino_config=None, serial_port=None, live_actuation=False, pca_servo_config=None):
        self.builder = LouverCommandBuilder(louver_config)
        self.scheduler = LouverScheduler(scheduler_config, louver_config)
        if backend not in ('pca9685', *SERVO_BACKENDS):
            raise ValueError('Unknown output backend')
        if bench_servo_only and live_actuation:
            raise ValueError('Choose bench-servo-only or live-actuation, not both')
        if enable_hardware and (backend not in SERVO_BACKENDS or not (bench_servo_only or live_actuation)):
            raise ValueError('Physical output needs a gpio, arduino or pi-pca9685 backend '
                             'and --bench-servo-only or --live-actuation')
        self.backend_name = backend
        self.serial_port = serial_port
        self.scope = 'live' if live_actuation else 'bench'
        # Direct-pulse output map (Pi GPIO, Arduino, PCA9685); same schema apart from the pin field.
        self.pin_field = SERVO_BACKENDS.get(backend, 'bcm_pin')
        if backend == 'arduino':
            self.gpio_config = arduino_config or json.loads(DEFAULT_ARDUINO_CONFIG.read_text())
            self.adapter = ArduinoAdapter(louver_config, self.gpio_config, scope=self.scope)
        elif backend == 'pi-pca9685':
            self.gpio_config = pca_servo_config or json.loads(DEFAULT_PCA_SERVO_CONFIG.read_text())
            self.adapter = PcaServoAdapter(louver_config, self.gpio_config, scope=self.scope)
        else:
            self.gpio_config = gpio_config or json.loads(DEFAULT_GPIO_CONFIG.read_text())
            self.adapter = (GpioAdapter(louver_config, self.gpio_config, scope=self.scope) if backend == 'gpio'
                            else HardwareAdapter(louver_config, pca_config))
        # Raises unless the calibrated map fits the scope (bench: L1 only; live: every mapped louver).
        self.physical = set(physical_louvers(self.gpio_config, self.scope)) if enable_hardware else set()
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
        self.logs = LogStore(log_dir, log_policy)
        self.directory = self.logs.directory
        try:
            for name, config in [('louver', louver_config), ('scheduler', scheduler_config), ('pca', pca_config)]:
                self.logs.snapshot(f'{name}_config_used.json', config)
            if backend in SERVO_BACKENDS:
                self.logs.snapshot(f'{backend}_config_used.json', self.gpio_config)
        except Exception:
            self.logs.close()
            raise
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
            event = copy.deepcopy(event)
            if self.gpio_backend is not None:
                event.update(dry_run=False, actuation_permitted=True,
                             bench_servo_only=self.scope == 'bench', actuation_scope=self.scope)
            record = (self.adapter.consume(event, now_s=time.monotonic()) if self.gpio_backend is not None
                      else self.adapter.consume(event))
            self.logs.write('scheduled_events', event)
            self.logs.write('adapter_events', record)
            self.last_event = event
            self.events += 1
            if event['event'] == 'move_batch':
                self.last_batch = event
                self.last_adapter = record
                self.transmission_count += 1
                summary = dict(id=self.transmission_count, recorded_at=datetime.now(timezone.utc).isoformat(),
                    moves=event['moves'], channel_results=record.get('channel_results', []), status=record['status'], dry_run=record['dry_run'],
                    writes_performed=record['writes_performed'], source_mode=event['source_mode'])
                self.recent_transmissions.append(summary)
                self.logs.write('transmissions', dict(**summary, event=event, adapter=record))

    def transmissions(self, before=None, limit=50):
        """Newest-first cursor page over this session's persisted move batches."""
        with self.lock:
            total = self.transmission_count
        return self.logs.transmission_page(total, before, limit)

    def start(self):
        if self.enable_hardware:
            if self.backend_name == 'arduino':
                self.gpio_backend = ArduinoSerialBackend(self.gpio_config, enable_hardware=True,
                                                         port=self.serial_port, scope=self.scope)
            elif self.backend_name == 'pi-pca9685':
                self.gpio_backend = PcaServoBackend(self.gpio_config, enable_hardware=True, scope=self.scope)
            else:
                self.gpio_backend = GpioServoBackend(self.gpio_config, enable_hardware=True, scope=self.scope)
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
                self.logs.cleanup_if_due()
                self.end.wait(self.scheduler.config['tick_ms']/1000)
        except Exception as exc:
            self.error = str(exc)
            self.end.set()
            if self.gpio_backend is not None:
                try:
                    self.gpio_backend.close()
                finally:
                    self.gpio_backend = None

    def _louver_outputs(self):
        outputs = {}
        for name in LOUVERS:
            item = self.gpio_config['louvers'][name] if self.backend_name in SERVO_BACKENDS else None
            physical = self.gpio_backend is not None and name in self.physical
            outputs[name] = dict(
                output_mode='hardware' if physical else 'dry_run',
                mapped=item is not None,
                calibration_ready=bool(item and item['points'] and self.gpio_config['calibration_verified']),
                bcm_pin=item['bcm_pin'] if item and self.pin_field == 'bcm_pin' else None,
                arduino_pin=item['pin'] if item and self.pin_field == 'pin' else None,
                pca_channel=item['channel'] if item and self.pin_field == 'channel' else None,
                position_feedback=False,
                status=('hardware_ready_no_feedback' if physical else
                        'blocked_missing_calibration' if item and not (item['points'] and self.gpio_config['calibration_verified']) else 'dry_run'),
                last_result=None)
        for row in self.recent_transmissions:
            for result in row.get('channel_results', []):
                outputs[result['louver']]['last_result'] = copy.deepcopy(result)
        return outputs

    def state(self):
        with self.lock:
            now = time.monotonic()
            active = copy.deepcopy(self.scheduler.active)
            phase = ('error' if self.error else 'moving_estimate' if active and now < active['move_until']
                     else 'settling' if active else 'ready_estimate')
            return dict(control_mode='manual', dry_run=self.gpio_backend is None,
                hardware_enabled=self.gpio_backend is not None, output_backend=self.backend_name,
                actuation_scope=self.scope if self.gpio_backend is not None else None,
                direction_mapping_calibrated=self.builder.config['direction_mapping_calibrated'],
                available_louvers=list(LOUVERS),
                louver_outputs=self._louver_outputs(),
                target=copy.deepcopy(self.target),
                requested_command=copy.deepcopy(self.scheduler.latest),
                angle_deadband_deg=self.scheduler.config['angle_deadband_deg'],
                recent_transmissions=copy.deepcopy(list(self.recent_transmissions)[::-1]),
                transmission_count=self.transmission_count, log_storage=self.logs.state(),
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
            self.logs.close()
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
            self.logs.close()
