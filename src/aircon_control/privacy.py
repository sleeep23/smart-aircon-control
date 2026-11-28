"""Privacy controls for camera frames: what a preview may show, and nothing else.

Design rule: frames live only inside the vision loop (one latest frame in memory,
never written to disk). Everything downstream -- policy, Arduino, logs -- sees
coordinates and sector commands only. The preview is the one place pixels leave
the vision loop, so it is filtered here.

Preview modes (``--preview``):

* ``pixelate``  (default) the whole frame is reduced to a coarse mosaic before the
  overlay is drawn. It does not depend on detection, so a missed person is still
  unidentifiable.
* ``schematic`` no camera pixels at all: overlay (sectors, boxes, zones) on a flat
  background.
* ``off``       no preview is encoded; ``/stream.mjpg`` answers 404.
* ``full``      raw frame for development and calibration only.

Thermal frames (2-D degC arrays) are rendered as a false-colour image; at
MLX90640 resolution (32x24) they carry no facial detail, which is why
``thermal_v2`` is the privacy-first sensing mode.
"""

PREVIEW_MODES = ('pixelate', 'schematic', 'off', 'full')
DEFAULT_PREVIEW = 'pixelate'
PIXELATE_CELLS = 24  # mosaic cells across the frame width (~53 px blocks at 1280 px)


def check_preview_mode(mode):
    if mode not in PREVIEW_MODES:
        raise ValueError(f'preview must be one of {", ".join(PREVIEW_MODES)}')
    return mode


def render_radar(scan):
    """RadarScan -> schematic BGR canvas: 1 m range rings around the unit and target dots only."""
    import cv2
    import numpy as np
    w, h = scan.canvas.size
    out = np.full((h, w, 3), 40, dtype=np.uint8)
    centre = (w//2, h//2)
    for r in range(1, int(scan.canvas.extent_m)+1):
        cv2.circle(out, centre, int(r*scan.canvas.px_per_m), (70, 70, 70), 1, cv2.LINE_AA)
    for x, y, _speed in scan.targets:
        u, v = scan.canvas.to_px(x, y)
        cv2.circle(out, (int(u), int(v)), max(4, int(.15*scan.canvas.px_per_m)), (200, 200, 200), -1, cv2.LINE_AA)
    return out


def _is_radar(image):
    return hasattr(image, 'targets') and hasattr(image, 'canvas')


def to_bgr(image, *, range_c=(18., 40.)):
    """Camera frame -> 8-bit BGR. 2-D float frames are treated as degC thermal data."""
    import cv2
    import numpy as np
    if _is_radar(image):
        return render_radar(image)
    if image.ndim == 2:
        lo, hi = range_c
        scaled = np.clip((np.nan_to_num(image, nan=lo)-lo)/(hi-lo), 0, 1)
        return cv2.applyColorMap((scaled*255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    return image


def privacy_preview(image, mode, *, cells=PIXELATE_CELLS):
    """Return the image a preview is allowed to show (before the overlay is drawn)."""
    import cv2
    import numpy as np
    check_preview_mode(mode)
    if mode == 'off':
        return None
    if _is_radar(image):
        return render_radar(image)  # coordinates only: nothing to blur
    image = to_bgr(image)
    if mode == 'full':
        return image.copy()
    height, width = image.shape[:2]
    if mode == 'schematic':
        return np.full((height, width, 3), 32, dtype=np.uint8)
    small = cv2.resize(image, (max(1, cells), max(1, round(cells*height/width))), interpolation=cv2.INTER_AREA)
    return cv2.resize(small, (width, height), interpolation=cv2.INTER_NEAREST)


def privacy_state(mode, sensor):
    """Facts the dashboard and reports can show; they describe enforced behaviour."""
    return dict(preview=mode, sensor=sensor, frames_written_to_disk=False,
                frames_retained='latest_only', web_bind='127.0.0.1', downstream='coordinates_and_sector_commands_only')
