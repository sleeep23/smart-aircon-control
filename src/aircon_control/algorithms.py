"""Algorithm plug-in boundary. Implement process(Frame) -> decision dict."""
import importlib
from pathlib import Path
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


DEFAULT_WEIGHTS = Path('runs/coke_cap/yolo26n/weights/best.pt')


def load_algorithm(spec='yolo26n', **kwargs):
    if spec == 'yolo26n':
        from .yolo_algorithm import YoloCapAlgorithm
        return YoloCapAlgorithm(**kwargs)
    if spec == 'red_cap':
        return RedCapAlgorithm(**kwargs)
    # Explicit local plug-in, e.g. my_team.yolo:MyAlgorithm.
    module, name = spec.split(':', 1)
    algorithm = getattr(importlib.import_module(module), name)(**kwargs)
    if not callable(getattr(algorithm, 'process', None)):
        raise ValueError('Algorithm must implement process(frame)')
    return algorithm


def add_algorithm_arguments(parser):
    parser.add_argument('--algorithm', default='yolo26n',
                        help='yolo26n (default), legacy red_cap, or module:Class')
    parser.add_argument('--weights', type=Path, help=f'Fine-tuned coke_cap weights (default: {DEFAULT_WEIGHTS})')
    parser.add_argument('--confidence', type=float, default=.25, help='YOLO detection threshold, (0, 1]')
    parser.add_argument('--imgsz', type=int, default=960, help='YOLO input size; match training when possible')
    parser.add_argument('--device', default='cpu', help='YOLO device: cpu, 0 (CUDA), mps, ...')


def algorithm_from_args(args):
    kwargs = dict(origin=tuple(args.origin), offset_deg=args.offset_deg)
    if args.algorithm == 'yolo26n':
        kwargs.update(weights=args.weights or DEFAULT_WEIGHTS, confidence=args.confidence,
                      imgsz=args.imgsz, device=args.device)
    elif args.weights is not None:
        raise ValueError('--weights is only supported with --algorithm yolo26n')
    return load_algorithm(args.algorithm, **kwargs)
