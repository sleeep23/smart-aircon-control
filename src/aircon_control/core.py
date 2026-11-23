"""Shared image-sector policy and legacy colour detector; no actuator output."""
from dataclasses import dataclass
import math

import cv2
import numpy as np


@dataclass
class Detection:
    center: tuple[float, float]
    bbox: tuple[float, float, float, float]
    area: float
    score: float  # Detector-specific ranking score, not a calibrated probability.


class RedCapDetector:
    def __init__(self, min_area_fraction=0.0002, max_area_fraction=0.03):
        self.min_area_fraction = min_area_fraction
        self.max_area_fraction = max_area_fraction

    def detect(self, frame):
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (0, 90, 65), (12, 255, 255))
        mask |= cv2.inRange(hsv, (168, 90, 65), (179, 255, 255))
        kernel = np.ones((3, 3), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        image_area = frame.shape[0] * frame.shape[1]
        candidates = []
        for contour in contours:
            area = cv2.contourArea(contour)
            if not self.min_area_fraction <= area/image_area <= self.max_area_fraction:
                continue
            x, y, w, h = cv2.boundingRect(contour)
            # Reject cut-off objects: their centre is not reliable.
            if x <= 1 or y <= 1 or x+w >= frame.shape[1]-1 or y+h >= frame.shape[0]-1:
                continue
            aspect = w/h
            perimeter = cv2.arcLength(contour, True)
            circularity = 4*math.pi*area/max(perimeter*perimeter, 1)
            solidity = area/max(cv2.contourArea(cv2.convexHull(contour)), 1)
            if not 0.55 <= aspect <= 1.8 or circularity < 0.35 or solidity < 0.65:
                continue
            m = cv2.moments(contour)
            if not m['m00']:
                continue
            center = (m['m10']/m['m00'], m['m01']/m['m00'])
            score = min(1., circularity)*solidity*min(aspect, 1/aspect)
            candidates.append(Detection(center, (x, y, w, h), area, score))
        return sorted(candidates, key=lambda d: d.score, reverse=True)


class SectorPolicy:
    """S1 is image-right, increasing counterclockwise; virtual image geometry."""
    def __init__(self, origin=(0.5, 0.5), offset_deg=0., confirm_s=0.4,
                 min_hold_s=1., lost_s=0.5, tau_s=0.2,
                 hysteresis_deg=8., max_jump_fraction=0.2):
        values = [*origin, offset_deg, confirm_s, min_hold_s, lost_s, tau_s,
                  hysteresis_deg, max_jump_fraction]
        if not all(math.isfinite(v) for v in values):
            raise ValueError('Policy parameters must be finite')
        if not all(0 <= v <= 1 for v in origin):
            raise ValueError('Origin must be normalized to [0, 1]')
        if min(confirm_s, min_hold_s, lost_s, tau_s) < 0:
            raise ValueError('Time parameters must be nonnegative')
        if not 0 <= hysteresis_deg < 30 or max_jump_fraction <= 0:
            raise ValueError('Invalid angular/jump gate')
        self.origin, self.offset = origin, offset_deg
        self.confirm, self.hold, self.lost = confirm_s, min_hold_s, lost_s
        self.tau, self.hysteresis, self.jump = tau_s, hysteresis_deg, max_jump_fraction
        self.selected = self.candidate = None
        self.candidate_since = self.switched_at = self.last_seen = None
        self.previous_time = self.smooth = self.raw = None

    def step(self, timestamp, detections, size):
        if not math.isfinite(timestamp) or (self.previous_time is not None and timestamp <= self.previous_time):
            raise ValueError('Timestamps must be finite and strictly increasing')
        width, height = size
        if width <= 0 or height <= 0:
            raise ValueError('Invalid image size')
        diagonal = math.hypot(width, height)
        dt = timestamp-self.previous_time if self.previous_time is not None else 0
        self.previous_time = timestamp
        if self.last_seen is not None and timestamp-self.last_seen > self.lost:
            self.selected = self.candidate = self.smooth = self.raw = None
            self.candidate_since = None
        chosen = None
        if detections:
            if self.raw is None:
                chosen = detections[0]
            else:
                nearest = min(detections, key=lambda d: math.dist(d.center, self.raw))
                if math.dist(nearest.center, self.raw)/diagonal <= self.jump:
                    chosen = nearest
        output = dict(time_s=timestamp, status='waiting', candidate_count=len(detections),
                      raw_center_px=None, smoothed_center_px=None, bbox_xywh=None,
                      observed_sector=None, selected_sector=None, angle_deg=None,
                      radius_px=None, switched=False, reason='no_valid_observation',
                      geometry='virtual_image_sectors', louver_deg=None)
        if chosen is None:
            self.candidate = self.candidate_since = None
            if self.last_seen is None or timestamp-self.last_seen > self.lost:
                output.update(status='target_lost', reason='observation_timeout')
            output['selected_sector'] = self._name(self.selected)
            return output
        self.last_seen = timestamp
        self.raw = chosen.center
        alpha = 1-math.exp(-dt/self.tau) if self.tau else 1
        self.smooth = chosen.center if self.smooth is None else tuple(
            old+alpha*(new-old) for old, new in zip(self.smooth, chosen.center))
        # Raw position drives sector decisions; EMA is only an aim-point output.
        dx = chosen.center[0]-self.origin[0]*width
        dy = self.origin[1]*height-chosen.center[1]
        radius = math.hypot(dx, dy)
        angle = (math.degrees(math.atan2(dy, dx))-self.offset) % 360
        sector = int((angle+30)//60) % 6
        output.update(status='tracking', raw_center_px=list(chosen.center),
                      smoothed_center_px=list(self.smooth), bbox_xywh=list(chosen.bbox),
                      heuristic_score=chosen.score, angle_deg=angle, radius_px=radius)
        if radius < 0.03*diagonal:
            self.candidate = self.candidate_since = None
            output.update(status='center_deadzone', reason='direction_undefined_near_origin',
                          selected_sector=self._name(self.selected))
            return output
        output['observed_sector'] = self._name(sector)
        if self.selected is not None:
            difference = abs((angle-self.selected*60+180) % 360-180)
            if difference <= 30+self.hysteresis:
                sector = self.selected
        if sector == self.selected:
            self.candidate = self.candidate_since = None
            output['reason'] = 'sector_held'
        else:
            if self.candidate != sector:
                self.candidate, self.candidate_since = sector, timestamp
            confirmed = timestamp-self.candidate_since >= self.confirm-1e-9
            hold_ok = self.selected is None or timestamp-self.switched_at >= self.hold-1e-9
            output['reason'] = 'confirming_candidate'
            if confirmed and hold_ok:
                self.selected, self.switched_at = sector, timestamp
                self.candidate = self.candidate_since = None
                output.update(switched=True, reason='candidate_confirmed')
        output['selected_sector'] = self._name(self.selected)
        return output

    @staticmethod
    def _name(sector):
        return None if sector is None else f'S{sector+1}'
