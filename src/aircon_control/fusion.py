"""RGB -> native thermal registration and bounded, monotonic-time frame pairing.

This calibration is a plane registration, separate from image -> floor geometry.
No resized/colourised thermal preview is used for temperature measurement.
"""
from collections import deque
import json
import math
from pathlib import Path
import threading
import time

import cv2
import numpy as np


def positive(value, name, *, zero=False):
    if not math.isfinite(value) or (value < 0 if zero else value <= 0):
        raise ValueError(f'{name} must be finite and {">= 0" if zero else "> 0"}')
    return value


class FusionCalibration:
    kind = 'rgb_thermal_homography'

    def __init__(self, rgb_points, thermal_points, rgb_size, thermal_size, *, max_error_px=2.):
        self.rgb_size = self._size(rgb_size)
        self.thermal_size = self._size(thermal_size)
        positive(max_error_px, 'max_error_px')
        self.max_error_px = max_error_px
        src = self._points(rgb_points, self.rgb_size)
        dst = self._points(thermal_points, self.thermal_size)
        if len(src) != len(dst) or len(src) < 4:
            raise ValueError('At least four matching point pairs are required')
        for points, size in ((src, self.rgb_size), (dst, self.thermal_size)):
            hull = cv2.convexHull(points.astype('float32'))
            if cv2.contourArea(hull) < .01*size[0]*size[1]:
                raise ValueError('Spread points over the measurement area; duplicated/collinear/narrow points are invalid')
            if len(np.unique(points, axis=0)) != len(points):
                raise ValueError('Duplicate calibration points')
        matrix, _ = cv2.findHomography(src, dst, method=0)
        if matrix is None or not np.isfinite(matrix).all() or np.linalg.matrix_rank(matrix) < 3:
            raise ValueError('Degenerate point placement; choose a wider non-collinear layout')
        self.matrix = matrix / matrix[2, 2] if abs(matrix[2, 2]) > 1e-12 else matrix
        self.rgb_points, self.thermal_points = src, dst
        self.hull = cv2.convexHull(src.astype('float32'))
        mapped = self.transform(src)
        self.errors = np.linalg.norm(mapped-dst, axis=1)
        self.rms_error_px = float(np.sqrt(np.mean(self.errors**2)))
        if float(self.errors.max()) > max_error_px:
            raise ValueError(f'Reprojection error {self.errors.max():.2f} thermal pixels exceeds {max_error_px}; correct the point pairs')

    @staticmethod
    def _size(value):
        if not isinstance(value, (list, tuple)) or len(value) != 2 or any(type(v) is not int or v < 2 for v in value):
            raise ValueError('Image size must be [width, height] in native pixels')
        return tuple(value)

    @staticmethod
    def _points(value, size):
        points = np.asarray(value, dtype='float64')
        if points.ndim != 2 or points.shape[1] != 2 or not np.isfinite(points).all():
            raise ValueError('Points must be finite [x, y] pairs')
        if ((points < 0).any() or (points[:, 0] >= size[0]).any() or (points[:, 1] >= size[1]).any()):
            raise ValueError('Point outside native image resolution')
        return points

    def transform(self, points):
        source = np.asarray(points, dtype='float64')
        homogeneous = np.c_[source, np.ones(len(source))] @ self.matrix.T
        if ((np.abs(homogeneous[:, 2]) < 1e-9).any() or
                ((homogeneous[:, 2] < 0).any() and (homogeneous[:, 2] > 0).any())):
            raise ValueError('Registration maps a point to infinity')
        return homogeneous[:, :2]/homogeneous[:, 2:]

    def as_dict(self):
        return dict(schema_version=1, kind=self.kind, rgb_size=list(self.rgb_size),
                    thermal_size=list(self.thermal_size), rgb_points=self.rgb_points.tolist(),
                    thermal_points=self.thermal_points.tolist(), matrix=self.matrix.tolist(),
                    rms_error_px=self.rms_error_px, errors_px=self.errors.tolist(), max_error_px=self.max_error_px)

    def save(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(self.as_dict(), indent=2, allow_nan=False)+'\n', encoding='utf-8')

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if data.get('schema_version') != 1 or data.get('kind') != cls.kind:
            raise ValueError('Expected RGB/thermal calibration, not floor calibration')
        result = cls(data['rgb_points'], data['thermal_points'], data['rgb_size'], data['thermal_size'],
                     max_error_px=data.get('max_error_px', 2.))
        supplied = np.asarray(data['matrix'], dtype='float64')
        if supplied.shape != (3, 3) or not np.allclose(supplied, result.matrix, atol=1e-6):
            raise ValueError('Saved matrix disagrees with calibration points')
        return result


class ThermalBuffer:
    """Frames use a common host monotonic clock, never independent source-relative clocks."""
    def __init__(self, capacity=64):
        self.frames = deque(maxlen=capacity)
        self.condition = threading.Condition()
        self.status, self.error = 'missing', 'Thermal input not configured'

    def add(self, frame):
        stamp = frame.captured_at_s
        if stamp is None or not math.isfinite(stamp):
            raise ValueError('Thermal frames need a monotonic capture timestamp')
        with self.condition:
            if self.frames and stamp <= self.frames[-1].captured_at_s:
                raise ValueError('Thermal timestamps must increase')
            self.frames.append(frame)
            self.status, self.error = 'running', None
            self.condition.notify_all()

    def fail(self, status, error):
        with self.condition:
            self.status, self.error = status, error
            self.condition.notify_all()

    def match(self, timestamp, *, now, max_skew_s, max_age_s):
        with self.condition:
            if self.status != 'running' or not self.frames:
                return None, self.error or self.status
            candidates = [f for f in self.frames if 0 <= now-f.captured_at_s <= max_age_s]
            if not candidates:
                return None, 'thermal_stale'
            frame = min(candidates, key=lambda f: abs(f.captured_at_s-timestamp))
            if abs(frame.captured_at_s-timestamp) > max_skew_s:
                return None, 'thermal_rgb_time_mismatch'
            return frame, None

    def health(self, now, max_age_s):
        with self.condition:
            if self.status != 'running' or not self.frames:
                return self.error or self.status
            return 'thermal_stale' if now-self.frames[-1].captured_at_s > max_age_s else None


