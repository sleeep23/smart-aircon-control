"""Scheduler batch -> calibrated PCA9685 writes. CLI is dry-run only."""
import argparse
import copy
import hashlib
import json
import math
from pathlib import Path

from .louver import DEFAULT_CONFIG, LOUVERS, number, validate_config


DEFAULT_PCA_CONFIG = Path(__file__).with_name('pca9685_config.json')


def validate_pca(config):
    if set(config) != {'i2c_address', 'frequency_hz', 'reference_clock_speed_hz',
                       'min_pulse_us', 'max_pulse_us', 'max_simultaneous_moves'}:
        raise ValueError('Unexpected PCA config fields')
    if not all(number(v) for v in config.values()):
        raise ValueError('PCA settings must be finite numbers')
    if type(config['i2c_address']) is not int or not 0x08 <= config['i2c_address'] <= 0x77:
        raise ValueError('Invalid I2C address')
    if not 40 <= config['frequency_hz'] <= 60:
        raise ValueError('This SG90 adapter supports 40-60 Hz only')
    if type(config['reference_clock_speed_hz']) is not int or config['reference_clock_speed_hz'] <= 0:
        raise ValueError('Invalid reference clock')
    if not 0 < config['min_pulse_us'] < config['max_pulse_us'] < 1e6/60:
        raise ValueError('Invalid pulse limits')
    if type(config['max_simultaneous_moves']) is not int or not 1 <= config['max_simultaneous_moves'] <= 6:
        raise ValueError('Invalid move limit')
    prescale = int(config['reference_clock_speed_hz']/4096/config['frequency_hz']+.5)-1
    if not 3 <= prescale <= 255:
        raise ValueError('Invalid PCA prescaler')
    return config['reference_clock_speed_hz']/4096/(prescale+1)


def interpolate_pulse(points, angle):
    if not points[0]['louver_deg'] <= angle <= points[-1]['louver_deg']:
        raise ValueError('Angle outside calibration coverage; extrapolation disabled')
    for a, b in zip(points, points[1:]):
        if a['louver_deg'] <= angle <= b['louver_deg']:
            alpha = (angle-a['louver_deg'])/(b['louver_deg']-a['louver_deg'])
            return a['pulse_us']+alpha*(b['pulse_us']-a['pulse_us'])
    raise ValueError('No interpolation segment')


class Pca9685Backend:
    """Explicit opt-in low-level writer. Never constructed by the dry-run CLI.

    Caller owns the I2C bus and physical fan interlock. Current scheduler only
    produces dry-run events, which HardwareAdapter refuses to send here.
    """
    def __init__(self, i2c, config, *, enable_hardware=False):
        validate_pca(config)
        if enable_hardware is not True:
            raise ValueError('Explicit hardware enable required')
        from adafruit_pca9685 import PCA9685
        self.pca = PCA9685(i2c, address=config['i2c_address'],
                           reference_clock_speed=config['reference_clock_speed_hz'])
        self.pca.frequency = config['frequency_hz']

    @property
    def frequency_hz(self):
        return self.pca.frequency

    def write(self, channel, duty_cycle_u16):
        self.pca.channels[channel].duty_cycle = duty_cycle_u16

    def close(self):
        self.pca.deinit()


