"""Audit video-grouped cap data, fine-tune YOLO26n, and separately test best.pt."""
import argparse
from collections import Counter
import hashlib
from importlib.metadata import version
import json
import math
from pathlib import Path
import re


DEFAULT_DATA = Path('recordings/coke_cap/dataset/data.yaml')
DEFAULT_OUTPUT = Path('runs/coke_cap/yolo26n')
SPLITS = ('train', 'val', 'test')


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _label_objects(path):
    count = 0
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or fields[0] != '0':
            raise ValueError(f'{path}: expected class 0 and four YOLO detection coordinates')
        x, y, w, h = map(float, fields[1:])
        if (not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0
                or min(x-w/2, y-h/2) < -1e-5 or max(x+w/2, y+h/2) > 1+1e-5):
            raise ValueError(f'{path}: invalid/out-of-image bounding box')
        count += 1
    return count


def audit_dataset(data=DEFAULT_DATA, expected_videos=(6, 2, 2)):
    """Check all pairs and provenance without importing Torch/Ultralytics."""
    try:
        import yaml
    except ImportError as exc:
        raise ValueError('Install data tools with: python -m pip install -e ".[data]"') from exc
    if len(expected_videos) != 3 or any(type(n) is not int or n < 1 for n in expected_videos):
        raise ValueError('Expected video counts must be three positive integers: train val test')
    data = Path(data).resolve()
    try:
        config = yaml.safe_load(data.read_text(encoding='utf-8-sig'))
    except yaml.YAMLError as exc:
        raise ValueError(f'Invalid dataset YAML: {data}') from exc
    if not isinstance(config, dict) or config.get('names') not in (['coke_cap'], {0: 'coke_cap'}):
        raise ValueError('data.yaml must define exactly class 0: coke_cap')
    if not isinstance(config.get('path', '.'), str):
        raise ValueError('data.yaml path must be a directory string')
    root = Path(config.get('path', '.'))
    root = (root if root.is_absolute() else data.parent/root).resolve()
    sources = []
    for path in sorted((root/'sources').glob('*.json')):
        source = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(source, dict) or source.get('split') not in SPLITS:
            raise ValueError(f'{path}: missing/invalid split in source manifest')
        sources.append(source)
    counts = Counter(s['split'] for s in sources)
    if tuple(counts[s] for s in SPLITS) != tuple(expected_videos):
        actual = ', '.join(f'{s}={counts[s]}' for s in SPLITS)
        wanted = ', '.join(f'{s}={n}' for s, n in zip(SPLITS, expected_videos))
        raise ValueError(f'Videos not ready: {actual}; expected {wanted}. Prepare each video and its TASK ZIP first.')
    expected_stems = {split: set() for split in SPLITS}
    prefixes, videos = set(), set()
    for source in sources:
        prefix, digest, frames = source.get('prefix'), source.get('video_sha256'), source.get('frames')
        if not isinstance(prefix, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', prefix):
            raise ValueError('Invalid source prefix')
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError(f'{prefix}: missing original video SHA256')
        if prefix in prefixes or digest in videos:
            raise ValueError('Duplicate prefix/video across manifests; do not reuse video across splits')
        prefixes.add(prefix)
        videos.add(digest)
        if (not isinstance(frames, list) or not frames or
                any(type(i) is not int or i < 0 for i in frames) or
                frames != sorted(set(frames)) or source.get('images') != len(frames) or
                source.get('frame_basis') != 'zero_based_original_video_frame_number_from_task_export'):
            raise ValueError(f'{prefix}: invalid frame provenance; regenerate with prepare_cvat_dataset.py')
        expected_stems[source['split']].update(f'{prefix}_frame_{i:06d}' for i in frames)
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError('Install Pillow, or install this project with the [data] extra') from exc
    stats, image_hashes, shared_backgrounds = {}, {}, 0
    for split in SPLITS:
        # The preparer emits this portable, unambiguous directory layout.
        value = config.get(split)
        if not isinstance(value, str):
            raise ValueError(f'data.yaml: {split} must be an images/{split} directory')
        image_dir = (root/value).resolve()
        if image_dir != (root/'images'/split).resolve():
            raise ValueError(f'data.yaml: use {split}: images/{split} from the preparer')
        images = sorted(p for p in image_dir.glob('*') if p.suffix.lower() in ('.jpg', '.jpeg', '.png'))
        labels = list((root/'labels'/split).glob('*.txt'))
        image_stems, label_stems = {p.stem for p in images}, {p.stem for p in labels}
        if len(image_stems) != len(images) or image_stems != label_stems or image_stems != expected_stems[split]:
            raise ValueError(f'{split}: images, labels and sources disagree (images={len(images)}, labels={len(labels)}, source frames={len(expected_stems[split])})')
        objects, backgrounds = 0, 0
        for image in images:
            with Image.open(image) as decoded:
                decoded.load()
            n = _label_objects(root/'labels'/split/(image.stem+'.txt'))
            digest = _hash(image)
            previous = image_hashes.get(digest)
            if previous is not None and previous[0] != split:
                if n or previous[1]:
                    raise ValueError(f'Identical image in {previous[0]} and {split}: {image.name}. Remove cross-split copies.')
                # A fixed, empty stage can legitimately produce identical
                # negative images in independent videos. Report, do not block.
                shared_backgrounds += 1
            else:
                image_hashes[digest] = (split, n)
            objects += n
            backgrounds += n == 0
        if not images or not objects:
            raise ValueError(f'{split} must contain images and at least one labeled coke_cap')
        stats[split] = dict(videos=counts[split], images=len(images), objects=objects, background_images=backgrounds)
    return dict(data=str(data), root=str(root), splits=stats,
                shared_background_images=shared_backgrounds,
                source_videos=[dict(prefix=s['prefix'], split=s['split'], video_sha256=s['video_sha256']) for s in sources])


def _write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False), encoding='utf-8')


