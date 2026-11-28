"""Detector -> multi-target tracker -> (optional range) -> zone policy v2.

Algorithm specs registered in ``algorithms.load_algorithm``:

* ``yolo26n_v2``  – fine-tuned YOLO (coke_cap by default, any class list allowed)
* ``red_cap_v2``  – legacy HSV detector, no ML dependency (handy for laptops/CI)
* ``thermal_v2``  – thermal camera only (privacy mode): people and heat sources by temperature

Every decision carries ``latency`` (per-stage ms) and ``roi`` so the dashboard and
offline reports can show where time goes.
"""
import hashlib
import json
import math
from pathlib import Path
import time

from .core import Detection
from .latency import LatencyStats, RoiPlanner, StageTimer
from .tracking import MultiTargetTracker
from .zone_policy import ZonePolicyV2


class YoloDetector:
    """Accepts .pt or exported formats (.onnx, *_ncnn_model/, .engine, *_openvino_model/)."""

    def __init__(self, weights, *, class_names=('coke_cap',), confidence=.25, imgsz=640,
                 device='cpu', half=False):
        self.weights = Path(weights).resolve()
        if not self.weights.exists():
            raise ValueError(f'Weights not found: {self.weights}')
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise ValueError('Install YOLO dependencies with: python -m pip install -e ".[yolo]"') from exc
        if type(imgsz) is not int or imgsz < 32 or imgsz % 32:
            raise ValueError('imgsz must be a positive multiple of 32')
        if not 0 < confidence <= 1:
            raise ValueError('confidence must be in (0, 1]')
        self.model = YOLO(str(self.weights), task='detect')
        names = self.model.names or {}
        self.class_ids = [k for k, v in names.items() if v in class_names]
        if names and len(self.class_ids) != len(class_names):
            raise ValueError(f'Model classes {names} do not contain all of {list(class_names)}')
        self.confidence, self.imgsz, self.device, self.half = confidence, imgsz, device, half
        self.class_names = tuple(class_names)
        digest = hashlib.sha256()
        if self.weights.is_file():
            with self.weights.open('rb') as file:
                for chunk in iter(lambda: file.read(1 << 20), b''):
                    digest.update(chunk)
        self.metadata = dict(weights=str(self.weights), weights_sha256=digest.hexdigest() if self.weights.is_file() else None,
                             class_names=list(class_names), confidence=confidence, imgsz=imgsz, device=device, half=half)

    def detect(self, image, imgsz=None):
        options = dict(half=True) if self.half else {}
        results = self.model.predict(source=image, conf=self.confidence, imgsz=imgsz or self.imgsz,
                                     device=self.device, classes=self.class_ids or None, verbose=False, **options)
        height, width = image.shape[:2]
        detections = []
        boxes = results[0].boxes
        if boxes is None:
            return detections
        for box, score in zip(boxes.xyxy.cpu().tolist(), boxes.conf.cpu().tolist()):
            if not all(math.isfinite(v) for v in (*box, score)):
                continue
            x1, y1, x2, y2 = box
            x1, x2 = max(0., min(float(width), x1)), max(0., min(float(width), x2))
            y1, y2 = max(0., min(float(height), y1)), max(0., min(float(height), y2))
            if x2 > x1 and y2 > y1:
                detections.append(Detection(((x1+x2)/2, (y1+y2)/2), (x1, y1, x2-x1, y2-y1), (x2-x1)*(y2-y1), score))
        return sorted(detections, key=lambda d: d.score, reverse=True)


class HsvDetector:
    def __init__(self):
        from .core import RedCapDetector
        self.inner = RedCapDetector()
        self.metadata = dict(detector='red_cap_hsv')

    def detect(self, image, imgsz=None):
        return self.inner.detect(image)


