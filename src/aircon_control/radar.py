"""24 GHz radar input (HLK-LD2450): people as floor coordinates, no image at all.

Spec: docs/specs/radar-input.md. Chain::

    serial bytes -> parse_ld2450 -> sensor (x right, y forward) [m]
    -> RadarMount -> unit floor (X toward S1 centre, CCW) [m]
    -> FloorCanvas pixels -> RadarDetector -> tracker -> ZonePolicyV2 (CanvasFloorGeometry)

The canvas exists only so the pixel-space tracker and overlay can be reused; its
centre is the indoor unit, so it lines up with ImagePolarGeometry(origin=(.5, .5)).
Frame format and sign encoding follow the LD2450 datasheet and must be re-checked
on a real module (spec section 9).
"""
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import time

from .core import Detection

HEADER, TAIL, FRAME_LEN = b'\xaa\xff\x03\x00', b'\x55\xcc', 30


def _signed(raw):
    """LD2450: MSB 1 = positive, 0 = negative; magnitude in the low 15 bits."""
    return raw-0x8000 if raw & 0x8000 else -raw


def parse_ld2450(buffer, *, max_range_m=6.):
    """bytes -> (frames, remainder). Each frame = [(x_m, y_m, speed_m_s), ...] in sensor coordinates."""
    data, frames = bytes(buffer), []
    i = 0
    while True:
        start = data.find(HEADER, i)
        if start < 0:
            # keep only a trailing partial header (a prefix of HEADER)
            for n in range(len(HEADER)-1, 0, -1):
                if data.endswith(HEADER[:n]) and len(data)-n >= i:
                    return frames, data[-n:]
            return frames, b''
        if len(data)-start < FRAME_LEN:
            return frames, data[start:]
        frame = data[start:start+FRAME_LEN]
        if frame[-2:] != TAIL:
            i = start+1  # resynchronise on the next header
            continue
        targets = []
        for k in range(3):
            chunk = frame[4+8*k:12+8*k]
            if not any(chunk):
                continue
            x, y, speed = (_signed(int.from_bytes(chunk[o:o+2], 'little')) for o in (0, 2, 4))
            x_m, y_m = x/1000, y/1000
            if y_m <= 0 or math.hypot(x_m, y_m) > max_range_m:
                continue
            targets.append((x_m, y_m, speed/100))
        frames.append(targets)
        i = start+FRAME_LEN


def encode_ld2450(targets):
    """Inverse of parse_ld2450 for tests/replay tooling: [(x_mm, y_mm, speed_cm_s)] (<= 3) -> 30 bytes."""
    def enc(v):
        v = int(round(v))
        return (0x8000 | v if v >= 0 else -v).to_bytes(2, 'little')
    body = b''
    for k in range(3):
        if k < len(targets):
            x, y, s = targets[k]
            body += enc(x)+enc(y)+enc(s)+(0).to_bytes(2, 'little')
        else:
            body += bytes(8)
    return HEADER+body+TAIL


@dataclass
class RadarMount:
    """Sensor pose relative to the indoor unit (floor metres, bearings CCW from S1 centre)."""
    position_m: tuple = (0., 0.)
    facing_deg: float = 0.

    def to_floor(self, x_s, y_s):
        r = math.hypot(x_s, y_s)
        theta = math.radians(self.facing_deg-math.degrees(math.atan2(x_s, y_s)))
        return (self.position_m[0]+r*math.cos(theta), self.position_m[1]+r*math.sin(theta))


@dataclass
class FloorCanvas:
    extent_m: float = 6.
    px_per_m: float = 50.

    @property
    def size(self):
        side = int(round(2*self.extent_m*self.px_per_m))
        return (side, side)

    def to_px(self, x, y):
        w, h = self.size
        return (w/2+x*self.px_per_m, h/2-y*self.px_per_m)

    def to_m(self, u, v):
        w, h = self.size
        return ((u-w/2)/self.px_per_m, (h/2-v)/self.px_per_m)

    def normalised(self, x, y):
        u, v = self.to_px(x, y)
        w, h = self.size
        return (u/w, v/h)


@dataclass
class RadarScan:
    """Stands in for a camera image in Frame.image: targets on the floor, no pixels."""
    targets: list
    canvas: FloorCanvas = field(default_factory=FloorCanvas)

    @property
    def shape(self):
        w, h = self.canvas.size
        return (h, w)

    @property
    def ndim(self):
        return 0  # not an array; privacy.to_bgr renders it as a schematic


