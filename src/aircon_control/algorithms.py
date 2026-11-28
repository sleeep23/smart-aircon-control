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
    if spec in ('yolo26n_v2', 'red_cap_v2', 'thermal_v2', 'radar_v2'):
        from .multi_algorithm import build_multi_algorithm
        return build_multi_algorithm(spec, **kwargs)
    # Explicit local plug-in, e.g. my_team.yolo:MyAlgorithm.
    module, name = spec.split(':', 1)
    algorithm = getattr(importlib.import_module(module), name)(**kwargs)
    if not callable(getattr(algorithm, 'process', None)):
        raise ValueError('Algorithm must implement process(frame)')
    return algorithm


def add_algorithm_arguments(parser):
    parser.add_argument('--algorithm', default='yolo26n',
                        help='yolo26n (default), yolo26n_v2 (multi-target), red_cap, red_cap_v2, thermal_v2 (thermal only), radar_v2 (LD2450 radar), or module:Class')
    parser.add_argument('--weights', type=Path, help=f'Fine-tuned coke_cap weights (default: {DEFAULT_WEIGHTS})')
    parser.add_argument('--confidence', type=float, default=.25, help='YOLO detection threshold, (0, 1]')
    parser.add_argument('--imgsz', type=int, default=960, help='YOLO input size; match training when possible')
    parser.add_argument('--device', default='cpu', help='YOLO device: cpu, 0 (CUDA), mps, ...')
    v2 = parser.add_argument_group('zone policy v2 (yolo26n_v2 / red_cap_v2)')
    v2.add_argument('--classes', nargs='+', default=['coke_cap'], help='Detector class names to track')
    v2.add_argument('--strategy', default='direct', choices=['direct', 'indirect', 'diffuse', 'auto'])
    v2.add_argument('--max-active', type=int, default=2, help='Louver budget; overflow is time-shared')
    v2.add_argument('--lead-s', type=float, default=.8, help='Aim ahead (moving targets only) to cover detect+servo latency')
    v2.add_argument('--no-roi', action='store_true', help='Always run full-frame detection')
    v2.add_argument('--roi-imgsz', type=int, default=320)
    v2.add_argument('--floor-calibration', type=Path, help='Image->floor homography JSON')
    v2.add_argument('--focal-px', type=float, help='Enable bbox-size range estimate')
    v2.add_argument('--object-size-m', type=float, default=.03)
    v2.add_argument('--fisheye-unwarp', action='store_true',
                    help='Overhead fisheye: detect on a polar-unwarped panorama (upright people)')
    v2.add_argument('--objectives', type=Path,
                    help='Objective JSON: heat sources, avoid zones, cool/heat mode (docs/algorithm-v2.md)')
    v2.add_argument('--person-temp', type=float, nargs=2, metavar=('LOW_C', 'HIGH_C'), default=(28., 38.),
                    help='thermal_v2: peak temperature band classified as a person')
    v2.add_argument('--hot-above', type=float, default=45., help='thermal_v2: peak temperature classified as a heat source')
    v2.add_argument('--comfort', type=float, nargs=2, metavar=('TEMP_C', 'RH'),
                    help='Room temperature/humidity for --strategy auto')


def algorithm_from_args(args):
    kwargs = dict(origin=tuple(args.origin), offset_deg=args.offset_deg)
    if args.algorithm == 'yolo26n':
        kwargs.update(weights=args.weights or DEFAULT_WEIGHTS, confidence=args.confidence,
                      imgsz=args.imgsz, device=args.device)
    elif args.algorithm in ('yolo26n_v2', 'red_cap_v2', 'thermal_v2', 'radar_v2'):
        kwargs.update(strategy=args.strategy, max_active_sectors=args.max_active, lead_s=args.lead_s,
                      roi=not args.no_roi, roi_imgsz=args.roi_imgsz, floor_calibration=args.floor_calibration,
                      focal_px=args.focal_px, object_size_m=args.object_size_m,
                      comfort=tuple(args.comfort) if args.comfort else None, objectives=args.objectives)
        if args.algorithm == 'radar_v2':
            kwargs.update(radar=dict(canvas=getattr(args, 'radar_canvas', None)))
        if args.algorithm == 'thermal_v2':
            kwargs.update(thermal=dict(person_c=tuple(args.person_temp), hot_above_c=args.hot_above))
        if args.algorithm == 'yolo26n_v2':
            kwargs.update(fisheye_unwarp=args.fisheye_unwarp)
            kwargs.update(weights=args.weights or DEFAULT_WEIGHTS, class_names=tuple(args.classes),
                          confidence=args.confidence, imgsz=args.imgsz, device=args.device)
        elif args.weights is not None:
            raise ValueError('--weights is only supported with YOLO algorithms')
    elif args.weights is not None:
        raise ValueError('--weights is only supported with --algorithm yolo26n')
    return load_algorithm(args.algorithm, **kwargs)