def _runtime():
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise ValueError('Install YOLO with: python -m pip install -e ".[yolo]"') from exc
    return YOLO


def _resolved_yaml(output, report, include_test=False):
    root = Path(report['root'])
    # Training never receives a test split, including for checkpoint selection.
    config = dict(path=str(root), train='images/train', val='images/val', names={0: 'coke_cap'})
    if include_test:
        config['test'] = 'images/test'
    import yaml
    path = output/('test_data.yaml' if include_test else 'training_data.yaml')
    path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding='utf-8')
    return path


def train(args, report):
    YOLO = _runtime()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    data = _resolved_yaml(output, report)
    _write_json(output/'dataset_audit.json', report)
    model = YOLO(str(args.pretrained), task='detect')
    options = dict(data=str(data), epochs=args.epochs, imgsz=args.imgsz, batch=args.batch,
        patience=args.patience, workers=args.workers, seed=args.seed, deterministic=True,
        project=str(output.parent), name=output.name, exist_ok=True, val=True, split='val',
        pretrained=True, save=True, plots=True, hsv_h=0., hsv_s=.25, hsv_v=.25,
        degrees=10., translate=.1, scale=.2, mosaic=0., mixup=0., flipud=0., fliplr=.5)
    if args.device is not None:
        options['device'] = args.device
    _write_json(output/'training_config_used.json', dict(model=str(args.pretrained),
        ultralytics_version=version('ultralytics'), options=options))
    model.train(**options)
    best = Path(model.trainer.best).resolve()
    if not best.is_file():
        raise RuntimeError('Training returned without best.pt; inspect the training logs')
    _write_json(output/'training_summary.json', dict(best_weights=str(best),
        weights_sha256=_hash(best), class_name='coke_cap', imgsz=args.imgsz,
        test_evaluated=False))
    print(f'Best cap model: {best}\nFinal test has NOT been evaluated. Run the test command after model selection.')


def evaluate_test(args, report):
    if not args.weights.is_file():
        raise ValueError(f'Trained weights not found: {args.weights}')
    YOLO = _runtime()
    model = YOLO(str(args.weights.resolve()), task='detect')
    if model.task != 'detect' or model.names != {0: 'coke_cap'}:
        raise ValueError('Final test requires a fine-tuned coke_cap detection model')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    data = _resolved_yaml(output, report, include_test=True)
    _write_json(output/'dataset_audit.json', report)
    options = dict(data=str(data), split='test', imgsz=args.imgsz, batch=args.batch,
        workers=args.workers, project=str(output.parent), name=output.name, exist_ok=True, plots=True)
    if args.device is not None:
        options['device'] = args.device
    metrics = model.val(**options)
    _write_json(output/'test_summary.json', dict(weights=str(args.weights.resolve()),
        weights_sha256=_hash(args.weights), split='test', imgsz=args.imgsz,
        metrics={k: float(v) for k, v in metrics.results_dict.items()}))
    print(f'Final test report: {output / "test_summary.json"}')


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('check', 'train', 'test'):
        command = commands.add_parser(name)
        command.add_argument('--data', type=Path, default=DEFAULT_DATA)
        command.add_argument('--expected-videos', type=int, nargs=3, default=(6, 2, 2),
                             metavar=('TRAIN', 'VAL', 'TEST'))
        if name == 'check':
            continue
        command.add_argument('--imgsz', type=int, default=960)
        command.add_argument('--batch', type=int, default=8)
        command.add_argument('--workers', type=int, default=0)
        command.add_argument('--device', help='Omit for automatic CUDA/CPU selection; use 0 or cpu explicitly')
        command.add_argument('--output', type=Path, default=DEFAULT_OUTPUT if name == 'train' else Path('runs/coke_cap/yolo26n_test'))
        if name == 'train':
            command.add_argument('--pretrained', type=Path, default=Path('yolo26n.pt'))
            command.add_argument('--epochs', type=int, default=100)
            command.add_argument('--patience', type=int, default=20)
            command.add_argument('--seed', type=int, default=0)
        else:
            command.add_argument('--weights', type=Path, required=True)
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command != 'check':
            if args.imgsz < 32 or args.imgsz % 32 or args.batch < 1 or args.workers < 0:
                raise ValueError('imgsz must be a multiple of 32; batch >= 1; workers >= 0')
            if args.command == 'train' and (args.epochs < 1 or args.patience < 0 or args.pretrained.suffix != '.pt'):
                raise ValueError('epochs >= 1, patience >= 0 and pretrained .pt weights are required')
        report = audit_dataset(args.data, tuple(args.expected_videos))
        print(json.dumps(report['splits'], indent=2))
        if report['shared_background_images']:
            print(f'Note: {report["shared_background_images"]} identical empty-background images occur across splits; consider reducing redundant negatives.')
        if args.command == 'train':
            train(args, report)
        elif args.command == 'test':
            evaluate_test(args, report)
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(1, f'Error: {exc}\n')


if __name__ == '__main__':
    main()
