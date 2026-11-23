"""Discomfort index (DI/THI) and draught-exposure governor -> aiming strategy.

DI = 0.81*T + 0.01*RH*(0.99*T - 14.3) + 46.3   (Thom's index, KMA bands)

  DI <  68  comfortable     -> diffuse   (no need to aim at anyone)
  68 .. 75  slightly warm   -> indirect  (bend the flow beside occupants)
  75 .. 80  uncomfortable   -> direct with exposure limit (then indirect rest)
  DI >= 80  very hot        -> direct

Direct air on skin for a long time is itself uncomfortable (draught; ISO 7730 DR),
so ``ExposureGovernor`` limits continuous direct exposure per track and forces a
rest period aimed beside the person.
"""
from dataclasses import dataclass
import math


def discomfort_index(temp_c, rh_percent):
    if not (math.isfinite(temp_c) and math.isfinite(rh_percent)) or not 0 <= rh_percent <= 100:
        raise ValueError('Temperature must be finite and RH within [0, 100]')
    return .81*temp_c+.01*rh_percent*(.99*temp_c-14.3)+46.3


BANDS = ((68., 'comfortable', 'diffuse'), (75., 'slightly_warm', 'indirect'),
         (80., 'uncomfortable', 'direct_limited'), (math.inf, 'very_hot', 'direct'))


def comfort_band(di):
    for limit, label, strategy in BANDS:
        if di < limit:
            return label, strategy
    raise AssertionError('unreachable')


@dataclass
class ComfortState:
    temp_c: float
    rh_percent: float

    @property
    def di(self):
        return discomfort_index(self.temp_c, self.rh_percent)

    def as_dict(self):
        label, strategy = comfort_band(self.di)
        return dict(temp_c=self.temp_c, rh_percent=self.rh_percent, discomfort_index=round(self.di, 2),
                    band=label, recommended_strategy=strategy)


class ExposureGovernor:
    """Per-track duty cycle: at most ``max_direct_s`` direct, then ``rest_s`` indirect."""

    def __init__(self, max_direct_s=20., rest_s=10.):
        if max_direct_s <= 0 or rest_s < 0:
            raise ValueError('Invalid exposure limits')
        self.max_direct, self.rest = max_direct_s, rest_s
        self.state = {}  # track_id -> [phase, phase_started]

    def mode(self, track_id, timestamp):
        phase, started = self.state.setdefault(track_id, ['direct', timestamp])
        elapsed = timestamp-started
        if phase == 'direct' and elapsed >= self.max_direct:
            self.state[track_id] = ['rest', timestamp]
            return 'indirect'
        if phase == 'rest' and elapsed >= self.rest:
            self.state[track_id] = ['direct', timestamp]
            return 'direct'
        return 'direct' if phase == 'direct' else 'indirect'

    def forget(self, alive_ids):
        for key in [k for k in self.state if k not in alive_ids]:
            del self.state[key]