class HardwareAdapter:
    def __init__(self, louver_config, pca_config, *, backend=None,
                 fan_stop_confirmed=None):
        validate_config(louver_config)
        self.frequency = validate_pca(pca_config)
        self.louver = copy.deepcopy(louver_config)
        self.pca_config = copy.deepcopy(pca_config)
        self.backend = backend
        self.fan_stop_confirmed = fan_stop_confirmed
        self.session = None
        self.last_sequence = 0
        self.last_time = -1.
        self.busy_until = -1.
        self.config_hash = hashlib.sha256(json.dumps(louver_config, sort_keys=True,
                                             allow_nan=False).encode()).hexdigest()
        if backend is not None:
            if not louver_config['direction_mapping_calibrated'] or not louver_config['servo_calibration_verified']:
                raise ValueError('Hardware output requires verified direction and servo calibration')
            if not callable(fan_stop_confirmed):
                raise ValueError('Hardware output requires physical fan-stop confirmation callback')
            self.frequency = backend.frequency_hz
            if not number(self.frequency) or not 40 <= self.frequency <= 60:
                raise ValueError('Invalid backend frequency')

    def consume(self, event, *, now_s=None):
        sequence = event.get('event_sequence')
        session = event.get('session_id')
        timestamp = event.get('scheduler_time_s')
        if type(sequence) is not int or sequence <= self.last_sequence:
            raise ValueError('Duplicate or out-of-order event')
        if not isinstance(session, str) or not session or (self.session is not None and session != self.session):
            raise ValueError('Invalid or changed event session')
        if not number(timestamp) or timestamp < self.last_time:
            raise ValueError('Invalid event clock')
        if event.get('schema_version') != 1:
            raise ValueError('Unknown event schema')
        if event.get('event') not in ('move_batch', 'estimated_batch_complete',
                                      'fan_stop_requested', 'fan_resume_candidate'):
            raise ValueError('Unknown scheduler event')
        supplied_hash = event.get('louver_config_sha256')
        if supplied_hash is not None and supplied_hash != self.config_hash:
            raise ValueError('Louver configuration hash mismatch')
        record = dict(schema_version=1, event_sequence=sequence, session_id=session,
            scheduler_time_s=timestamp, source_event=event['event'],
            adapter_mode='dry_run' if self.backend is None else 'hardware',
            dry_run=self.backend is None,
            writes_performed=0, louver_config_sha256=self.config_hash,
            scheduler_config_binding_present=supplied_hash is not None,
            i2c_address=self.pca_config['i2c_address'],
            pca_config_sha256=hashlib.sha256(json.dumps(self.pca_config,
                sort_keys=True, allow_nan=False).encode()).hexdigest(),
            mapping_verified=self.louver['direction_mapping_calibrated'],
            servo_calibration_verified=self.louver['servo_calibration_verified'],
            pwm_frequency_hz=self.frequency, operations=[], missing_calibration=[])
        if event['event'] != 'move_batch':
            record['status'] = 'not_a_servo_write'
            record['note'] = 'Fan requests and estimated completion are not hardware acknowledgements'
        else:
            moves = event.get('moves')
            if not isinstance(moves, list) or not 1 <= len(moves) <= self.pca_config['max_simultaneous_moves']:
                raise ValueError('Invalid batch size')
            if event.get('fan_stop_required') is not True:
                raise ValueError('Move batch must request fan-stop interlock')
            ready_at = event.get('next_batch_not_before_s')
            if not number(ready_at) or ready_at <= timestamp or timestamp < self.busy_until-1e-7:
                raise ValueError('Overlapping batch or invalid completion deadline')
            goal = event.get('target_louver_deg')
            if event.get('louver_order') != list(LOUVERS) or not isinstance(goal, list) or len(goal) != 6:
                raise ValueError('Invalid louver vector/order')
            for i, angle in enumerate(goal):
                if not number(angle) or not self.louver['min_deg'][i] <= angle <= self.louver['max_deg'][i]:
                    raise ValueError('Invalid goal angle')
            seen = set()
            for move in moves:
                name, angle = move.get('louver'), move.get('opening_deg')
                if name not in LOUVERS or name in seen:
                    raise ValueError('Unknown or duplicate louver')
                seen.add(name)
                if not number(angle) or angle != goal[LOUVERS.index(name)]:
                    raise ValueError('Move angle does not match target vector')
                calibration = self.louver['servo_calibration'][name]
                operation = dict(louver=name, opening_deg=angle, pca_channel=None,
                                 pulse_us=None, pca_counts_12bit=None, duty_cycle_u16=None)
                if calibration is None:
                    record['missing_calibration'].append(name)
                else:
                    pulse = interpolate_pulse(calibration['points'], angle)
                    if not self.pca_config['min_pulse_us'] <= pulse <= self.pca_config['max_pulse_us']:
                        raise ValueError('Interpolated pulse outside configured limits')
                    counts = int(pulse*self.frequency*4096/1e6+.5)
                    if not 1 <= counts <= 4095:
                        raise ValueError('Pulse is not representable on PCA9685')
                    operation.update(pca_channel=calibration['pca_channel'], pulse_us=pulse,
                        pca_counts_12bit=counts, duty_cycle_u16=counts << 4,
                        quantized_pulse_us=counts/self.frequency/4096*1e6)
                record['operations'].append(operation)
            record['status'] = 'blocked_missing_calibration' if record['missing_calibration'] else 'would_write'
            # Resolve and validate the whole batch before any channel write.
            if self.backend is not None:
                if record['missing_calibration']:
                    raise ValueError('Batch has missing calibration')
                if event.get('dry_run') is not False or event.get('actuation_permitted') is not True:
                    raise ValueError('Dry-run event cannot drive hardware')
                if event.get('source_mode') != 'live_camera' or supplied_hash is None:
                    raise ValueError('Hardware requires a live event with configuration binding')
                if not number(now_s) or not timestamp <= now_s < ready_at:
                    raise ValueError('Hardware event expired or wrong clock domain')
                if self.fan_stop_confirmed() is not True:
                    raise ValueError('Physical fan stop is not confirmed')
                try:
                    for operation in record['operations']:
                        self.backend.write(operation['pca_channel'], operation['duty_cycle_u16'])
                        record['writes_performed'] += 1
                    record['status'] = 'written_no_position_feedback'
                except Exception as exc:
                    # I2C channel writes are sequential, not an atomic batch.
                    raise RuntimeError(f'PCA write failed after {record["writes_performed"]} writes; physical state unknown') from exc
            self.busy_until = ready_at
        self.session, self.last_sequence, self.last_time = session, sequence, timestamp
        return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--pca-config', type=Path, default=DEFAULT_PCA_CONFIG)
    parser.add_argument('--dry-run', action='store_true', help='Default and only CLI mode')
    args = parser.parse_args()
    adapter = HardwareAdapter(json.loads(args.louver_config.read_text()),
                              json.loads(args.pca_config.read_text()))
    # Preflight entire input, preserving output absence if an event is malformed.
    records = [adapter.consume(json.loads(line)) for line in args.events.read_text().splitlines() if line.strip()]
    if not records:
        raise ValueError('No events')
    with args.output.open('x') as output:
        for record in records:
            output.write(json.dumps(record, allow_nan=False)+'\n')
    print(json.dumps(dict(mode='dry_run', events=len(records),
        batches=sum(r['source_event']=='move_batch' for r in records),
        unresolved_batches=sum(r['status']=='blocked_missing_calibration' for r in records),
        writes_performed=0, output=str(args.output)), indent=2))


if __name__ == '__main__':
    main()
