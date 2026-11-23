"""Pair one CVAT video-task YOLO export with its ORIGINAL video.

CVAT task exports name frames by zero-based ORIGINAL frame index, including
Frame step and Start frame. Never multiply the exported number by Frame step.
Project exports may add task offsets and are not supported: export each TASK.
Requires: opencv-python-headless, PyYAML. Does not import the Linux web service.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import zipfile


FRAME_NAME = re.compile(r'frame_(\d+)')


def frame_number(name):
    match = FRAME_NAME.fullmatch(PurePosixPath(name).stem)
    if not match:
        raise ValueError(f'Expected frame_000000 naming from a VIDEO TASK: {name}')
    return int(match[1])


def validate_label(text):
    """Only one-class, axis-aligned detection exports; never discard extra fields."""
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or fields[0] != '0':
            raise ValueError('Expected class 0 and four coordinates. Export Ultralytics YOLO Detection, not Track/Segmentation.')
        x, y, w, h = map(float, fields[1:])
        if (not all(math.isfinite(v) for v in (x, y, w, h))
                or not 0 <= x <= 1 or not 0 <= y <= 1
                or not 0 < w <= 1 or not 0 < h <= 1
                or min(x-w/2, y-h/2) < -1e-5
                or max(x+w/2, y+h/2) > 1+1e-5):
            raise ValueError('Invalid normalized bounding box; fix it in CVAT.')
    return text.strip()+'\n' if text.strip() else ''


def read_export(path):
    import yaml
    frames = {}
    with zipfile.ZipFile(path) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        configs = [m for m in members if PurePosixPath(m.filename).name == 'data.yaml']
        if len(configs) != 1:
            raise ValueError('Expected one data.yaml. Export one task as Ultralytics YOLO Detection 1.0.')
        config = yaml.safe_load(archive.read(configs[0]))
        names = config.get('names') if isinstance(config, dict) else None
        if names not in (["coke_cap"], {0: "coke_cap"}):
            raise ValueError('This tool expects exactly one class named coke_cap (class 0).')
        for member in members:
            name = PurePosixPath(member.filename)
            if name.suffix.lower() != '.txt' or 'labels' not in name.parts:
                continue
            index = frame_number(name)
            if index in frames:
                raise ValueError('Duplicate frame numbers. Use a single TASK export, not a project export.')
            frames[index] = validate_label(archive.read(member).decode('utf-8-sig'))
        # The exported image lists also identify background frames that have no
        # label file. Do not invent negatives for unlisted/missing video frames.
        for member in members:
            name = PurePosixPath(member.filename)
            if name.suffix.lower() != '.txt' or 'labels' in name.parts:
                continue
            for line in archive.read(member).decode('utf-8-sig').splitlines():
                image = PurePosixPath(line.strip())
                if image.suffix.lower() in ('.jpg', '.jpeg', '.png'):
                    frames.setdefault(frame_number(image), '')
    if not frames:
        raise ValueError('No frame labels or image lists found in the ZIP.')
    return dict(sorted(frames.items()))


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as file:
        for chunk in iter(lambda: file.read(1024*1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def write_image(cv2, path, image):
    ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise ValueError(f'Could not encode {path.name}')
    path.write_bytes(encoded.tobytes())  # Works with Korean Windows paths.


def prepare(video, labels_zip, output, split, prefix):
    import cv2
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', prefix):
        raise ValueError('Prefix must contain only letters, digits, - or _.')
    if split not in ('train', 'val', 'test'):
        raise ValueError('Split must be train, val or test.')
    frames = read_export(labels_zip)
    video = Path(video).resolve(strict=True)
    output = Path(output).resolve()
    fingerprint = sha256(video)
    config_text = ('path: '+json.dumps(output.as_posix(), ensure_ascii=False)
                   +'\ntrain: images/train\nval: images/val\ntest: images/test\n'
                   +'names:\n  0: coke_cap\n')
    config_file = output/'data.yaml'
    if config_file.exists() and config_file.read_text(encoding='utf-8') != config_text:
        raise ValueError('Existing data.yaml differs; use a new dataset directory.')
    for manifest in (output/'sources').glob('*.json'):
        source = json.loads(manifest.read_text(encoding='utf-8'))
        if source['prefix'] == prefix or source['video_sha256'] == fingerprint:
            raise ValueError('This prefix or video is already included. Do not reuse a video across splits.')
    destinations = {}
    for index in frames:
        stem = f'{prefix}_frame_{index:06d}'
        destinations[index] = (Path('images')/split/(stem+'.jpg'),
                               Path('labels')/split/(stem+'.txt'))
    preview_ids = sorted(set((min(frames), list(frames)[len(frames)//2], max(frames))))
    preview_paths = {i: Path('previews')/(f'{prefix}_frame_{i:06d}.jpg') for i in preview_ids}
    manifest_path = Path('sources')/(prefix+'.json')
    planned = [p for pair in destinations.values() for p in pair]+list(preview_paths.values())+[manifest_path]
    if any((output/p).exists() for p in planned):
        raise ValueError('Output files already exist; refusing to overwrite them.')
    output.mkdir(parents=True, exist_ok=True)
    # Decode sequentially from frame zero. FPS-based sampling and keyframe seeks
    # can select a different image from the one that CVAT labeled.
    with tempfile.TemporaryDirectory(prefix='.cvat-staging-', dir=output) as temporary:
        stage = Path(temporary)
        capture = cv2.VideoCapture(str(video))
        try:
            if not capture.isOpened():
                raise ValueError('Cannot open the original video.')
            for index in range(max(frames)+1):
                ok, image = capture.read()
                if not ok:
                    raise ValueError(f'Video ended before requested original frame {index}. Check the video and TASK export.')
                if index not in frames:
                    continue
                image_path, label_path = destinations[index]
                for relative in (image_path, label_path):
                    (stage/relative).parent.mkdir(parents=True, exist_ok=True)
                write_image(cv2, stage/image_path, image)
                (stage/label_path).write_text(frames[index], encoding='utf-8')
                if index in preview_paths:
                    preview = image.copy()
                    height, width = preview.shape[:2]
                    for line in frames[index].splitlines():
                        _, x, y, w, h = map(float, line.split())
                        a = (round((x-w/2)*width), round((y-h/2)*height))
                        b = (round((x+w/2)*width), round((y+h/2)*height))
                        cv2.rectangle(preview, a, b, (0, 255, 0), 2)
                    cv2.putText(preview, f'{prefix} | original frame {index}', (12, 25),
                                cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 255, 0), 2)
                    relative = preview_paths[index]
                    (stage/relative).parent.mkdir(parents=True, exist_ok=True)
                    write_image(cv2, stage/relative, preview)
        finally:
            capture.release()
        manifest = dict(prefix=prefix, split=split, video=str(video),
                        video_sha256=fingerprint, labels_zip_sha256=sha256(labels_zip),
                        frame_basis='zero_based_original_video_frame_number_from_task_export',
                        frames=list(frames), images=len(frames),
                        background_images=sum(not label for label in frames.values()))
        (stage/manifest_path).parent.mkdir(parents=True, exist_ok=True)
        (stage/manifest_path).write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
        for relative in planned:
            (output/relative).parent.mkdir(parents=True, exist_ok=True)
            with (stage/relative).open('rb') as source, (output/relative).open('xb') as target:
                shutil.copyfileobj(source, target)
        if not config_file.exists():
            config_file.write_text(config_text, encoding='utf-8')
    print(f'Prepared {len(frames)} image/label pairs for {split}: {output}')
    print(f'Open {output / "previews"} and check that the green boxes enclose the cap.')
    print('Training requires train and val data. Add the other videos separately.')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--labels-zip', type=Path, required=True, help='One TASK export, never a PROJECT export')
    parser.add_argument('--output', type=Path, default=Path('recordings/coke_cap/dataset'))
    parser.add_argument('--split', choices=('train', 'val', 'test'), required=True)
    parser.add_argument('--prefix', required=True, help='Unique video ID, e.g. clip01')
    args = parser.parse_args()
    try:
        prepare(args.video, args.labels_zip, args.output, args.split, args.prefix)
    except (ValueError, OSError, zipfile.BadZipFile, ImportError) as exc:
        parser.exit(1, f'Error: {exc}\n')


if __name__ == '__main__':
    main()
