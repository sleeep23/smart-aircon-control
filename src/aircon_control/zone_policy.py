"""Zone policy v2: multi-target, comfort-aware sector planning.

Input: confirmed/coasting ``tracking.Track`` objects. Output: a decision dict that
is backwards compatible with v1 (``selected_sector``, ``raw_center_px`` ...) plus
``sector_plan`` = {sector name: opening deg} that the command builder turns into a
multi-louver goal.

What v2 adds over ``core.SectorPolicy`` (see docs/algorithm-v2.md):

1. per-track hysteresis/confirm/hold latches (multi-person, no ID-swap flicker)
2. boundary blending: near a sector edge the neighbour opens too, so crossing the
   edge does not create an airflow gap while the latch is still confirming
3. throw control: louver opening follows target range (near -> steep, far -> shallow)
4. strategies: direct / indirect (aim at the free neighbour beside a person) /
   diffuse / auto (discomfort index + draught-exposure governor)
5. louver budget + fair time-sharing when more sectors are occupied than the fan
   can usefully feed (opening many outlets lowers each jet's velocity)
6. latency lead: aim at the position predicted ``lead_s`` ahead (moving targets only)
7. centre dead-zone becomes a diffuse pattern instead of "do nothing"
8. optional ``objectives.ObjectiveModel``: people weighted by thermal *need*
   (raised by nearby heat sources), avoid zones never opened, indirect aim that
   intercepts a heat plume, passive loads only on spare louvers
"""
import math

from .comfort import ComfortState, ExposureGovernor, comfort_band
from .geometry import ImagePolarGeometry

N_SECTORS = 6
WIDTH = 360/N_SECTORS
STRATEGIES = ('direct', 'indirect', 'diffuse', 'auto')


def sector_name(index):
    return None if index is None else f'S{index+1}'


def angular_distance(a, b):
    return abs((a-b+180) % 360-180)


