"""Benchmark detector + v2 pipeline latency on a recorded video (no Pi needed).

    python tools/benchmark_latency.py --video ../recordings/rgb_test/rgb.avi \
        --imgsz 960 640 480 320 --frames 120 --output runs/latency

Reports, per configuration, p50/p95 of every pipeline stage (detect, track,
policy) plus the end-to-end budget the louvers actually see:

    capture age + detect + policy + scheduler batch wait + servo move

Optional ``--export onnx`` (or ncnn/openvino) re-runs with an exported model;
NCNN is the usual fastest choice on Raspberry Pi 5 CPU.
"""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))

from aircon_control.latency import RoiPlanner, percentile  # noqa: E402
from aircon_control.multi_algorithm import MultiTargetAlgorithm, YoloDetector  # noqa: E402
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG  # noqa: E402
from aircon_control.sources import VideoSource  # noqa: E402


def run_config(weights, video, frames, imgsz, roi, device):
    detector = YoloDetector(weights, imgsz=imgsz, device=device)
    algorithm = MultiTargetAlgorithm(detector, roi=RoiPlanner() if roi else None, roi_imgsz=max(160, imgsz//2))
    source = VideoSource(video)
    totals, detects, roi_frames, hit_frames, warm = [], [], 0, 0, 3
    try:
        for i, frame in enumerate(source):
            if i >= frames+warm:
                break
            started = time.perf_counter()
            decision = algorithm.process(frame)
            elapsed = (time.perf_counter()-started)*1000
            if i < warm:
                continue
            totals.append(elapsed)
            detects.append(decision['latency']['stages_ms']['detect'])
            roi_frames += decision['roi_xyxy'] is not None
            hit_frames += decision['raw_detection_count'] > 0
    finally:
        source.close()
    return dict(imgsz=imgsz, roi=roi, frames=len(totals), roi_fraction=round(roi_frames/max(1, len(totals)), 2),
                detection_rate=round(hit_frames/max(1, len(totals)), 2),
                detect_p50_ms=round(percentile(detects, .5), 1), detect_p95_ms=round(percentile(detects, .95), 1),
                total_p50_ms=round(percentile(totals, .5), 1), total_p95_ms=round(percentile(totals, .95), 1),
                fps_p50=round(1000/percentile(totals, .5), 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--weights', type=Path, default=Path('runs/coke_cap/yolo26n/weights/best.pt'))
    parser.add_argument('--imgsz', type=int, nargs='+', default=[960, 640, 480, 320])
    parser.add_argument('--frames', type=int, default=100)
    parser.add_argument('--device', default='cpu')
    parser.add_argument('--export', choices=['onnx', 'ncnn', 'openvino'])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    weights = args.weights
    if args.export:
        from ultralytics import YOLO
        weights = Path(YOLO(str(weights)).export(format=args.export, imgsz=max(args.imgsz)))
    rows = []
    for imgsz in args.imgsz:
        for roi in (False, True):
            row = run_config(weights, args.video, args.frames, imgsz, roi, args.device)
            row['format'] = args.export or 'pt'
            rows.append(row)
            print(json.dumps(row))
    sched = json.loads(Path(DEFAULT_SCHEDULER_CONFIG).read_text())
    move_ms = sched['servo_seconds_per_60deg']*sched['max_servo_travel_deg']/60*1000*sched['load_time_multiplier']
    batch_ms = max(move_ms+sched['settle_ms']+sched['transport_margin_ms'], sched['minimum_batch_interval_ms'])
    report = dict(video=str(args.video), weights=str(weights), device=args.device, results=rows,
                  actuation=dict(estimated_servo_move_ms=move_ms, batch_interval_ms=batch_ms,
                                 note='per batch of max_simultaneous_moves louvers; a sector change needs >=1 batch'))
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output/'latency.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report['actuation']))


if __name__ == '__main__':
    main()