class ThermalWorker:
    def __init__(self, factory, buffer):
        self.factory, self.buffer = factory, buffer
        self.stop = threading.Event()
        self.source = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.buffer.fail('starting', 'Waiting for thermal input')
        self.thread.start()

    def _run(self):
        try:
            self.source = self.factory()
            for frame in self.source:
                if self.stop.is_set():
                    break
                if frame.captured_at_s is None:
                    frame.captured_at_s = time.monotonic()
                self.buffer.add(frame)
            self.buffer.fail('ended', 'Thermal input ended')
        except Exception as exc:
            self.buffer.fail('error', str(exc))
        finally:
            if self.source is not None:
                self.source.close()

    def close(self):
        self.stop.set()
        if self.source is not None:
            self.source.close()  # unblock a serial read
        if self.thread.is_alive():
            self.thread.join(timeout=3)


class TemperatureExtractor:
    def __init__(self, calibration=None, *, body_roi=(0., 0., 1., 1.), alpha=.35,
                 percentile=75., min_pixels=2, valid_c=(-40., 300.)):
        if len(body_roi) != 4 or not all(math.isfinite(v) for v in body_roi) or min(body_roi[2:]) <= 0:
            raise ValueError('body ROI must be relative bbox x,y,width,height with positive width/height')
        if not 0 < alpha <= 1 or not 0 <= percentile <= 100 or min_pixels < 1:
            raise ValueError('Invalid temperature smoothing/percentile/pixel limit')
        if not all(math.isfinite(v) for v in valid_c) or valid_c[0] >= valid_c[1]:
            raise ValueError('Invalid valid temperature range')
        self.calibration, self.roi = calibration, tuple(body_roi)
        self.alpha, self.percentile, self.min_pixels, self.valid_c = alpha, percentile, min_pixels, valid_c
        self.smoothed = {}

    def extract(self, tracks, rgb_size, thermal_frame):
        rows, masks = {}, {}
        alive = {t.id for t in tracks}
        self.smoothed = {k: v for k, v in self.smoothed.items() if k in alive}
        for track in tracks:
            rows[track.id] = dict(temperature_c=None, raw_temperature_c=None, temperature_status='unavailable')
        cal = self.calibration
        if cal is None:
            return self._invalid(rows, 'fusion_calibration_missing')
        temp = np.asarray(thermal_frame.image)
        if tuple(rgb_size) != cal.rgb_size or temp.shape != (cal.thermal_size[1], cal.thermal_size[0]):
            return self._invalid(rows, 'calibration_resolution_mismatch')
        for track in tracks:
            try:
                if track.state != 'confirmed':
                    raise ValueError('track_coasting_temperature_unavailable')
                if track.extra.get('fusion_association_uncertain'):
                    raise ValueError('rgb_track_association_uncertain')
                x, y, w, h = track.bbox
                rx, ry, rw, rh = self.roi
                x, y, w, h = x+rx*w, y+ry*h, w*rw, h*rh
                corners = np.array([(x, y), (x+w, y), (x+w, y+h), (x, y+h)])
                if any(cv2.pointPolygonTest(cal.hull, (float(p[0]), float(p[1])), False) < 0 for p in corners):
                    raise ValueError('measurement_outside_calibrated_area')
                mapped = cal.transform(corners)
                if ((mapped < 0).any() or (mapped[:, 0] >= temp.shape[1]).any() or (mapped[:, 1] >= temp.shape[0]).any()):
                    raise ValueError('measurement_outside_thermal_frame')
                mask = np.zeros(temp.shape, dtype='uint8')
                cv2.fillConvexPoly(mask, np.round(mapped).astype('int32'), 1)
                if int(mask.sum()) < self.min_pixels:
                    raise ValueError('measurement_too_small')
                masks[track.id] = mask.astype(bool)
            except ValueError as exc:
                rows[track.id]['temperature_status'] = str(exc)
        ambiguous = set()
        ids = list(masks)
        for i, key in enumerate(ids):
            for other in ids[i+1:]:
                if np.any(masks[key] & masks[other]):
                    ambiguous.update((key, other))
        for key, mask in masks.items():
            if key in ambiguous:
                rows[key]['temperature_status'] = 'overlapping_measurement_regions'
                continue
            samples = temp[mask]
            if not np.isfinite(samples).all() or np.any(samples <= self.valid_c[0]) or np.any(samples >= self.valid_c[1]):
                rows[key]['temperature_status'] = 'invalid_temperature_pixels'
                continue
            raw = float(np.percentile(samples, self.percentile))
            old = self.smoothed.get(key)
            stamp = thermal_frame.captured_at_s
            value = raw if old is None else old[1] if old[0] == stamp else self.alpha*raw+(1-self.alpha)*old[1]
            self.smoothed[key] = (stamp, value)
            rows[key].update(temperature_c=value, raw_temperature_c=raw, temperature_status='measured',
                             thermal_time_s=stamp, thermal_pixels=int(mask.sum()))
        for key, row in rows.items():
            if row['temperature_c'] is None:
                self.smoothed.pop(key, None)
        return rows

    def _invalid(self, rows, reason):
        self.smoothed.clear()
        for row in rows.values():
            row['temperature_status'] = reason
        return rows
