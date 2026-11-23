"""Objective-based airflow allocation: who benefits, and what changes their need.

Objectives are *layered*, not summed on one level (a hot stove must not out-bid
the person sitting next to it):

  1. constraints   avoid zones – sectors aimed at them are never opened
  2. beneficiaries people – the only thing scored directly
  3. modifiers     heat sources – raise/lower the *need* of nearby people
  4. surplus       passive loads – only use louvers people left unused (λ << 1)

  need(p)    = max(0, mode * (T_local(p) - T_set))      mode = +1 cool, -1 heat
  T_local(p) = T_room + Σ_h ΔT_h · exp(-dist(p, h) / r_h)
  U(s)       = Σ_p need(p)·reach(s→p) + λ Σ_passive ΔT_l·reach(s→l)   (s not avoided)

Positions are normalised image coordinates (x, y in [0, 1]). Distances and radii
use the geometry's range unit: diagonal fractions for ``ImagePolarGeometry`` or
metres on the floor for ``FloorHomographyGeometry``. Indirect aim for a person
under a heat source's influence targets the point between source and person, so
the jet intercepts the warm plume instead of hitting the person.

Config JSON (``--objectives``)::

    {"mode": "cool", "room_temp_c": 26, "setpoint_c": 24, "surplus_weight": 0.1,
     "heat_sources": [{"id": "stove", "x": 0.7, "y": 0.5, "delta_t": 8, "radius": 0.15,
                       "kind": "active"}],
     "avoid_zones": [{"id": "crib", "x": 0.3, "y": 0.2, "radius": 0.05}]}
"""
from dataclasses import dataclass
import json
import math
from pathlib import Path

N_SECTORS = 6
WIDTH = 360/N_SECTORS


def angular_distance(a, b):
    return abs((a-b+180) % 360-180)


def reach(sector, bearing):
    """1 inside the sector, linear fall-off to 0 at the neighbouring sector centre."""
    return max(0., 1-max(0., angular_distance(bearing, sector*WIDTH)-WIDTH/2)/(WIDTH/2))


@dataclass
class HeatSource:
    id: str
    x: float
    y: float
    delta_t: float          # surface/near-field excess over room temperature [K]
    radius: float           # influence decay length, geometry range units
    kind: str = 'active'    # active: keeps producing heat (stove); passive: stored heat (sunlit wall)

    def __post_init__(self):
        if self.kind not in ('active', 'passive') or self.radius <= 0 or not math.isfinite(self.delta_t):
            raise ValueError(f'Invalid heat source {self.id}')


@dataclass
class AvoidZone:
    id: str
    x: float
    y: float
    radius: float           # geometry range units


