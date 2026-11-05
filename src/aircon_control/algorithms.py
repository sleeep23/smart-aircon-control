"""Algorithm plug-in boundary. Implement process(Frame) -> decision dict."""
import importlib
from typing import Protocol


class Algorithm(Protocol):
    def process(self, frame) -> dict: ...


class RedCapAlgorithm:
    def __init__(self, origin=(.5, .5), offset_deg=0):
        from .core import RedCapDetector, SectorPolicy
        self.detector = RedCapDetector()
        self.policy = SectorPolicy(origin=origin, offset_deg=offset_deg)

    def process(self, frame):
        height, width = frame.image.shape[:2]
        result = self.policy.step(frame.time_s, self.detector.detect(frame.image), (width, height))
        result['frame_index'] = frame.index
        return result


def load_algorithm(spec='red_cap', **kwargs):
    if spec == 'red_cap':
        return RedCapAlgorithm(**kwargs)
    # Explicit local plug-in, e.g. my_team.yolo:MyAlgorithm.
    module, name = spec.split(':', 1)
    algorithm = getattr(importlib.import_module(module), name)(**kwargs)
    if not callable(getattr(algorithm, 'process', None)):
        raise ValueError('Algorithm must implement process(frame)')
    return algorithm
