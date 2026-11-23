"""Latency instrumentation and compute-saving schedulers for the vision loop.

* ``StageTimer``  – per-frame stage breakdown (capture age, detect, depth, policy...)
* ``LatencyStats`` – rolling p50/p95/max for the dashboard and offline reports
* ``RoiPlanner``   – after lock-on, run the detector only on a crop around the
  predicted tracks (smaller tensor, same pixel scale) and do a full-frame pass every
  ``full_every`` frames or whenever a track is coasting/lost
* ``EveryN``       – throttle expensive optional models (depth) to every N frames
"""
from collections import deque
import math
import time


class StageTimer:
    def __init__(self):
        self.stages = {}
        self._start = time.perf_counter()
        self._last = self._start

    def mark(self, name):
        now = time.perf_counter()
        self.stages[name] = round((now-self._last)*1000, 3)
        self._last = now

    def total_ms(self):
        return round((self._last-self._start)*1000, 3)

    def as_dict(self):
        return dict(stages_ms=dict(self.stages), total_ms=self.total_ms())


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered)-1)*q
    low, high = math.floor(position), math.ceil(position)
    return ordered[low]+(ordered[high]-ordered[low])*(position-low)


class LatencyStats:
    def __init__(self, window=300):
        self.samples = {}
        self.window = window

    def add(self, stages_ms):
        for name, value in stages_ms.items():
            self.samples.setdefault(name, deque(maxlen=self.window)).append(value)

    def summary(self):
        return {name: dict(n=len(v), p50=percentile(list(v), .5), p95=percentile(list(v), .95), max=max(v))
                for name, v in self.samples.items()}


class EveryN:
    def __init__(self, n):
        if type(n) is not int or n < 1:
            raise ValueError('n must be a positive integer')
        self.n, self.count = n, -1

    def due(self):
        self.count += 1
        return self.count % self.n == 0


class RoiPlanner:
    """Decide full-frame vs region-of-interest inference.

    The crop is the union of predicted track boxes, padded by ``margin`` (fraction of
    box size) plus the distance a target can travel in ``lookahead_s``; it is then
    expanded to at least ``min_fraction`` of the frame and aligned to ``align`` px.
    """

    def __init__(self, *, full_every=10, margin=1.5, lookahead_s=.3, min_fraction=.35, align=32):
        if full_every < 1 or margin < 0 or not 0 < min_fraction <= 1:
            raise ValueError('Invalid ROI parameters')
        self.full_every, self.margin, self.lookahead = full_every, margin, lookahead_s
        self.min_fraction, self.align = min_fraction, align
        self.since_full = math.inf

    def plan(self, tracks, size, timestamp):
        width, height = size
        need_full = (not tracks or self.since_full+1 >= self.full_every
                     or any(t.state != 'confirmed' for t in tracks))
        if need_full:
            self.since_full = 0
            return None
        self.since_full += 1
        x1 = y1 = math.inf
        x2 = y2 = -math.inf
        for track in tracks:
            cx, cy = track.predict(timestamp)
            w, h = track.bbox[2], track.bbox[3]
            travel = math.hypot(*track.velocity)*self.lookahead
            pad_x, pad_y = w*(.5+self.margin)+travel, h*(.5+self.margin)+travel
            x1, y1 = min(x1, cx-pad_x), min(y1, cy-pad_y)
            x2, y2 = max(x2, cx+pad_x), max(y2, cy+pad_y)
        min_w, min_h = width*self.min_fraction, height*self.min_fraction
        if x2-x1 < min_w:
            grow = (min_w-(x2-x1))/2
            x1, x2 = x1-grow, x2+grow
        if y2-y1 < min_h:
            grow = (min_h-(y2-y1))/2
            y1, y2 = y1-grow, y2+grow
        x1, y1 = max(0, int(x1)//self.align*self.align), max(0, int(y1)//self.align*self.align)
        x2, y2 = min(width, math.ceil(x2/self.align)*self.align), min(height, math.ceil(y2/self.align)*self.align)
        if (x2-x1)*(y2-y1) >= .8*width*height:
            self.since_full = 0
            return None  # crop would not save anything
        return (x1, y1, x2, y2)
