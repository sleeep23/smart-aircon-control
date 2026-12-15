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
    captured_at_s: float | None = None  # common host monotonic clock; live fusion only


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
            yield Frame(index, now-first, image, now)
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
            yield Frame(index, now-first, image, now)
            index += 1

    def close(self):
        self.capture.release()


def _upsample_c(frame, factor):
    import cv2
    import numpy as np
    frame = np.asarray(frame, dtype='float32')
    if factor == 1:
        return frame
    # Linear interpolation keeps peaks physical (no bicubic overshoot above the hottest pixel).
    return cv2.resize(frame, None, fx=factor, fy=factor, interpolation=cv2.INTER_LINEAR)


class ThermalNpzSource:
    """Replay of a recorded MLX90640 session (``temperature_c`` + ``read_end_monotonic_ns``).

    Frames are 2-D degC arrays, upsampled so the tracker and overlay work in a
    320x240 canvas. No RGB pixels exist anywhere in this path.
    """
    def __init__(self, path, upsample=10):
        from .thermal import load_npz
        self.times, self.temps = load_npz(path)
        self.upsample = upsample

    def __iter__(self):
        for index, (t, frame) in enumerate(zip(self.times, self.temps)):
            yield Frame(index, float(t), _upsample_c(frame, self.upsample))

    def close(self):
        pass


THERMAL_SHAPE = (24, 32)


def parse_thermal_line(line, shape=THERMAL_SHAPE):
    """``T,<768 comma-separated degC>`` (row-major 24x32) -> array, else None."""
    import numpy as np
    text = line.decode('ascii', 'replace') if isinstance(line, bytes) else line
    text = text.strip()
    if not text.startswith('T,'):
        return None
    values = text[2:].split(',')
    if len(values) != shape[0]*shape[1]:
        return None
    try:
        frame = np.array([float(v) for v in values], dtype='float32').reshape(shape)
    except ValueError:
        return None
    return frame if np.isfinite(frame).all() and (-40 < frame).all() and (frame < 300).all() else None


class ThermalSerialSource:
    """Live MLX90640 frames streamed over USB serial as ``T,<768 values>`` lines.

    The MLX90640 driver needs ~20 KB RAM, so the streaming board is an ESP32 /
    RP2040 class microcontroller, not an Uno. Malformed lines are skipped.
    """
    def __init__(self, port, baudrate=460800, upsample=10, seconds=None, lines=None):
        self.upsample, self.seconds = upsample, seconds
        if lines is not None:
            self.serial, self.lines = None, lines  # injected for tests
        else:
            try:
                import serial
            except ImportError as exc:
                raise ValueError('Install serial support with: python -m pip install -e ".[arduino]"') from exc
            self.serial = serial.Serial(port, baudrate, timeout=2)
            self.lines = iter(self.serial.readline, b'')

    def __iter__(self):
        start, first, index = time.monotonic(), None, 0
        for line in self.lines:
            if self.seconds is not None and time.monotonic()-start >= self.seconds:
                break
            frame = parse_thermal_line(line)
            if frame is None:
                continue
            now = time.monotonic()
            first = now if first is None else first
            yield Frame(index, now-first, _upsample_c(frame, self.upsample), now)
            index += 1

    def close(self):
        if self.serial is not None:
            self.serial.close()
