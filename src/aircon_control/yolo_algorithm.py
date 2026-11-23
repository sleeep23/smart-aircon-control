"""Fine-tuned YOLO26 cap detection -> existing six-sector policy."""
import hashlib
import math
from pathlib import Path
import time

from .algorithms import DEFAULT_WEIGHTS


class YoloCapAlgorithm:
    def __init__(self, origin=(.5, .5), offset_deg=0, *, weights=DEFAULT_WEIGHTS,
                 confidence=.25, imgsz=960, device='cpu'):
        if type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 < confidence <= 1:
            raise ValueError('confidence must be in (0, 1]')
        if type(imgsz) is not int or imgsz < 32 or imgsz % 32:
            raise ValueError('imgsz must be a positive multiple of 32, at least 32')
        self.weights = Path(weights).resolve()
        if not self.weights.is_file() or self.weights.suffix.lower() != '.pt':
            raise ValueError(f'Fine-tuned .pt weights not found: {self.weights}. Train first or pass --weights PATH/TO/best.pt.')
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise ValueError('Install YOLO dependencies with: python -m pip install -e ".[yolo]"') from exc
        from .core import SectorPolicy
        self.model = YOLO(str(self.weights), task='detect')
        if self.model.task != 'detect' or self.model.names != {0: 'coke_cap'}:
            raise ValueError('Expected a detection model fine-tuned with exactly class 0: coke_cap; stock COCO weights are not a cap model.')
        self.policy = SectorPolicy(origin=origin, offset_deg=offset_deg)
        self.confidence, self.imgsz, self.device = confidence, imgsz, device
        digest = hashlib.sha256()
        with self.weights.open('rb') as file:
            for chunk in iter(lambda: file.read(1024*1024), b''):
                digest.update(chunk)
        self.metadata = dict(algorithm='yolo26n', weights=str(self.weights),
            weights_sha256=digest.hexdigest(), class_name='coke_cap',
            confidence=confidence, imgsz=imgsz, device=device)

    def process(self, frame):
        from .core import Detection
        started = time.perf_counter()
        # OpenCV BGR arrays can be passed directly to Ultralytics predict.
        results = self.model.predict(source=frame.image, conf=self.confidence,
            imgsz=self.imgsz, device=self.device, classes=[0], verbose=False)
        if len(results) != 1:
            raise ValueError('Expected one YOLO result for one frame')
        height, width = frame.image.shape[:2]
        detections = []
        boxes = results[0].boxes
        if boxes is not None:
            coordinates = boxes.xyxy.cpu().tolist()
            scores = boxes.conf.cpu().tolist()
            classes = boxes.cls.cpu().tolist()
            if not len(coordinates) == len(scores) == len(classes):
                raise ValueError('Inconsistent YOLO box output')
            for box, score, class_id in zip(coordinates, scores, classes):
                if len(box) != 4 or not all(math.isfinite(v) for v in (*box, score, class_id)):
                    raise ValueError('Non-finite or malformed YOLO output')
                if class_id != 0 or score < self.confidence or not 0 <= score <= 1:
                    continue
                x1, y1, x2, y2 = box
                x1, x2 = max(0., min(float(width), x1)), max(0., min(float(width), x2))
                y1, y2 = max(0., min(float(height), y1)), max(0., min(float(height), y2))
                if x2 <= x1 or y2 <= y1:
                    continue
                detections.append(Detection(((x1+x2)/2, (y1+y2)/2),
                    (x1, y1, x2-x1, y2-y1), (x2-x1)*(y2-y1), score))
        detections.sort(key=lambda item: item.score, reverse=True)
        decision = self.policy.step(frame.time_s, detections, (width, height))
        decision['detection_confidence'] = decision.pop('heuristic_score', None)
        decision.update(frame_index=frame.index, detector='yolo26n', class_name='coke_cap',
                        inference_ms=(time.perf_counter()-started)*1000)
        return decision