class FisheyeUnwarpDetector:
    """Overhead fisheye -> panorama (x = azimuth, up = outward) -> detector -> back to fisheye.

    Pre-trained person detectors expect upright people; in an overhead fisheye they
    lie radially (head outward). Polar unwarping stands them up. Azimuth is exact,
    which is all the sector policy needs; the box is re-centred on the fisheye.
    """

    def __init__(self, inner, *, angle_px=2048, radius_fraction=.5, wrap=.08, imgsz=1024):
        self.inner, self.angle_px, self.radius_fraction, self.wrap = inner, angle_px, radius_fraction, wrap
        self.imgsz = imgsz
        self.metadata = dict(detector='fisheye_unwarp', inner=getattr(inner, 'metadata', None),
                             angle_px=angle_px, imgsz=imgsz)

    def detect(self, image, imgsz=None):
        import cv2
        import numpy as np
        height, width = image.shape[:2]
        cx, cy = width/2, height/2
        max_r = min(width, height)*self.radius_fraction
        radial_px = int(max_r)
        polar = cv2.warpPolar(image, (radial_px, self.angle_px), (cx, cy), max_r, cv2.WARP_POLAR_LINEAR)
        pano = cv2.rotate(polar, cv2.ROTATE_90_COUNTERCLOCKWISE)  # rows: outer radius at top; cols: angle
        pad = int(self.angle_px*self.wrap)
        pano = np.hstack([pano[:, -pad:], pano, pano[:, :pad]])  # avoid cutting people at 0/360 deg
        found = []
        for det in self.inner.detect(pano, imgsz or self.imgsz):
            xp, yp = det.center
            angle = ((xp-pad)/self.angle_px)*2*math.pi
            radius = radial_px-1-yp
            if radius <= 0:
                continue
            x, y = cx+radius*math.cos(angle), cy+radius*math.sin(angle)
            # Box side ~ apparent person length along the radius.
            side = max(8., min(det.bbox[3], det.bbox[2]*1.))
            found.append((angle, Detection((x, y), (x-side/2, y-side/2, side, side), side*side, det.score)))
        # Wrap padding duplicates people near 0/360 deg: keep the best of near-identical azimuths.
        found.sort(key=lambda item: -item[1].score)
        kept = []
        for angle, det in found:
            if all(math.dist(det.center, k.center) > .5*max(det.bbox[2], 20) for k in kept):
                kept.append(det)
        return kept


class ThermalPersonDetector:
    """Thermal-only sensing: no RGB pixels, so no faces (privacy mode).

    Input is a degC frame (MLX90640 32x24, usually upsampled by the source). Warm
    blobs are split by peak temperature:

    * person       ``person_c[0] <= peak < person_c[1]`` (clothed body surface ~28-36 degC)
    * heat source  ``peak >= hot_above_c`` (stove, heater, kettle)

    Blobs between the two bands are ignored instead of guessed, and so is the warm
    ring around anything hotter than a person (a person touching a stove is lost
    rather than a stove being taken for a person). People are returned
    as detections for the tracker; heat sources are exposed through
    ``heat_sources()`` and become objective modifiers every frame.
    """

    def __init__(self, *, person_c=(28., 38.), hot_above_c=45., min_excess_k=2.5, min_area_fraction=.004,
                 heat_radius=.12):
        if not person_c[0] < person_c[1] <= hot_above_c:
            raise ValueError('Expected person_c low < high <= hot_above_c')
        self.person_c, self.hot_above, self.min_excess = tuple(person_c), hot_above_c, min_excess_k
        self.min_area_fraction, self.heat_radius = min_area_fraction, heat_radius
        self.last_heat = []
        self.metadata = dict(detector='thermal_person', person_c=list(person_c), hot_above_c=hot_above_c,
                             min_excess_k=min_excess_k)

    def detect(self, image, imgsz=None):
        import cv2
        import numpy as np
        from .objectives import HeatSource
        if image.ndim != 2:
            raise ValueError('thermal_v2 expects a 2-D degC frame (use a thermal source)')
        frame = np.nan_to_num(image.astype('float32'), nan=float(np.nanmedian(image)))
        height, width = frame.shape
        background = float(np.median(frame))
        min_area = self.min_area_fraction*width*height
        people, heat = [], []
        # Heat sources: blobs at or above hot_above.
        hot = (frame >= self.hot_above).astype('uint8')
        count, labels, stats, centroids = cv2.connectedComponentsWithStats(hot)
        for i in range(1, count):
            if stats[i, cv2.CC_STAT_AREA] < min_area/4:
                continue
            cx, cy = (float(c) for c in centroids[i])
            peak = float(frame[labels == i].max())
            heat.append(HeatSource(f'thermal_hot{len(heat)}', cx/width, cy/height, peak-background,
                                   self.heat_radius, 'active'))
        # Anything warmer than a person, plus a margin, is excluded so the warm ring
        # around a stove is not mistaken for a person standing there.
        margin = max(1, round(.03*width))
        too_warm = cv2.dilate((frame >= self.person_c[1]).astype('uint8'), np.ones((2*margin+1, 2*margin+1), 'uint8'))
        body = ((frame > max(self.person_c[0], background+self.min_excess)) & (too_warm == 0)).astype('uint8')
        count, labels, stats, centroids = cv2.connectedComponentsWithStats(body)
        for i in range(1, count):
            area = stats[i, cv2.CC_STAT_AREA]
            if area < min_area:
                continue
            x, y, w, h = (float(v) for v in stats[i, :4])
            peak = float(frame[labels == i].max())
            cx, cy = (float(c) for c in centroids[i])
            people.append(Detection((cx, cy), (x, y, w, h), float(area), min(1., (peak-background)/8.)))
        self.last_heat = heat
        return sorted(people, key=lambda d: d.score, reverse=True)

    def heat_sources(self):
        return list(self.last_heat)