class ObjectiveModel:
    def __init__(self, *, mode='cool', room_temp_c=26., setpoint_c=24., heat_sources=(), avoid_zones=(),
                 surplus_weight=.1, intercept_fraction=.6, min_influence_k=.5):
        if mode not in ('cool', 'heat'):
            raise ValueError('mode must be cool or heat')
        if not 0 <= surplus_weight < 1 or not 0 < intercept_fraction < 1:
            raise ValueError('surplus_weight must be in [0, 1) and intercept_fraction in (0, 1)')
        self.mode, self.room, self.setpoint = mode, room_temp_c, setpoint_c
        self.heat_sources, self.avoid_zones = list(heat_sources), list(avoid_zones)
        self.surplus, self.intercept, self.min_influence = surplus_weight, intercept_fraction, min_influence_k

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        sources = [HeatSource(**h) for h in data.pop('heat_sources', [])]
        zones = [AvoidZone(**z) for z in data.pop('avoid_zones', [])]
        return cls(heat_sources=sources, avoid_zones=zones, **data)

    @classmethod
    def load(cls, path):
        return cls.from_dict(json.loads(Path(path).read_text()))

    def update_heat_sources(self, sources):
        self.heat_sources = list(sources)

    # -- geometry helpers -------------------------------------------------------------
    @staticmethod
    def to_px(item, size):
        return (item.x*size[0], item.y*size[1])

    @staticmethod
    def distance(geometry, a_px, b_px, size):
        if hasattr(geometry, 'floor'):
            return math.dist(geometry.floor(a_px, size), geometry.floor(b_px, size))
        return math.dist(a_px, b_px)/math.hypot(*size)

    # -- layer 1: constraints ---------------------------------------------------------
    def excluded_sectors(self, geometry, size):
        excluded = set()
        for zone in self.avoid_zones:
            bearing, rng = geometry.locate(self.to_px(zone, size), size)
            half = math.degrees(math.atan2(zone.radius, max(rng, 1e-6)))
            if rng <= zone.radius:
                return set(range(N_SECTORS))  # zone covers the unit itself
            excluded |= {s for s in range(N_SECTORS) if angular_distance(bearing, s*WIDTH) < WIDTH/2+half}
        return excluded

    # -- layer 2+3: need of a beneficiary ----------------------------------------------
    def local_temperature(self, geometry, point_px, size):
        contributions = []
        for source in self.heat_sources:
            d = self.distance(geometry, point_px, self.to_px(source, size), size)
            contributions.append((source.delta_t*math.exp(-d/source.radius), source))
        return self.room+sum(c for c, _ in contributions), contributions

    def need(self, geometry, point_px, size):
        t_local, contributions = self.local_temperature(geometry, point_px, size)
        sign = 1 if self.mode == 'cool' else -1
        dominant = max(contributions, key=lambda c: c[0], default=(0., None))
        return max(0., sign*(t_local-self.setpoint)), t_local, dominant

    def intercept_bearing(self, geometry, point_px, source, size):
        """Bearing of the point between a heat source and the person (closer to the person)."""
        sx, sy = self.to_px(source, size)
        target = (sx+self.intercept*(point_px[0]-sx), sy+self.intercept*(point_px[1]-sy))
        return geometry.locate(target, size)[0], geometry.locate((sx, sy), size)[0]

    # -- layer 4: surplus -------------------------------------------------------------
    def surplus_demands(self, geometry, size, excluded):
        if self.mode != 'cool' or not self.surplus:
            return {}
        out = {}
        for source in self.heat_sources:
            if source.kind != 'passive':
                continue  # cooling an active source's surface does not remove its heat
            bearing, _ = geometry.locate(self.to_px(source, size), size)
            for s in range(N_SECTORS):
                r = reach(s, bearing)
                if r > 0 and s not in excluded:
                    out[s] = out.get(s, 0.)+self.surplus*source.delta_t*r
        return out

    def describe(self):
        return dict(mode=self.mode, room_temp_c=self.room, setpoint_c=self.setpoint,
                    heat_sources=[vars(h) for h in self.heat_sources],
                    avoid_zones=[vars(z) for z in self.avoid_zones], surplus_weight=self.surplus)


def heat_sources_from_thermal(frame_c, *, min_excess_k=3., radius=.12, kind='active', fov_affine=None):
    """MLX90640 frame -> HeatSource list in normalised RGB coordinates.

    Assumes the thermal and RGB fields of view are aligned unless ``fov_affine``
    (normalised 2x3) is given. ``delta_t`` is peak minus the frame median.
    """
    import numpy as np
    from .thermal import hotspots
    median = float(np.nanmedian(frame_c))
    height, width = frame_c.shape
    sources = []
    for i, (tx, ty, peak) in enumerate(hotspots(frame_c, above_c=median+min_excess_k)):
        x, y = (tx+.5)/width, (ty+.5)/height
        if fov_affine:
            x, y = (fov_affine[0][0]*x+fov_affine[0][1]*y+fov_affine[0][2],
                    fov_affine[1][0]*x+fov_affine[1][1]*y+fov_affine[1][2])
        if 0 <= x <= 1 and 0 <= y <= 1:
            sources.append(HeatSource(f'thermal{i}', x, y, peak-median, radius, kind))
    return sources
