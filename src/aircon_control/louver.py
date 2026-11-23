"""Map policy observations to absolute louver opening angles, never to PWM."""
import copy
import hashlib
import json
import math
from pathlib import Path
import uuid


SECTORS = tuple(f'S{i}' for i in range(1, 7))
LOUVERS = tuple(f'L{i}' for i in range(1, 7))
DEFAULT_CONFIG = Path(__file__).with_name('louver_config.json')


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_config(config):
    keys = {'schema_version', 'direction_mapping_calibrated',
            'servo_calibration_verified', 'sector_to_louver', 'open_deg',
            'idle_deg', 'min_deg', 'max_deg', 'valid_for_ms', 'servo_calibration'}
    if set(config) != keys or type(config['schema_version']) is not int or config['schema_version'] != 1:
        raise ValueError('Unexpected config keys or schema version')
    for flag in ('direction_mapping_calibrated', 'servo_calibration_verified'):
        if type(config[flag]) is not bool:
            raise ValueError(f'{flag} must be boolean')
    mapping = config['sector_to_louver']
    if not isinstance(mapping, dict) or set(mapping) != set(SECTORS) or set(mapping.values()) != set(LOUVERS):
        raise ValueError('sector_to_louver must be a one-to-one S1..S6 -> L1..L6 mapping')
    for name in ('open_deg', 'idle_deg', 'min_deg', 'max_deg'):
        vector = config[name]
        if not isinstance(vector, list) or len(vector) != 6 or not all(number(v) for v in vector):
            raise ValueError(f'{name} must contain six finite numbers')
    for i in range(6):
        low, high = config['min_deg'][i], config['max_deg'][i]
        if not 0 <= low <= high <= 180:
            raise ValueError('Invalid absolute louver limits')
        if any(not low <= config[name][i] <= high for name in ('open_deg', 'idle_deg')):
            raise ValueError('Opening/idle angle outside configured limits')
    if type(config['valid_for_ms']) is not int or not 1 <= config['valid_for_ms'] <= 60000:
        raise ValueError('valid_for_ms must be an integer in [1, 60000]')
    calibration = config['servo_calibration']
    if not isinstance(calibration, dict) or set(calibration) != set(LOUVERS):
        raise ValueError('servo_calibration must contain L1..L6')
    channels = []
    for name, item in calibration.items():
        if item is None:
            if config['servo_calibration_verified']:
                raise ValueError('Verified calibration cannot contain null entries')
            continue
        if not isinstance(item, dict) or set(item) != {'pca_channel', 'points'}:
            raise ValueError('Calibration needs pca_channel and points')
        channel, points = item['pca_channel'], item['points']
        if type(channel) is not int or not 0 <= channel <= 15 or channel in channels:
            raise ValueError('PCA channels must be distinct integers in [0, 15]')
        channels.append(channel)
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError('At least two calibration points required')
        if any(not isinstance(p, dict) or set(p) != {'louver_deg', 'pulse_us'}
               or not number(p['louver_deg']) or not number(p['pulse_us'])
               or not 0 <= p['louver_deg'] <= 180 or not 0 < p['pulse_us'] < 20000 for p in points):
            raise ValueError('Invalid calibration point')
        angles = [p['louver_deg'] for p in points]
        pulses = [p['pulse_us'] for p in points]
        if any(b <= a for a, b in zip(angles, angles[1:])):
            raise ValueError('Calibration angles must strictly increase')
        if not (all(b > a for a, b in zip(pulses, pulses[1:])) or
                all(b < a for a, b in zip(pulses, pulses[1:]))):
            raise ValueError('Calibration pulses must be monotonic in either direction')
        i = LOUVERS.index(name)
        if angles[0] > config['min_deg'][i] or angles[-1] < config['max_deg'][i]:
            raise ValueError('Calibration points must cover configured louver limits')


class LouverCommandBuilder:
    def __init__(self, config, session_id=None):
        validate_config(config)
        self.config = copy.deepcopy(config)
        self.session_id = session_id or str(uuid.uuid4())
        self.sequence = 0
        self.config_sha256 = hashlib.sha256(
            json.dumps(config, sort_keys=True, allow_nan=False).encode()).hexdigest()

    def build(self, decision, source_mode='offline_replay', stop_reason=None):
        if source_mode not in ('offline_replay', 'live_camera'):
            raise ValueError('Unknown source mode')
        timestamp = decision.get('time_s')
        if not number(timestamp) or timestamp < 0:
            raise ValueError('Invalid observation time')
        sector = decision.get('selected_sector')
        center = decision.get('raw_center_px')
        valid_center = isinstance(center, (list, tuple)) and len(center) == 2 and all(number(x) for x in center)
        plan = decision.get('sector_plan')
        has_plan = (isinstance(plan, dict) and bool(plan) and set(plan) <= set(SECTORS)
                    and all(number(v) for v in plan.values()))
        if plan and not has_plan:
            raise ValueError('sector_plan must map S1..S6 to finite angles')
        tracking = stop_reason is None and decision.get('status') == 'tracking'
        usable = tracking and (has_plan or (sector in SECTORS and valid_center))
        angles = self.config['idle_deg'][:]
        active = []
        if usable and has_plan:
            # Multi-louver goal from zone policy v2, clipped to each louver's limits.
            for name, deg in sorted(plan.items()):
                index = LOUVERS.index(self.config['sector_to_louver'][name])
                angles[index] = max(self.config['min_deg'][index], min(self.config['max_deg'][index], deg))
                active.append(LOUVERS[index])
        elif usable:
            index = LOUVERS.index(self.config['sector_to_louver'][sector])
            angles[index] = self.config['open_deg'][index]
            active.append(LOUVERS[index])
        target = (self.config['sector_to_louver'][sector] if usable and sector in SECTORS
                  else active[0] if active else None)
        self.sequence += 1
        return {
            'schema_version': 1, 'session_id': self.session_id,
            'sequence': self.sequence, 'source_mode': source_mode,
            'source_frame_index': decision.get('frame_index'),
            'source_time_s': timestamp,
            'valid_for_ms': self.config['valid_for_ms'],
            'validity_basis': 'receiver_monotonic_time_from_receipt',
            'mode': 'target' if usable else 'idle',
            'reason': stop_reason or (decision.get('reason', 'tracking') if usable
                                      else 'no_current_confirmed_target'),
            'observation_status': decision.get('status'),
            'geometry': decision.get('geometry', 'unknown'),
            'selected_sector': sector, 'target_louver': target, 'active_louvers': active,
            'louver_order': list(LOUVERS), 'louver_deg': angles,
            'angle_reference': 'absolute_louver_opening_from_closed_deg',
            'direction_mapping_calibrated': self.config['direction_mapping_calibrated'],
            'servo_calibration_verified': self.config['servo_calibration_verified'],
            'config_sha256': self.config_sha256,
            'dry_run': True, 'actuation_permitted': False,
            'fan_stop_required': not usable,
        }


def load_builder(path=DEFAULT_CONFIG):
    return LouverCommandBuilder(json.loads(Path(path).read_text()))
