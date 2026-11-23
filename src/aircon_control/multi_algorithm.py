"""Detector -> multi-target tracker -> (optional range) -> zone policy v2.

Algorithm specs registered in ``algorithms.load_algorithm``:

* ``yolo26n_v2``  – fine-tuned YOLO (coke_cap by default, any class list allowed)
* ``red_cap_v2``  – legacy HSV detector, no ML dependency (handy for laptops/CI)

Every decision carries ``latency`` (per-stage ms) and ``roi`` so the dashboard and
offline reports can show where time goes.
"""
import hashlib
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
                          comfort=None, throw=None, objectives=None):
    from .geometry import FloorHomographyGeometry, ImagePolarGeometry
    from .depth import BBoxSizeRange
    from .comfort import ComfortState
    if kind == 'yolo26n_v2':
        from .algorithms import DEFAULT_WEIGHTS
        detector = YoloDetector(weights or DEFAULT_WEIGHTS, class_names=class_names, confidence=confidence,
                                imgsz=imgsz, device=device)
    elif kind == 'red_cap_v2':
        detector, roi = HsvDetector(), False
    else:
        raise ValueError(f'Unknown multi-target algorithm {kind}')
    geometry = (FloorHomographyGeometry.load(floor_calibration) if floor_calibration
                else ImagePolarGeometry(origin, offset_deg))
    from .objectives import ObjectiveModel
    if objectives is not None and not isinstance(objectives, ObjectiveModel):
        objectives = ObjectiveModel.load(objectives)
    policy = ZonePolicyV2(geometry, strategy=strategy, max_active_sectors=max_active_sectors,
                          lead_s=lead_s, throw=throw, objectives=objectives)
    range_provider = BBoxSizeRange(focal_px=focal_px, object_size_m=object_size_m) if focal_px else None
    comfort_source = None
    if comfort is not None:
        state = ComfortState(*comfort)
        comfort_source = lambda _t: state
    return MultiTargetAlgorithm(detector, policy=policy, range_provider=range_provider,
                                roi=RoiPlanner() if roi else None, roi_imgsz=roi_imgsz,
                                comfort_source=comfort_source, name=kind)