def _offset(detections, dx, dy):
    return [Detection((d.center[0]+dx, d.center[1]+dy), (d.bbox[0]+dx, d.bbox[1]+dy, d.bbox[2], d.bbox[3]),
                      d.area, d.score) for d in detections]


class MultiTargetAlgorithm:
    def __init__(self, detector, *, tracker=None, policy=None, range_provider=None, roi=None,
                 roi_imgsz=None, comfort_source=None, name='multi'):
        self.detector = detector
        self.tracker = tracker or MultiTargetTracker()
        self.policy = policy or ZonePolicyV2()
        self.range_provider, self.roi, self.roi_imgsz = range_provider, roi, roi_imgsz
        self.comfort_source = comfort_source  # callable(time_s) -> ComfortState | dict | None
        self.stats = LatencyStats()
        self.name = name
        objectives = getattr(self.policy, 'objectives', None)
        self.static_heat = list(objectives.heat_sources) if objectives is not None else []
        self.metadata = dict(algorithm=name, detector=getattr(detector, 'metadata', None),
                             policy=type(self.policy).__name__, strategy=self.policy.strategy,
                             geometry=self.policy.geometry.name,
                             objectives=self.policy.objectives.describe() if getattr(self.policy, 'objectives', None) else None,
                             range_provider=getattr(range_provider, 'name', None), roi=roi is not None)

    def process(self, frame):
        timer = StageTimer()
        image = frame.image
        height, width = image.shape[:2]
        crop = self.roi.plan(self.tracker.tracks and [t for t in self.tracker.tracks if t.state != 'tentative'],
                             (width, height), frame.time_s) if self.roi else None
        if crop is None:
            detections = self.detector.detect(image)
        else:
            x1, y1, x2, y2 = crop
            detections = _offset(self.detector.detect(image[y1:y2, x1:x2], self.roi_imgsz), x1, y1)
        timer.mark('detect')
        objectives = getattr(self.policy, 'objectives', None)
        if objectives is not None and hasattr(self.detector, 'heat_sources'):
            objectives.update_heat_sources(self.static_heat+self.detector.heat_sources())
        tracks = self.tracker.step(frame.time_s, detections, (width, height))
        timer.mark('track')
        if self.range_provider is not None and tracks:
            ranges = self.range_provider.estimate(image, tracks)
            for track in tracks:
                track.range_m = ranges.get(track.id)
            timer.mark('range')
        comfort = self.comfort_source(frame.time_s) if self.comfort_source else None
        decision = self.policy.step(frame.time_s, tracks, (width, height), comfort)
        timer.mark('policy')
        latency = timer.as_dict()
        self.stats.add({**latency['stages_ms'], 'total': latency['total_ms']})
        decision.update(frame_index=frame.index, detector=self.name, raw_detection_count=len(detections),
                        roi_xyxy=list(crop) if crop else None, latency=latency)
        return decision


