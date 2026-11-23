"""Offline demo renderer: any video -> detection -> tracking -> zone plan -> louvers.

Shows the whole decision chain without a Raspberry Pi. Output folder::

    demo.mp4          annotated frame + side panel (plan vs estimated louver pose)
    contact_sheet.png 4 evenly spaced frames for slides
    decisions.jsonl   every policy decision (same schema as aircon-run)
    summary.json      per-sector open time, plan changes, latency, track counts

Examples::

    # fine-tuned coke caps (own footage)
    aircon-demo --video clip.mp4 --output runs/demo_caps --objectives docs/examples/objectives_stove.json
    # public overhead fisheye people video with stock COCO weights
    aircon-demo --video meeting.mp4 --output runs/demo_people --weights yolo26n.pt --classes person

The louver pose is the *real* ``LouverScheduler`` estimate (servo speed, batch
interval, max simultaneous moves), so the panel shows actuation lag honestly.
"""
import argparse
import json
from pathlib import Path
import statistics

from .algorithms import add_algorithm_arguments, algorithm_from_args
from .louver import DEFAULT_CONFIG, LOUVERS, LouverCommandBuilder
from .overlay import annotate
from .scheduler import DEFAULT_SCHEDULER_CONFIG, LouverScheduler
from .sources import VideoSource

PANEL_W = 380
GREEN, AMBER, GREY, WHITE = (80, 200, 80), (40, 170, 240), (150, 150, 150), (235, 235, 235)


def _text(cv2, image, text, xy, scale=.5, colour=WHITE, thick=1):
    cv2.putText(image, text, xy, cv2.FONT_HERSHEY_SIMPLEX, scale, colour, thick, cv2.LINE_AA)


