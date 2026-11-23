"""Low-resolution thermal camera (MLX90640, 32x24) as a *verification* sensor.

The thermal camera is too coarse to track people, and it sees surfaces, not air
(mentor feedback). But a hot-water PET bottle *is* a surface, so it is the right
instrument for the cooling experiment:

* ``roi_series``   – mean/max temperature of a bottle ROI over time
* ``newton_fit``   – fit T(t) = T_amb + (T0 - T_amb) * exp(-k t); k [1/min] is the
  cooling-rate constant. Comparing k for the aimed bottle vs a control bottle (or
  aimed vs louver-off) is a quantitative "did the airflow reach it" result that
  needs no wind sensor and no Raspberry Pi at analysis time.
* ``hotspots``     – warm-blob centroids (upsampled), usable as a weak person prior
  or to cross-check RGB detections after ``map_rgb_box`` alignment.

CLI::

    python -m aircon_control.thermal recordings/<session>/thermal/thermal_raw.npz \
        --roi aimed 10 8 14 12 --roi control 20 8 24 12 --ambient 24
"""
import argparse
import json
import math
from pathlib import Path


def load_npz(path):
    import numpy as np
    data = np.load(path)
    temps = data['temperature_c'].astype('float32')
    ns = data['read_end_monotonic_ns'].astype('int64')
    times = (ns-ns[0])/1e9
    return times, temps


def roi_series(temps, roi, stat='mean'):
    """roi = (x1, y1, x2, y2) in thermal pixels (exclusive end). Ignores NaN pixels."""
    import numpy as np
    x1, y1, x2, y2 = roi
    patch = temps[:, y1:y2, x1:x2].reshape(len(temps), -1)
    return np.nanmax(patch, axis=1) if stat == 'max' else np.nanmean(patch, axis=1)


def newton_fit(times, values, ambient=None):
    """Return dict(k_per_min, t0_c, ambient_c, r2). Linear fit of ln(T - T_amb).

    If ``ambient`` is unknown, it is grid-searched below the minimum reading.
    """
    import numpy as np
    t = np.asarray(times, dtype=float)
    y = np.asarray(values, dtype=float)
    ok = np.isfinite(y)
    t, y = t[ok], y[ok]
    if len(t) < 3:
        raise ValueError('Need at least three finite samples')

    def fit(amb):
        excess = y-amb
        if np.any(excess <= 0):
            return None
        slope, intercept = np.polyfit(t, np.log(excess), 1)
        pred = amb+np.exp(intercept+slope*t)
        ss_res = float(np.sum((y-pred)**2))
        ss_tot = float(np.sum((y-y.mean())**2)) or 1e-12
        return dict(k_per_min=float(-slope*60), t0_c=float(amb+math.exp(intercept)), ambient_c=float(amb),
                    r2=float(1-ss_res/ss_tot))

    if ambient is not None:
        result = fit(ambient)
        if result is None:
            raise ValueError('Ambient must be below every reading')
        return result
    candidates = [fit(a) for a in np.linspace(y.min()-30, y.min()-.2, 120)]
    return max((c for c in candidates if c), key=lambda c: c['r2'])


def hotspots(frame, *, above_c=None, upsample=8, min_pixels=2):
    """Warm blobs in a single thermal frame -> list of (x, y, peak_c) in thermal px."""
    import cv2
    import numpy as np
    frame = np.nan_to_num(frame, nan=float(np.nanmedian(frame)))
    threshold = above_c if above_c is not None else float(np.median(frame)+3)
    big = cv2.resize(frame, None, fx=upsample, fy=upsample, interpolation=cv2.INTER_LINEAR)  # no overshoot: peak stays physical
    mask = (big > threshold).astype('uint8')
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask)
    out = []
    for i in range(1, count):
        if stats[i, cv2.CC_STAT_AREA] < min_pixels*upsample*upsample:
            continue
        cx, cy = centroids[i]
        out.append((cx/upsample, cy/upsample, float(big[labels == i].max())))
    return sorted(out, key=lambda h: -h[2])


def map_rgb_box(bbox, rgb_size, thermal_size=(32, 24), affine=None):
    """RGB bbox (x, y, w, h) -> thermal ROI. ``affine`` = 2x3 from a 3-point calibration
    (e.g. hot bottle visible in both cameras); default assumes aligned optical axes."""
    x, y, w, h = bbox
    corners = [(x, y), (x+w, y+h)]
    sx, sy = thermal_size[0]/rgb_size[0], thermal_size[1]/rgb_size[1]
    mapped = []
    for u, v in corners:
        if affine:
            u, v = (affine[0][0]*u+affine[0][1]*v+affine[0][2], affine[1][0]*u+affine[1][1]*v+affine[1][2])
        else:
            u, v = u*sx, v*sy
        mapped.append((u, v))
    x1, x2 = sorted(int(max(0, min(thermal_size[0], m[0]))) for m in mapped)
    y1, y2 = sorted(int(max(0, min(thermal_size[1], m[1]))) for m in mapped)
    return (x1, y1, max(x2, x1+1), max(y2, y1+1))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('npz', type=Path)
    parser.add_argument('--roi', nargs=5, action='append', metavar=('NAME', 'X1', 'Y1', 'X2', 'Y2'), required=True)
    parser.add_argument('--ambient', type=float)
    parser.add_argument('--stat', choices=['mean', 'max'], default='mean')
    args = parser.parse_args()
    times, temps = load_npz(args.npz)
    import numpy as np
    # Background (room surfaces) median is a physically sensible ambient when none is given.
    ambient = args.ambient if args.ambient is not None else float(np.nanmedian(temps[0]))
    report = dict(source=str(args.npz), frames=len(times), span_s=float(times[-1]), ambient_c=ambient, rois={},
                  note='Use >= 5 min recordings; k is only comparable between ROIs of the same run.')
    for name, *box in args.roi:
        series = roi_series(temps, tuple(int(v) for v in box), args.stat)
        try:
            fit = newton_fit(times, series, ambient)
        except ValueError as exc:
            fit = dict(error=str(exc))
        report['rois'][name] = dict(box=[int(v) for v in box], start_c=float(series[0]), end_c=float(series[-1]),
                                    delta_c=float(series[-1]-series[0]), fit=fit)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