class SectorLatch:
    """The v1 confirm/hold/hysteresis logic extracted for one track."""

    def __init__(self, confirm_s, hold_s, hysteresis_deg):
        self.confirm, self.hold, self.hysteresis = confirm_s, hold_s, hysteresis_deg
        self.selected = self.candidate = None
        self.candidate_since = self.switched_at = None

    def update(self, timestamp, bearing):
        observed = int((bearing+WIDTH/2)//WIDTH) % N_SECTORS
        sector = observed
        if self.selected is not None and angular_distance(bearing, self.selected*WIDTH) <= WIDTH/2+self.hysteresis:
            sector = self.selected
        if sector == self.selected:
            self.candidate = self.candidate_since = None
            return observed, False
        if self.candidate != sector:
            self.candidate, self.candidate_since = sector, timestamp
        confirmed = timestamp-self.candidate_since >= self.confirm-1e-9
        hold_ok = self.selected is None or timestamp-self.switched_at >= self.hold-1e-9
        if confirmed and hold_ok:
            self.selected, self.switched_at = sector, timestamp
            self.candidate = self.candidate_since = None
            return observed, True
        return observed, False


class ZonePolicyV2:
    def __init__(self, geometry=None, *, strategy='direct', confirm_s=.4, min_hold_s=1.,
                 hysteresis_deg=8., blend_deg=10., deadzone=.03, max_active_sectors=2,
                 share_period_s=4., open_deg=60., throw=None, indirect_offset_deg=WIDTH,
                 diffuse_deg=30., lead_s=0., lead_min_speed=.06, min_deg=0., max_deg=75., comfort=None,
                 exposure=None, objectives=None):
        if strategy not in STRATEGIES:
            raise ValueError(f'strategy must be one of {STRATEGIES}')
        if not 0 <= hysteresis_deg < WIDTH/2 or not 0 <= blend_deg < WIDTH/2:
            raise ValueError('hysteresis/blend must be below half a sector')
        if not 1 <= max_active_sectors <= N_SECTORS or share_period_s <= 0 or lead_s < 0:
            raise ValueError('Invalid allocation parameters')
        if throw is not None and not (throw['far'] > throw['near'] >= 0):
            raise ValueError('throw needs far > near >= 0')
        self.geometry = geometry or ImagePolarGeometry()
        self.strategy, self.confirm, self.hold, self.hysteresis = strategy, confirm_s, min_hold_s, hysteresis_deg
        self.blend, self.deadzone, self.max_active, self.share = blend_deg, deadzone, max_active_sectors, share_period_s
        self.open_deg, self.throw, self.indirect_offset = open_deg, throw, indirect_offset_deg
        self.diffuse_deg, self.lead, self.limits = diffuse_deg, lead_s, (min_deg, max_deg)
        self.lead_min_speed = lead_min_speed  # diagonal fractions per second
        self.comfort = comfort
        self.exposure = exposure or ExposureGovernor()
        self.objectives = objectives
        self.latches = {}
        self.indirect_side = {}  # track_id -> +1/-1, sticky to avoid left/right flapping
        self.active, self.active_since, self.last_served = (), None, {}
        self.previous_time = None

    # -- helpers -----------------------------------------------------------------
    def _clip(self, value):
        return max(self.limits[0], min(self.limits[1], value))

    def _throw_deg(self, range_value):
        if self.throw is None or range_value is None:
            return self.open_deg
        t = (range_value-self.throw['near'])/(self.throw['far']-self.throw['near'])
        t = max(0., min(1., t))
        return self._clip(self.throw['near_deg']+t*(self.throw['far_deg']-self.throw['near_deg']))

    def _global_strategy(self, comfort):
        if self.strategy != 'auto':
            return self.strategy, None
        state = comfort or self.comfort
        if state is None:
            return 'direct', None  # no sensor: behave like v1
        if isinstance(state, dict):
            state = ComfortState(state['temp_c'], state['rh_percent'])
        return comfort_band(state.di)[1], state.as_dict()

    # -- main step ---------------------------------------------------------------
    def step(self, timestamp, tracks, size, comfort=None):
        if not math.isfinite(timestamp) or (self.previous_time is not None and timestamp <= self.previous_time):
            raise ValueError('Timestamps must be finite and strictly increasing')
        self.previous_time = timestamp
        strategy, comfort_info = self._global_strategy(comfort)
        alive = {t.id for t in tracks}
        for store in (self.latches, self.indirect_side):
            for key in [k for k in store if k not in alive]:
                del store[key]
        self.exposure.forget(alive)

        located = []
        for track in tracks:
            # Lead only for clearly moving targets: jitter on a seated person must not be extrapolated.
            speed = math.hypot(*track.velocity)/math.hypot(*size)
            point = track.predict(timestamp+(self.lead if speed >= self.lead_min_speed else 0.))
            bearing, radius = self.geometry.locate(point, size)
            range_value = radius if self.geometry.range_unit != 'diagonal_fraction' or track.range_m is None else track.range_m
            latch = self.latches.setdefault(track.id, SectorLatch(self.confirm, self.hold, self.hysteresis))
            entry = dict(track=track, point=point, bearing=bearing, radius=radius, range=range_value,
                         observed=None, sector=None, switched=False, in_deadzone=radius < self.deadzone)
            if not entry['in_deadzone']:
                entry['observed'], entry['switched'] = latch.update(timestamp, bearing)
                entry['sector'] = latch.selected
            located.append(entry)
        occupied = {e['sector'] for e in located if e['sector'] is not None}
        objectives = self.objectives
        excluded = objectives.excluded_sectors(self.geometry, size) if objectives else set()

        demands = {}  # sector -> [weight, weighted_deg_sum]

        def demand(sector, weight, deg):
            if sector is None or sector in excluded or weight <= 0:
                return
            item = demands.setdefault(sector, [0., 0.])
            item[0] += weight
            item[1] += weight*deg

        diffuse_requested = strategy == 'diffuse' and bool(located)
        for e in located:
            track = e['track']
            weight = max(.05, track.score)*(.5 if track.state == 'coasting' else 1.)
            dominant = None
            if objectives:
                need, t_local, (influence, dominant) = objectives.need(self.geometry, e['point'], size)
                e.update(need=round(need, 3), t_local_c=round(t_local, 2),
                         dominant_source=dominant.id if dominant and influence >= objectives.min_influence else None)
                if influence < objectives.min_influence:
                    dominant = None
                weight *= need
                if need <= 0:
                    e['aim'] = 'no_thermal_need'
                    continue
            if e['in_deadzone']:
                e['aim'] = 'diffuse_deadzone'
                diffuse_requested = diffuse_requested or len(located) == 1
                continue
            if e['sector'] is None or strategy == 'diffuse':
                e['aim'] = 'confirming' if e['sector'] is None else 'diffuse'
                continue
            mode = strategy
            if strategy == 'direct_limited':
                mode = self.exposure.mode(track.id, timestamp)
            deg = self._throw_deg(e['range'])
            if mode != 'indirect' and e['sector'] in excluded:
                mode = 'indirect'  # own sector is an avoid zone: redirect beside it
                e['redirected_by_avoid_zone'] = True
            if mode == 'indirect':
                sector, kind = None, 'indirect'
                if dominant is not None and objectives.mode == 'cool':
                    sector, kind = self._intercept_sector(e, dominant, size, excluded), 'intercept'
                if sector is None:
                    sector, kind = self._indirect_sector(e, occupied, excluded), 'indirect'
                e['aim'] = kind if sector is not None else 'blocked_by_avoid_zone'
                demand(sector, weight, deg)
                e['aim_sector'] = sector_name(sector)
                continue
            e['aim'] = 'direct'
            e['aim_sector'] = sector_name(e['sector'])
            demand(e['sector'], weight, deg)
            offset = (e['bearing']-e['sector']*WIDTH+180) % 360-180
            if self.blend and abs(offset) >= WIDTH/2-self.blend:
                neighbour = (e['sector']+(1 if offset > 0 else -1)) % N_SECTORS
                demand(neighbour, .5*weight, deg)

        surplus_used = False
        # Surplus loads only in an occupied room: an empty room keeps the v1 idle/fan-stop behaviour.
        if objectives and located and len(demands) < self.max_active:
            extra = objectives.surplus_demands(self.geometry, size, excluded)
            for sector, value in sorted(extra.items(), key=lambda kv: -kv[1]):
                if sector not in demands and len(demands) < self.max_active:
                    demand(sector, value, self.open_deg)
                    surplus_used = True

        plan, reason, overflow = {}, None, False
        if demands:
            chosen, overflow = self._allocate(timestamp, demands)
            plan = {sector_name(s): round(self._clip(demands[s][1]/demands[s][0]), 2) for s in chosen}
            reason = ('time_shared_overflow' if overflow else
                      'surplus_only' if surplus_used and not any(e.get('aim_sector') for e in located) else 'sector_plan')
        elif diffuse_requested:
            plan = {sector_name(s): self._clip(self.diffuse_deg) for s in range(N_SECTORS)}
            reason = 'diffuse_pattern'
            self.active, self.active_since = (), None
        else:
            self.active, self.active_since = (), None

        decision = self._decision(timestamp, located, plan, reason, overflow, strategy, comfort_info)
        if objectives:
            if not plan and located and all(e.get('aim') == 'no_thermal_need' for e in located):
                decision['reason'] = 'no_thermal_need'
            decision['objective'] = dict(
                mode=objectives.mode, excluded_sectors=[sector_name(x) for x in sorted(excluded)],
                sector_scores={sector_name(k): round(v[0], 3) for k, v in sorted(demands.items())},
                surplus_used=surplus_used,
                heat_sources=[dict(id=h.id, x=h.x, y=h.y, delta_t=h.delta_t, kind=h.kind, radius=h.radius)
                              for h in objectives.heat_sources],
                avoid_zones=[dict(id=z.id, x=z.x, y=z.y, radius=z.radius) for z in objectives.avoid_zones])
        return decision

    def _intercept_sector(self, entry, source, size, excluded):
        """Aim between the heat source and the person; never at the person's own sector."""
        objectives = self.objectives
        bearing, source_bearing = objectives.intercept_bearing(self.geometry, entry['point'], source, size)
        sector = int((bearing+WIDTH/2)//WIDTH) % N_SECTORS
        if sector == entry['sector']:
            lean = (source_bearing-entry['sector']*WIDTH+180) % 360-180
            sector = (entry['sector']+(1 if lean >= 0 else -1)) % N_SECTORS
        return None if sector in excluded else sector

    def _indirect_sector(self, entry, occupied, excluded=frozenset()):
        """Neighbour sector beside the person, preferring one nobody stands in."""
        offset = (entry['bearing']-entry['sector']*WIDTH+180) % 360-180
        track_id = entry['track'].id
        near_side = self.indirect_side.get(track_id)
        if near_side is None or near_side*offset < -WIDTH/4:  # flip only on a clear lean
            near_side = 1 if offset >= 0 else -1
        steps = max(1, round(self.indirect_offset/WIDTH))
        for side in (near_side, -near_side):
            candidate = (entry['sector']+side*steps) % N_SECTORS
            if candidate not in occupied and candidate not in excluded:
                self.indirect_side[track_id] = side
                return candidate
        self.indirect_side[track_id] = near_side
        fallback = (entry['sector']+near_side*steps) % N_SECTORS
        return None if fallback in excluded else fallback

    def _allocate(self, timestamp, demands):
        ranked = sorted(demands, key=lambda s: (-demands[s][0], s))
        if len(ranked) <= self.max_active:
            self.active, self.active_since = tuple(sorted(ranked)), timestamp
            for s in ranked:
                self.last_served[s] = timestamp
            return self.active, False
        for s in demands:
            self.last_served.setdefault(s, timestamp)  # waiting clock starts at first demand
        for s in self.active:
            if s in demands:
                self.last_served[s] = timestamp
        still_valid = self.active and all(s in demands for s in self.active)
        if still_valid and timestamp-self.active_since < self.share:
            return self.active, True

        # Fair share: weight boosted by how long a sector has been waiting since last served.
        def score(s):
            waited = timestamp-self.last_served[s]
            return demands[s][0]*(1+waited/self.share)
        chosen = sorted(sorted(demands, key=lambda s: (-score(s), s))[:self.max_active])
        self.active, self.active_since = tuple(chosen), timestamp
        for s in chosen:
            self.last_served[s] = timestamp
        return self.active, True

    def _decision(self, timestamp, located, plan, reason, overflow, strategy, comfort_info):
        primary = max(located, key=lambda e: (e['sector'] is not None, e['track'].score), default=None)
        targets = []
        for e in located:
            info = e['track'].as_dict(timestamp)
            info.update(bearing_deg=round(e['bearing'], 2), range=e['range'], range_unit=self.geometry.range_unit,
                        observed_sector=sector_name(e['observed']), selected_sector=sector_name(e['sector']),
                        aim=e.get('aim'), aim_sector=e.get('aim_sector'), in_deadzone=e['in_deadzone'])
            for key in ('need', 't_local_c', 'dominant_source', 'redirected_by_avoid_zone'):
                if key in e:
                    info[key] = e[key]
            targets.append(info)
        if plan:
            status = 'tracking'
        elif located:
            status = 'center_deadzone' if all(e['in_deadzone'] for e in located) else 'waiting'
        else:
            status = 'target_lost'
        output = dict(time_s=timestamp, status=status, candidate_count=len(located),
                      raw_center_px=None, smoothed_center_px=None, bbox_xywh=None,
                      observed_sector=None, selected_sector=None, angle_deg=None, radius_px=None,
                      switched=any(e['switched'] for e in located),
                      reason=reason or ('confirming_candidate' if located else 'no_valid_observation'),
                      geometry=self.geometry.name, louver_deg=None, policy='zone_v2',
                      strategy=self.strategy, effective_strategy=strategy, comfort=comfort_info,
                      sector_plan=plan, active_sectors=sorted(plan), overflow=overflow, targets=targets)
        if primary is not None:
            track = primary['track']
            output.update(raw_center_px=list(track.center), smoothed_center_px=list(primary['point']),
                          bbox_xywh=list(track.bbox), observed_sector=sector_name(primary['observed']),
                          selected_sector=sector_name(primary['sector']), angle_deg=primary['bearing'],
                          radius_px=primary['radius'], detection_confidence=track.score)
        return output
