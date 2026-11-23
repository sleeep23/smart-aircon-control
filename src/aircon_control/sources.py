"""Frame source adapters; time is seconds since the first observation."""
import csv
from dataclasses import dataclass
import math
from pathlib import Path
import time


@dataclass
class Frame:
    index: int
    time_s: float
    image: object


class VideoSource:
    def __init__(self, video, timestamps=None):
        import cv2
        self.capture = cv2.VideoCapture(str(video))
        if not self.capture.isOpened():
            raise ValueError('Cannot open video')
        self.fps = self.capture.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(self.fps) or self.fps <= 0:
            self.close()
            raise ValueError('Invalid video FPS')
        self.times = None
        try:
            path = Path(timestamps) if timestamps else Path(video).with_name('rgb_timestamps.csv')
            if path.exists():
                with path.open() as file:
                    rows = list(csv.DictReader(file))
                if not rows or any(int(r['frame_index']) != i for i, r in enumerate(rows)):
                    raise ValueError('Invalid frame indexes')
                ns = [int(r['read_end_monotonic_ns']) for r in rows]
                if any(b <= a for a, b in zip(ns, ns[1:])):
                    raise ValueError('Invalid observation times')
                self.times = [(n-ns[0])/1e9 for n in ns]
            elif timestamps:
                raise FileNotFoundError(path)
        except Exception:
            self.close()
            raise

    def __iter__(self):
        index = 0
        while True:
            ok, image = self.capture.read()
            if not ok:
                break
            if self.times is not None and index >= len(self.times):
                raise ValueError('More video frames than timestamps')
            yield Frame(index, self.times[index] if self.times is not None else index/self.fps, image)
            index += 1
        if self.times is not None and index != len(self.times):
            raise ValueError('Frame/timestamp count mismatch')

    def close(self):
        self.capture.release()


class PiCameraSource:
    def __init__(self, seconds=30):
        from picamera2 import Picamera2
        self.seconds = seconds
        self.camera = Picamera2(0)
        try:
            self.camera.configure(self.camera.create_video_configuration(
                main={'size': (1280, 720), 'format': 'RGB888'},
                sensor={'output_size': (2304, 1296), 'bit_depth': 10},
                controls={'FrameRate': 15}, buffer_count=4))
            self.camera.set_controls({'ScalerCrop': tuple(self.camera.camera_controls['ScalerCrop'][1])})
            self.camera.start()
            time.sleep(2)
        except Exception:
            self.camera.close()
            raise

    def __iter__(self):
        start, first, index = time.monotonic(), None, 0
        while self.seconds is None or time.monotonic()-start < self.seconds:
            request = self.camera.capture_request()
            now = time.monotonic()
            try:
                image = request.make_array('main')
            finally:
                request.release()
            first = now if first is None else first
            yield Frame(index, now-first, image)
            index += 1

    def close(self):
        self.camera.stop()
        self.camera.close()


class WebcamSource:
    """USB/laptop camera through OpenCV (Pi-less live runs); time = monotonic since first frame."""
    def __init__(self, index=0, seconds=None, width=1280, height=720, fps=15):
        import cv2
        self.seconds = seconds
        self.capture = cv2.VideoCapture(index)
        if not self.capture.isOpened():
            raise ValueError(f'Cannot open camera {index}')
        self.capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self.capture.set(cv2.CAP_PROP_FPS, fps)
        self.capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # latest frame, not a backlog

    def __iter__(self):
        start, first, index = time.monotonic(), None, 0
        while self.seconds is None or time.monotonic()-start < self.seconds:
            ok, image = self.capture.read()
            now = time.monotonic()
            if not ok:
                raise ValueError('Camera read failed')
            first = now if first is None else first
            yield Frame(index, now-first, image)
            index += 1

    def close(self):
        self.capture.release()