def build_multi_algorithm(kind='yolo26n_v2', *, origin=(.5, .5), offset_deg=0, weights=None,
                          class_names=('coke_cap',), confidence=.25, imgsz=640, device='cpu',
                          strategy='direct', max_active_sectors=2, lead_s=.8, roi=True,
                          roi_imgsz=320, floor_calibration=None, focal_px=None, object_size_m=.03,
                          comfort=None, throw=None, objectives=None, fisheye_unwarp=False, thermal=None,
                          radar=None):
    from .geometry import FloorHomographyGeometry, ImagePolarGeometry
    from .depth import BBoxSizeRange
    from .comfort import ComfortState
    if kind == 'yolo26n_v2':
        from .algorithms import DEFAULT_WEIGHTS
        detector = YoloDetector(weights or DEFAULT_WEIGHTS, class_names=class_names, confidence=confidence,
                                imgsz=imgsz, device=device)
        if fisheye_unwarp:
            detector, roi = FisheyeUnwarpDetector(detector, imgsz=max(imgsz, 1024)), False
    elif kind == 'red_cap_v2':
        detector, roi = HsvDetector(), False
    elif kind == 'thermal_v2':
        detector, roi = ThermalPersonDetector(**(thermal or {})), False
    elif kind == 'radar_v2':
        from .radar import RadarDetector
        detector, roi = RadarDetector(), False
    else:
        raise ValueError(f'Unknown multi-target algorithm {kind}')
    tracker = None
    if kind == 'radar_v2':
        from .radar import CanvasFloorGeometry, FloorCanvas
        canvas = (radar or {}).get('canvas') or FloorCanvas()
        if floor_calibration:
            raise ValueError('radar_v2 places targets on the floor itself; drop --floor-calibration')
        geometry = CanvasFloorGeometry(canvas, offset_deg)
        diagonal_m = math.hypot(*canvas.size)/canvas.px_per_m
        tracker = MultiTargetTracker(max_jump_fraction=(radar or {}).get('max_jump_m', .8)/diagonal_m)
    else:
        geometry = (FloorHomographyGeometry.load(floor_calibration) if floor_calibration
                    else ImagePolarGeometry(origin, offset_deg))
    from .objectives import ObjectiveModel
    if objectives is not None and not isinstance(objectives, ObjectiveModel):
        data = objectives if isinstance(objectives, dict) else json.loads(Path(objectives).read_text())
        if data.get('units') == 'm':
            if kind != 'radar_v2':
                raise ValueError('"units": "m" objectives need a floor geometry (radar_v2)')
            from .radar import objectives_from_floor_m
            data = objectives_from_floor_m(data, canvas)
        objectives = ObjectiveModel.from_dict(data)
    if kind == 'thermal_v2' and objectives is None:
        objectives = ObjectiveModel()  # detected heat sources need a model to modify people's need
    policy = ZonePolicyV2(geometry, strategy=strategy, max_active_sectors=max_active_sectors,
                          lead_s=lead_s, throw=throw, objectives=objectives)
    range_provider = BBoxSizeRange(focal_px=focal_px, object_size_m=object_size_m) if focal_px else None
    comfort_source = None
    if comfort is not None:
        state = ComfortState(*comfort)
        comfort_source = lambda _t: state
    return MultiTargetAlgorithm(detector, tracker=tracker, policy=policy, range_provider=range_provider,
                                roi=RoiPlanner() if roi else None, roi_imgsz=roi_imgsz,
                                comfort_source=comfort_source, name=kind)
