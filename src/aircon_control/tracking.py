"""Multi-target tracker: stable IDs, occlusion coasting and false-positive gating.

Pure Python (no numpy) so it runs anywhere the policy runs. Detections are the
same ``core.Detection`` objects the single-target policy consumes.

Track life cycle::

    tentative --(min_hits within confirm window)--> confirmed
    confirmed --(missed)--> coasting (constant-velocity prediction, max coast_s)
    coasting  --(matched)--> confirmed
    coasting  --(coast_s exceeded)--> deleted
    tentative --(missed once)--> deleted   (kills one-frame false positives)
"""
from dataclasses import dataclass, field
import math


@dataclass
class Track:
    id: int
    center: tuple[float, float]
    bbox: tuple[float, float, float, float]
    score: float
    first_seen: float
    last_seen: float
    velocity: tuple[float, float] = (0., 0.)
    hits: int = 1
    state: str = 'tentative'  # tentative | confirmed | coasting
    range_m: float | None = None
    extra: dict = field(default_factory=dict)

    def predict(self, timestamp):
        dt = max(0., timestamp-self.last_seen)
        return (self.center[0]+self.velocity[0]*dt, self.center[1]+self.velocity[1]*dt)

    def as_dict(self, timestamp):
        return dict(track_id=self.id, state=self.state, center_px=list(self.predict(timestamp)),
                    observed_center_px=list(self.center), bbox_xywh=list(self.bbox),
                    velocity_px_s=list(self.velocity), score=self.score, hits=self.hits,
                    age_s=timestamp-self.first_seen, since_seen_s=timestamp-self.last_seen,
                    range_m=self.range_m)


def _iou(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0., min(ax+aw, bx+bw)-max(ax, bx))
    iy = max(0., min(ay+ah, by+bh)-max(ay, by))
    inter = ix*iy
    union = aw*ah+bw*bh-inter
    return inter/union if union > 0 else 0.


class MultiTargetTracker:
    """Greedy cost matching (normalised distance minus IoU) with an alpha-beta filter.

    Greedy matching is optimal enough for <=10 objects and avoids a scipy dependency.
    """

    def __init__(self, *, max_jump_fraction=.2, min_hits=3, confirm_window_s=.6,
                 coast_s=.8, alpha=.6, beta=.2, max_tracks=8, min_score=0.):
        if not 0 < max_jump_fraction <= 1 or min_hits < 1 or coast_s < 0:
            raise ValueError('Invalid tracker parameters')
        if not 0 < alpha <= 1 or not 0 <= beta <= 1 or max_tracks < 1:
            raise ValueError('Invalid filter gains or capacity')
        self.jump, self.min_hits, self.window = max_jump_fraction, min_hits, confirm_window_s
        self.coast, self.alpha, self.beta = coast_s, alpha, beta
        self.max_tracks, self.min_score = max_tracks, min_score
        self.tracks: list[Track] = []
        self.next_id = 1
        self.previous_time = None

    def step(self, timestamp, detections, size):
        if not math.isfinite(timestamp) or (self.previous_time is not None and timestamp <= self.previous_time):
            raise ValueError('Timestamps must be finite and strictly increasing')
        self.previous_time = timestamp
        diagonal = math.hypot(*size)
        detections = [d for d in detections if d.score >= self.min_score]
        pairs = []
        for ti, track in enumerate(self.tracks):
            predicted = track.predict(timestamp)
            for di, det in enumerate(detections):
                distance = math.dist(predicted, det.center)/diagonal
                if distance <= self.jump:
                    pairs.append((distance-.5*_iou(track.bbox, det.bbox), ti, di))
        pairs.sort()
        used_tracks, used_dets = set(), set()
        for _, ti, di in pairs:
            if ti in used_tracks or di in used_dets:
                continue
            used_tracks.add(ti)
            used_dets.add(di)
            self._update(self.tracks[ti], detections[di], timestamp)
        survivors = []
        for ti, track in enumerate(self.tracks):
            if ti not in used_tracks:
                if track.state == 'tentative':
                    continue  # never confirmed: treat as a false positive
                if timestamp-track.last_seen > self.coast:
                    continue
                track.state = 'coasting'
            survivors.append(track)
        self.tracks = survivors
        for di, det in enumerate(detections):
            if di in used_dets or len(self.tracks) >= self.max_tracks:
                continue
            self.tracks.append(Track(self.next_id, det.center, det.bbox, det.score, timestamp, timestamp))
            self.next_id += 1
        return [t for t in self.tracks if t.state != 'tentative']

    def _update(self, track, det, timestamp):
        dt = timestamp-track.last_seen
        predicted = track.predict(timestamp)
        residual = (det.center[0]-predicted[0], det.center[1]-predicted[1])
        track.center = tuple(p+self.alpha*r for p, r in zip(predicted, residual))
        if dt > 0:
            track.velocity = tuple(v+self.beta*r/dt for v, r in zip(track.velocity, residual))
        track.bbox, track.score, track.last_seen = det.bbox, det.score, timestamp
        track.hits += 1
        if track.state == 'tentative':
            if track.hits >= self.min_hits:
                track.state = 'confirmed'
            elif timestamp-track.first_seen > self.window:
                track.hits = 1
                track.first_seen = timestamp
        else:
            track.state = 'confirmed'