class CanvasFloorGeometry:
    """Canvas pixels -> (bearing, range in metres) around the unit at the canvas centre."""
    name = 'canvas_floor'

    def __init__(self, canvas, offset_deg=0.):
        self.canvas, self.offset = canvas, offset_deg

    def _scale(self, point, size):
        w, h = self.canvas.size
        return (point[0]*w/size[0], point[1]*h/size[1])

    def floor(self, point, size):
        return self.canvas.to_m(*self._scale(point, size))

    def locate(self, point, size):
        x, y = self.floor(point, size)
        return (math.degrees(math.atan2(y, x))-self.offset) % 360, math.hypot(x, y)

    @property
    def range_unit(self):
        return 'm'


class RadarDetector:
    def __init__(self, person_size_m=.5, score=.9):
        self.person_size_m, self.score = person_size_m, score
        self.metadata = dict(detector='radar_ld2450', person_size_m=person_size_m)

    def detect(self, scan, imgsz=None):
        if not isinstance(scan, RadarScan):
            raise ValueError('radar_v2 expects RadarScan frames (use a radar source)')
        side = self.person_size_m*scan.canvas.px_per_m
        out = []
        for x, y, _speed in scan.targets:
            u, v = scan.canvas.to_px(x, y)
            out.append(Detection((u, v), (u-side/2, v-side/2, side, side), side*side, self.score))
        return out


def objectives_from_floor_m(data, canvas):
    """``"units": "m"`` objective JSON -> canvas-normalised positions, radii kept in metres."""
    data = dict(data)
    if data.pop('units', None) != 'm':
        return data
    for key in ('heat_sources', 'avoid_zones'):
        items = []
        for item in data.get(key, []):
            item = dict(item)
            item['x'], item['y'] = canvas.normalised(item['x'], item['y'])
            items.append(item)
        data[key] = items
    return data


def _scan(targets_sensor_m, mount, canvas):
    floor = []
    for x, y, speed in targets_sensor_m:
        fx, fy = mount.to_floor(x, y)
        if abs(fx) <= canvas.extent_m and abs(fy) <= canvas.extent_m:
            floor.append((fx, fy, speed))
    return RadarScan(floor, canvas)


class RadarReplaySource:
    """JSONL lines ``{"t": s, "targets": [[x_mm, y_mm, speed_cm_s], ...]}`` in sensor coordinates."""
    def __init__(self, path, mount=None, canvas=None):
        self.path, self.mount, self.canvas = Path(path), mount or RadarMount(), canvas or FloorCanvas()
        if not self.path.is_file():
            raise ValueError(f'Radar replay not found: {self.path}')

    def __iter__(self):
        from .sources import Frame
        previous = None
        with self.path.open() as file:
            for index, line in enumerate(file):
                row = json.loads(line)
                t = float(row['t'])
                if previous is not None and t <= previous:
                    raise ValueError('Replay times must increase')
                previous = t
                targets = [(x/1000, y/1000, s/100) for x, y, s in row['targets']]
                yield Frame(index, t, _scan(targets, self.mount, self.canvas))

    def close(self):
        pass


class LD2450Source:
    def __init__(self, port, mount=None, canvas=None, baudrate=256000, seconds=None, stream=None):
        self.mount, self.canvas, self.seconds = mount or RadarMount(), canvas or FloorCanvas(), seconds
        if stream is not None:
            self.serial, self.stream = None, stream  # injected chunks for tests
        else:
            try:
                import serial
            except ImportError as exc:
                raise ValueError('Install serial support with: python -m pip install -e ".[arduino]"') from exc
            self.serial = serial.Serial(port, baudrate, timeout=.5)
            self.stream = iter(lambda: self.serial.read(256), None)

    def __iter__(self):
        from .sources import Frame
        start, first, index, pending = time.monotonic(), None, 0, b''
        for chunk in self.stream:
            if self.seconds is not None and time.monotonic()-start >= self.seconds:
                break
            frames, pending = parse_ld2450(pending+chunk)
            for targets in frames:
                now = time.monotonic()
                first = now if first is None else first
                yield Frame(index, now-first, _scan(targets, self.mount, self.canvas))
                index += 1

    def close(self):
        if self.serial is not None:
            self.serial.close()