def render_panel(cv2, np, height, decision, plan_deg, pose_deg, louver_config, title):
    panel = np.full((height, PANEL_W, 3), 28, np.uint8)
    y = 30
    _text(cv2, panel, title[:34], (16, y), .55, WHITE, 1)
    y += 24
    _text(cv2, panel, f"t={decision['time_s']:.1f}s  status={decision.get('status')}", (16, y), .45, GREY)
    y += 20
    strategy = decision.get('effective_strategy') or decision.get('strategy') or '-'
    _text(cv2, panel, f"strategy={strategy}  reason={decision.get('reason')}"[:44], (16, y), .45, GREY)
    y += 30
    _text(cv2, panel, 'louver: plan (outline) vs estimated pose', (16, y), .45, WHITE)
    y += 14
    sector_of = {v: k for k, v in louver_config['sector_to_louver'].items()}
    for i, name in enumerate(LOUVERS):
        top = y+i*30
        maximum = max(louver_config['max_deg'][i], 1)
        _text(cv2, panel, f'{name}/{sector_of[name]}', (16, top+17), .45, WHITE)
        x0, width = 90, 200
        cv2.rectangle(panel, (x0, top+4), (x0+width, top+22), (60, 60, 60), -1)
        pose = pose_deg[i] or 0
        cv2.rectangle(panel, (x0, top+4), (x0+int(width*pose/maximum), top+22), GREEN, -1)
        cv2.rectangle(panel, (x0, top+4), (x0+int(width*plan_deg[i]/maximum), top+22), AMBER, 1)
        _text(cv2, panel, f'{pose:4.0f}deg', (x0+width+8, top+17), .42, GREY)
    y += 6*30+16
    _text(cv2, panel, 'targets', (16, y), .45, WHITE)
    for target in (decision.get('targets') or [])[:7]:
        y += 20
        need = target.get('need')
        line = (f"#{target['track_id']} {target.get('selected_sector') or '-'} "
                f"{target.get('aim') or ''} {target.get('aim_sector') or ''}"
                + (f" need={need:.1f}" if need is not None else ''))
        _text(cv2, panel, line[:44], (16, y), .42, GREEN if target['state'] == 'confirmed' else AMBER)
    latency = decision.get('latency') or {}
    stages = latency.get('stages_ms') or {}
    _text(cv2, panel, f"detect {stages.get('detect', 0):.0f} ms  total {latency.get('total_ms', 0):.0f} ms",
          (16, height-40), .45, GREY)
    _text(cv2, panel, 'DRY RUN - no hardware', (16, height-16), .45, AMBER)
    return panel


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--origin', type=float, nargs=2, default=(.5, .5),
                        help='Air-conditioner position in the image (normalised); fisheye centre = 0.5 0.5')
    parser.add_argument('--offset-deg', type=float, default=0)
    parser.add_argument('--max-seconds', type=float, help='Stop after this much video time')
    parser.add_argument('--height', type=int, default=720, help='Rendered frame height')
    parser.add_argument('--title', default=None)
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--scheduler-config', type=Path, default=DEFAULT_SCHEDULER_CONFIG)
    add_algorithm_arguments(parser)
    parser.set_defaults(algorithm='yolo26n_v2', imgsz=640)
    args = parser.parse_args(argv)
    import cv2
    import numpy as np
    try:
        algorithm = algorithm_from_args(args)
    except ValueError as exc:
        parser.error(str(exc))
    louver_config = json.loads(args.louver_config.read_text())
    builder = LouverCommandBuilder(louver_config)
    scheduler = LouverScheduler(json.loads(args.scheduler_config.read_text()), louver_config)
    scheduler.pose = louver_config['idle_deg'][:]
    tick = scheduler.config['tick_ms']/1000
    args.output.mkdir(parents=True, exist_ok=True)
    source = VideoSource(args.video)
    writer = None
    frames, sheet, open_time, plans = [], [], [0.]*6, []
    clock, previous_t, last_plan, changes = 0., None, None, 0
    title = args.title or args.video.name
    total_frames = 0
    try:
        with (args.output/'decisions.jsonl').open('w') as log:
            for frame in source:
                if args.max_seconds is not None and frame.time_s > args.max_seconds:
                    break
                decision = algorithm.process(frame)
                log.write(json.dumps(decision, allow_nan=False)+'\n')
                command = builder.build(decision, 'offline_replay')
                while clock < frame.time_s-1e-9:
                    scheduler.tick(clock)
                    clock = round(clock+tick, 6)
                scheduler.submit(command, frame.time_s)
                scheduler.tick(frame.time_s)
                clock = round(frame.time_s+tick, 6)
                dt = frame.time_s-previous_t if previous_t is not None else 0.
                previous_t = frame.time_s
                for i, angle in enumerate(scheduler.pose):
                    if angle is not None and angle-louver_config['idle_deg'][i] > 10:
                        open_time[i] += dt
                plan = tuple(sorted(decision.get('sector_plan') or
                                    ({decision['selected_sector']: 1} if decision.get('status') == 'tracking'
                                     and decision.get('selected_sector') else {})))
                changes += plan != last_plan and last_plan is not None
                last_plan = plan
                plans.append(plan)
                frames.append(decision.get('latency', {}).get('total_ms'))
                image = annotate(frame.image.copy(), decision, tuple(args.origin), args.offset_deg)
                scale = args.height/image.shape[0]
                image = cv2.resize(image, (round(image.shape[1]*scale), args.height), interpolation=cv2.INTER_AREA)
                panel = render_panel(cv2, np, args.height, decision, command['louver_deg'],
                                     scheduler.pose, louver_config, title)
                canvas = np.hstack([image, panel])
                if writer is None:
                    fps = source.fps if source.fps and source.fps < 120 else 10
                    # H.264 plays everywhere (browsers, slides); fall back to mp4v where unavailable.
                    for codec in ('avc1', 'mp4v'):
                        writer = cv2.VideoWriter(str(args.output/'demo.mp4'), cv2.VideoWriter_fourcc(*codec),
                                                 fps, (canvas.shape[1], canvas.shape[0]))
                        if writer.isOpened():
                            break
                writer.write(canvas)
                sheet.append(canvas)
                total_frames += 1
                if len(sheet) > 400:  # keep memory bounded: thin the candidate pool
                    sheet = sheet[::2]
    finally:
        source.close()
        if writer is not None:
            writer.release()
    if sheet:
        picks = [sheet[round(i*(len(sheet)-1)/3)] for i in range(4)]
        small = [cv2.resize(p, (p.shape[1]//2, p.shape[0]//2), interpolation=cv2.INTER_AREA) for p in picks]
        cv2.imwrite(str(args.output/'contact_sheet.png'), np.vstack([np.hstack(small[:2]), np.hstack(small[2:])]))
    latencies = [v for v in frames if v is not None]
    summary = dict(video=str(args.video), frames=total_frames, video_time_s=previous_t,
                   algorithm=getattr(algorithm, 'metadata', None),
                   louver_open_s={LOUVERS[i]: round(v, 2) for i, v in enumerate(open_time)},
                   plan_changes=changes, frames_with_plan=sum(1 for p in plans if p),
                   latency_ms_p50=round(statistics.median(latencies), 1) if latencies else None,
                   dry_run=True)
    (args.output/'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(json.dumps({k: v for k, v in summary.items() if k != 'algorithm'}, indent=2))


if __name__ == '__main__':
    main()
