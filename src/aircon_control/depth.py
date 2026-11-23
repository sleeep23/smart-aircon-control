"""Range (distance) estimation for tracked targets.

Providers implement ``estimate(image, tracks) -> {track_id: range_m | None}``.

* ``BBoxSizeRange`` – pinhole model from a known object size (cap 30 mm, head
  ~0.18 m). Zero extra compute; noisy at long range, good enough for 2-3 throw bins.
* ``MonocularDepthRange`` – lightweight monocular depth network exported to ONNX
  (e.g. Depth-Anything-V2-Small, ~25M params). It predicts *relative* inverse
  depth, so it is scale-aligned online against the bbox range of confident
  targets. Run it through ``ThrottledRange`` (every N frames) to protect latency.
* ``ThrottledRange`` – caches per-track ranges between model runs.

Optional dependencies: numpy, onnxruntime (``pip install -e '.[depth]'``).
"""
import math

from .geometry import range_from_bbox
from .latency import EveryN


class BBoxSizeRange:
    name = 'bbox_size'

    def __init__(self, *, focal_px, object_size_m=.03, reference_width_px=None):
        self.focal, self.size, self.reference_width = focal_px, object_size_m, reference_width_px

    def estimate(self, image, tracks):
        scale = 1.
        if self.reference_width and image is not None:
            scale = image.shape[1]/self.reference_width
        return {t.id: range_from_bbox(t.bbox, focal_px=self.focal*scale, object_size_m=self.size) for t in tracks}


class MonocularDepthRange:
    name = 'monocular_depth'

    def __init__(self, model_path=None, *, input_size=252, reference=None, session=None,
                 smoothing=.2):
        """``session`` may be any object with ``run(None, {name: tensor})`` (tests)."""
        import numpy as np
        self.np = np
        if session is None:
            try:
                import onnxruntime as ort
            except ImportError as exc:
                raise ValueError('Install depth extras: python -m pip install -e ".[depth]"') from exc
            if model_path is None:
                raise ValueError('model_path to an exported depth ONNX model is required')
            session = ort.InferenceSession(str(model_path), providers=['CPUExecutionProvider'])
        self.session = session
        inputs = getattr(session, 'get_inputs', lambda: [])()
        self.input_name = inputs[0].name if inputs else 'image'
        if input_size % 14:
            raise ValueError('ViT depth models need input_size divisible by 14')
        self.input_size, self.reference, self.smoothing = input_size, reference, smoothing
        self.scale = None  # metres = scale / relative_inverse_depth

    def _infer(self, image):
        np = self.np
        import cv2
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        resized = cv2.resize(rgb, (self.input_size, self.input_size), interpolation=cv2.INTER_AREA)
        tensor = (resized.astype(np.float32)/255.-(.485, .456, .406))/(.229, .224, .225)
        tensor = tensor.transpose(2, 0, 1)[None].astype(np.float32)
        output = self.session.run(None, {self.input_name: tensor})[0]
        return np.asarray(output, dtype=np.float32).reshape(output.shape[-2:])

    def estimate(self, image, tracks):
        np = self.np
        depth = self._infer(image)
        height, width = image.shape[:2]
        sy, sx = depth.shape[0]/height, depth.shape[1]/width
        relative = {}
        for t in tracks:
            x, y, w, h = t.bbox
            # Inner half of the box: avoids background bleeding at the edges.
            x1, x2 = int((x+w*.25)*sx), max(int((x+w*.25)*sx)+1, int((x+w*.75)*sx))
            y1, y2 = int((y+h*.25)*sy), max(int((y+h*.25)*sy)+1, int((y+h*.75)*sy))
            patch = depth[max(0, y1):y2, max(0, x1):x2]
            value = float(np.median(patch)) if patch.size else math.nan
            relative[t.id] = value if math.isfinite(value) and value > 0 else None
        if self.reference is not None:
            anchors = self.reference.estimate(image, tracks)
            ratios = [anchors[k]*v for k, v in relative.items() if v and anchors.get(k)]
            if ratios:
                observed = sorted(ratios)[len(ratios)//2]
                self.scale = observed if self.scale is None else self.scale+self.smoothing*(observed-self.scale)
        if self.scale is None:
            return {k: None for k in relative}
        return {k: (self.scale/v if v else None) for k, v in relative.items()}


class ThrottledRange:
    def __init__(self, provider, every_n=5):
        self.provider, self.gate, self.cache = provider, EveryN(every_n), {}
        self.name = f'{provider.name}/every{every_n}'

    def estimate(self, image, tracks):
        if self.gate.due() or any(t.id not in self.cache for t in tracks):
            self.cache.update(self.provider.estimate(image, tracks))
        alive = {t.id for t in tracks}
        self.cache = {k: v for k, v in self.cache.items() if k in alive}
        return {t.id: self.cache.get(t.id) for t in tracks}
