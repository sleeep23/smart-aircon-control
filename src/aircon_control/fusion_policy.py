"""Integrated 0/1/many/full-airflow policy; no hardware permissions are granted here."""
import math
import time

from .fusion import (FusionCalibration, TemperatureExtractor, ThermalBuffer, ThermalWorker, positive)
from .geometry import ImagePolarGeometry
from .tracking import MultiTargetTracker
from .zone_policy import SectorLatch, sector_name


class ThermalAllocationPolicy:
    def __init__(self, geometry=None, *, allocation_interval_s=30., min_airflow_s=30.,
                 wait_scale_s=60., temperature_equal_c=.2, confirm_s=.4, hold_s=1., hysteresis_deg=8.):
        self.interval = positive(allocation_interval_s, 'allocation_interval_s')
        self.minimum = positive(min_airflow_s, 'min_airflow_s')
        self.wait_scale = positive(wait_scale_s, 'wait_scale_s')
        self.equal = positive(temperature_equal_c, 'temperature_equal_c', zero=True)
        self.geometry = geometry or ImagePolarGeometry()
        self.confirm, self.hold, self.hysteresis = confirm_s, hold_s, hysteresis_deg
        self.latches, self.waits = {}, {}
        self.selected_ids, self.served_ids = set(), set()
        self.selected, self.since = (), {}
        self.previous_time = self.allocated_at = None
        self.mode = 'idle'
        self.airflow_enabled = True

    def step(self, timestamp, tracks, size, temperatures=None, input_error=None):
        if not math.isfinite(timestamp) or timestamp < 0 or (self.previous_time is not None and timestamp <= self.previous_time):
            raise ValueError('Policy timestamps must be finite and strictly increasing')
        tracks = [t for t in tracks if t.state in ('confirmed', 'coasting')]
        dt = 0. if self.previous_time is None else timestamp-self.previous_time
        self.previous_time = timestamp
        alive = {t.id for t in tracks}
        lost_selected = bool(self.selected_ids-alive)
        self.latches = {k: v for k, v in self.latches.items() if k in alive}
        self.waits = {k: v for k, v in self.waits.items() if k in alive}
        rows, actual, stable = [], {}, {}
        for track in tracks:
            self.waits[track.id] = 0. if track.id in self.served_ids else self.waits.get(track.id, 0.)+(dt if track.id in self.waits else 0.)
            # Occupancy uses the observed position, with no lead and no boundary-neighbour demands.
            bearing, radius = self.geometry.locate(track.center, size)
            sector = int((bearing+30)//60) % 6 if radius >= .03 else None
            latch = self.latches.setdefault(track.id, SectorLatch(self.confirm, self.hold, self.hysteresis))
            if sector is not None:
                latch.update(timestamp, bearing)
            actual[track.id], stable[track.id] = sector_name(sector), sector_name(latch.selected) if sector is not None else None
            row = track.as_dict(timestamp)
            row.update(observed_sector=actual[track.id], selected_sector=stable[track.id],
                       wait_s=self.waits[track.id], temperature_c=None, raw_temperature_c=None,
                       temperature_status='not_required', normalized_temperature=None, priority_score=None)
            if temperatures and track.id in temperatures:
                row.update(temperatures[track.id])
            rows.append(row)
        occupied = sorted({s for s in actual.values() if s is not None})
        count = len(tracks)
        mode = 'idle' if count == 0 else 'single' if count == 1 else 'diffuse' if len(occupied) >= 5 else 'thermal'
        changed_mode = mode != self.mode
        error = input_error
        if mode == 'thermal':
            if any(r['temperature_c'] is None for r in rows):
                error = error or 'temperature_unavailable'
            if any(stable[t.id] is None for t in tracks):
                error = error or 'sector_confirming_or_deadzone'
        elif mode == 'single':
            error = None  # a single target never requires thermal input or registration
        elif mode in ('idle', 'diffuse'):
            error = None
        scores, oldest = {}, {}
        valid = [r['temperature_c'] for r in rows if r['temperature_c'] is not None]
        low, high = (min(valid), max(valid)) if valid else (None, None)
        for row in rows:
            temp = row['temperature_c']
            if temp is not None:
                normalized = 0. if high-low <= self.equal else (temp-low)/(high-low)
                row['normalized_temperature'] = normalized
                row['priority_score'] = normalized+row['wait_s']/self.wait_scale
            s = row['selected_sector']
            if s is not None and row['priority_score'] is not None:
                scores[s] = scores.get(s, 0.)+row['priority_score']
                oldest[s] = max(oldest.get(s, 0.), row['wait_s'])
        ranked = sorted(scores, key=lambda s: (-scores[s], -oldest[s], s))
        previous = self.selected
        reason = 'no_confirmed_targets'
        if mode == 'idle' or error:
            self.selected, self.selected_ids, self.since = (), set(), {}
            self.allocated_at = None
            reason = 'allocation_blocked' if error else reason
        elif mode == 'diffuse':
            self.selected = tuple(f'S{i}' for i in range(1, 7))
            self.selected_ids = alive.copy()
            reason = 'five_or_six_occupied_sectors'
        elif mode == 'single':
            s = next(iter(stable.values()))
            self.selected = (s,) if s is not None else ()
            self.selected_ids = alive.copy() if self.selected else set()
            reason = 'single_target_direct' if self.selected else 'sector_confirming'
        else:
            # Follow selected identities after the same sector latch used by v2 has stabilised.
            following = {stable[k] for k in self.selected_ids & alive if stable[k] is not None}
            moved = following != set(self.selected) and bool(self.selected_ids & alive)
            if moved:
                self.selected = tuple(sorted(following, key=lambda s: (-scores.get(s, 0.), s))[:2])
                start = min(self.since.values(), default=timestamp)
                self.since = {s: self.since.get(s, start) for s in self.selected}
            vacancy = len(self.selected) < min(2, len(scores))
            due = self.allocated_at is None or timestamp-self.allocated_at >= self.interval-1e-9
            force = changed_mode or lost_selected or vacancy
            if due or force:
                locked = [] if changed_mode else [s for s in self.selected if s in scores and
                    ((lost_selected or vacancy) or timestamp-self.since.get(s, timestamp) < self.minimum-1e-9)]
                chosen = locked+[s for s in ranked if s not in locked][:2-len(locked)]
                self.selected = tuple(chosen)
                self.since = {s: self.since.get(s, timestamp) for s in chosen}
                self.allocated_at = timestamp
                reason = ('mode_changed' if changed_mode else 'selected_target_lost' if lost_selected else
                          'vacancy_refilled' if vacancy else 'periodic_priority_allocation')
            else:
                reason = 'following_selected_targets' if moved else 'holding_allocation'
            self.selected_ids = {k for k in alive if stable[k] in self.selected}
        self.mode = mode
        # A target only receives airflow while its actual sector is one of the commanded sectors.
        self.served_ids = {k for k in alive if actual[k] in self.selected} if self.airflow_enabled else set()
        for row in rows:
            # Report the exact wait/score snapshot used for this allocation separately
            # from the newly reset live waiting clock.
            row['allocation_wait_s'] = row['wait_s']
            row['receiving_airflow'] = row['track_id'] in self.served_ids
            if row['receiving_airflow']:
                self.waits[row['track_id']] = 0.
                row['wait_s'] = 0.
        plan = {s: 30. if mode == 'diffuse' else 60. for s in self.selected}
        output = dict(time_s=timestamp, status='tracking' if plan else 'blocked' if error else 'target_lost' if not tracks else 'waiting',
                      reason=reason, selected_sector=self.selected[0] if self.selected else None,
                      observed_sector=next(iter(actual.values()), None), raw_center_px=list(tracks[0].center) if tracks else None,
                      geometry=self.geometry.name, sector_plan=plan, active_sectors=list(self.selected),
                      policy='yolo26n_thermal_v3', candidate_count=count, person_count=count, targets=rows,
                      occupied_sectors=occupied, occupied_sector_count=len(occupied), integrated_mode=mode,
                      allocation_error=error, sector_scores=scores, sector_oldest_wait_s=oldest,
                      temperature_min_c=low, temperature_max_c=high, allocation_interval_s=self.interval,
                      min_airflow_s=self.minimum, wait_scale_s=self.wait_scale,
                      next_allocation_in_s=max(0., self.interval-(timestamp-self.allocated_at)) if self.allocated_at is not None else 0.,
                      switched=previous != self.selected)
        return output


class YoloThermalAlgorithm:
    uses_thermal_fusion = True

    def __init__(self, detector, *, policy=None, tracker=None, calibration=None, thermal_buffer=None,
                 sensor_max_skew_s=.25, thermal_max_age_s=1., body_roi=(0., 0., 1., 1.),
                 temperature_alpha=.35, temperature_percentile=75., temperature_min_pixels=2,
                 calibration_error=None):
        self.detector, self.policy = detector, policy or ThermalAllocationPolicy()
        self.tracker = tracker or MultiTargetTracker()
        self.buffer = thermal_buffer or ThermalBuffer()
        self.max_skew = positive(sensor_max_skew_s, 'sensor_max_skew_s', zero=True)
        self.max_age = positive(thermal_max_age_s, 'thermal_max_age_s')
        self.extractor = TemperatureExtractor(calibration, body_roi=body_roi, alpha=temperature_alpha,
                                              percentile=temperature_percentile, min_pixels=temperature_min_pixels)
        self.worker = None
        self.calibration_error = calibration_error
        self.last_sync = None
        self.metadata = dict(algorithm='yolo26n_thermal_v3', detector=getattr(detector, 'metadata', None),
                             fusion_calibration=calibration.as_dict() if calibration else None,
                             fusion_calibration_error=calibration_error,
                             sensor_max_skew_s=self.max_skew, thermal_max_age_s=self.max_age,
                             body_roi=list(body_roi), temperature_alpha=temperature_alpha,
                             temperature_percentile=temperature_percentile, temperature_min_pixels=temperature_min_pixels,
                             allocation_interval_s=self.policy.interval, min_airflow_s=self.policy.minimum,
                             wait_scale_s=self.policy.wait_scale, temperature_equal_c=self.policy.equal)

    def attach_thermal(self, factory):
        self.worker = ThermalWorker(factory, self.buffer)

    def start(self):
        if self.worker:
            self.worker.start()

    def close(self):
        if self.worker:
            self.worker.close()

    def control_error(self, now):
        if self.policy.mode != 'thermal':
            return None
        return self.buffer.health(now, self.max_age) or ('thermal_pair_stale' if self.last_sync is None or now-self.last_sync > self.max_age else None)

    def set_output_active(self, active):
        self.policy.airflow_enabled = active
        if not active:
            self.policy.served_ids.clear()

    def process(self, frame):
        size = (frame.image.shape[1], frame.image.shape[0])
        detections = self.detector.detect(frame.image)
        # Reject temperature identity assignment near equally plausible RGB matches.
        # Tracker lifetime/confirmation remains unchanged for every existing mode.
        previous = [t for t in self.tracker.tracks if t.state != 'tentative']
        uncertain = set()
        margin = .01*math.hypot(*size)
        distances = {(t.id, i): math.dist(t.predict(frame.time_s), d.center) for t in previous for i, d in enumerate(detections)}
        for track in previous:
            candidates = sorted(distances[track.id, i] for i in range(len(detections))
                                if distances[track.id, i] <= self.tracker.jump*math.hypot(*size))
            if len(candidates) >= 2 and candidates[1]-candidates[0] <= margin:
                uncertain.add(track.id)
        for i in range(len(detections)):
            candidates = sorted((distances[t.id, i], t.id) for t in previous
                                if distances[t.id, i] <= self.tracker.jump*math.hypot(*size))
            if len(candidates) >= 2 and candidates[1][0]-candidates[0][0] <= margin:
                uncertain.update((candidates[0][1], candidates[1][1]))
        tracks = self.tracker.step(frame.time_s, detections, size)
        for track in tracks:
            track.extra['fusion_association_uncertain'] = track.id in uncertain
        temperatures, error, skew = None, None, None
        captured = frame.captured_at_s
        if captured is None:
            error = 'rgb_capture_timestamp_missing'
        else:
            thermal, error = self.buffer.match(captured, now=time.monotonic(), max_skew_s=self.max_skew, max_age_s=self.max_age)
            if thermal is not None:
                temperatures = self.extractor.extract(tracks, size, thermal)
                skew = thermal.captured_at_s-captured
                self.last_sync = min(captured, thermal.captured_at_s)
        if temperatures is None:
            temperatures = self.extractor._invalid({t.id: dict(temperature_c=None, raw_temperature_c=None) for t in tracks}, error or 'thermal_unavailable')
        if self.calibration_error:
            error = self.calibration_error
        result = self.policy.step(frame.time_s, tracks, size, temperatures, error)
        result.update(frame_index=frame.index, detector='yolo26n_thermal_v3', raw_detection_count=len(detections),
                      thermal_sync=dict(status='paired' if skew is not None else 'unavailable', error=error, skew_s=skew,
                                        max_skew_s=self.max_skew, max_age_s=self.max_age))
        return result


def build_fusion_algorithm(*, origin=(.5, .5), offset_deg=0., weights=None, class_names=('coke_cap',),
                           confidence=.25, imgsz=960, device='cpu', floor_calibration=None,
                           fusion_calibration=None, allocation_interval_s=30., min_airflow_s=30., wait_scale_s=60.,
                           temperature_equal_c=.2, **kwargs):
    from .algorithms import DEFAULT_WEIGHTS
    from .geometry import FloorHomographyGeometry
    from .multi_algorithm import YoloDetector
    geometry = FloorHomographyGeometry.load(floor_calibration) if floor_calibration else ImagePolarGeometry(origin, offset_deg)
    policy = ThermalAllocationPolicy(geometry, allocation_interval_s=allocation_interval_s, min_airflow_s=min_airflow_s,
                                     wait_scale_s=wait_scale_s, temperature_equal_c=temperature_equal_c)
    calibration, calibration_error = None, None
    if fusion_calibration:
        try:
            calibration = FusionCalibration.load(fusion_calibration)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            calibration_error = f'fusion_calibration_invalid: {exc}'
    detector = YoloDetector(weights or DEFAULT_WEIGHTS, class_names=class_names, confidence=confidence, imgsz=imgsz, device=device)
    return YoloThermalAlgorithm(detector, policy=policy, calibration=calibration, calibration_error=calibration_error, **kwargs)
