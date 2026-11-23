"""Camera/video -> replaceable algorithm -> targets -> scheduler -> dry-run adapter."""
import argparse
import json
from pathlib import Path

from .algorithms import add_algorithm_arguments, algorithm_from_args
from .sources import VideoSource, PiCameraSource, WebcamSource
from .louver import DEFAULT_CONFIG, load_builder
from .scheduler import DEFAULT_SCHEDULER_CONFIG, SchedulerRecorder
from .hardware_adapter import DEFAULT_PCA_CONFIG, HardwareAdapter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--video', type=Path)
    source.add_argument('--picamera', action='store_true')
    source.add_argument('--camera', type=int, metavar='INDEX', help='Laptop/USB camera via OpenCV')
    parser.add_argument('--timestamps', type=Path)
    parser.add_argument('--seconds', type=float, default=30)
    add_algorithm_arguments(parser)
    parser.add_argument('--origin', type=float, nargs=2, default=(.5, .5))
    parser.add_argument('--offset-deg', type=float, default=0)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--scheduler-config', type=Path, default=DEFAULT_SCHEDULER_CONFIG)
    parser.add_argument('--pca-config', type=Path, default=DEFAULT_PCA_CONFIG)
    args = parser.parse_args()
    live = args.picamera or args.camera is not None
    if args.seconds <= 0 or (live and args.timestamps):
        parser.error('Invalid duration/timestamp arguments')
    builder = load_builder(args.louver_config)
    schedule_config = json.loads(args.scheduler_config.read_text())
    pca_config = json.loads(args.pca_config.read_text())
    adapter = HardwareAdapter(builder.config, pca_config)
    try:
        algorithm = algorithm_from_args(args)
    except ValueError as exc:
        parser.error(str(exc))
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output/'vision_config_used.json').write_text(
        json.dumps(getattr(algorithm, 'metadata', dict(algorithm=args.algorithm)), indent=2), encoding='utf-8')
    for name, config in [('louver', builder.config), ('scheduler', schedule_config), ('pca', pca_config)]:
        (args.output/f'{name}_config_used.json').write_text(json.dumps(config, indent=2))
    recorder = SchedulerRecorder(schedule_config, builder.config,
                                  args.output/'scheduled_events.jsonl', live=live)
    source = None
    count, status, last_time = 0, 'failed', 0.
    try:
        source = (PiCameraSource(args.seconds) if args.picamera else
                  WebcamSource(args.camera, args.seconds) if args.camera is not None else
                  VideoSource(args.video, args.timestamps))
        with (args.output/'decisions.jsonl').open('w') as decisions, (args.output/'louver_commands.jsonl').open('w') as commands:
            for frame in source:
                decision = algorithm.process(frame)
                command = builder.build(decision, 'live_camera' if live else 'offline_replay')
                decisions.write(json.dumps(decision, allow_nan=False)+'\n')
                commands.write(json.dumps(command, allow_nan=False)+'\n')
                recorder.submit(command)
                count += 1
                last_time = frame.time_s
        status = 'completed'
    except KeyboardInterrupt:
        status = 'interrupted'
    finally:
        try:
            recorder.close()
        finally:
            if source is not None:
                source.close()
        with (args.output/'pca9685_dry_run.jsonl').open('w') as output:
            for line in (args.output/'scheduled_events.jsonl').read_text().splitlines():
                output.write(json.dumps(adapter.consume(json.loads(line)))+'\n')
        summary = dict(status=status, frames=count, observed_span_s=last_time,
                       algorithm=args.algorithm, dry_run=True,
                       scheduled_event_records=recorder.scheduler.event_sequence)
        (args.output/'summary.json').write_text(json.dumps(summary, indent=2))
        print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
