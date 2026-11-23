"""Image point -> (bearing, range) around the air-conditioner outlet.

Two interchangeable geometries:

* ``ImagePolarGeometry`` – the v1 behaviour: angle around an image origin, range in
  normalised image units (fraction of the diagonal). No calibration required.
* ``FloorHomographyGeometry`` – 4+ clicked floor points -> metric floor plane with
  the unit at (0, 0). Removes perspective distortion of a tilted camera, so sector
  boundaries are straight lines on the floor instead of on the image.

Both return bearing in degrees with S1 centred on 0 deg, increasing counterclockwise
seen from above, so the sector policy is geometry-agnostic.
"""
import json
import math
from pathlib import Path


class ImagePolarGeometry:
    name = 'image_polar'

    def __init__(self, origin=(.5, .5), offset_deg=0.):
        if not all(0 <= v <= 1 for v in origin):
            raise ValueError('Origin must be normalised to [0, 1]')
        self.origin, self.offset = tuple(origin), offset_deg

    def locate(self, point, size):
        width, height = size
        dx = point[0]-self.origin[0]*width
        dy = self.origin[1]*height-point[1]
        bearing = (math.degrees(math.atan2(dy, dx))-self.offset) % 360
        return bearing, math.hypot(dx, dy)/math.hypot(width, height)

    @property
    def range_unit(self):
        return 'diagonal_fraction'


def _solve(matrix, vector):
    """Gaussian elimination with partial pivoting (tiny systems only)."""
    n = len(vector)
    a = [row[:]+[vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            raise ValueError('Degenerate calibration points (collinear or duplicated)')
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(n):
            if r != col:
                factor = a[r][col]/a[col][col]
                a[r] = [x-factor*y for x, y in zip(a[r], a[col])]
    return [a[i][n]/a[i][i] for i in range(n)]


def fit_homography(image_points, floor_points):
    """Least-squares DLT with h33 = 1 (normal equations); needs >= 4 point pairs."""
    if len(image_points) != len(floor_points) or len(image_points) < 4:
        raise ValueError('Need at least four matching image/floor points')
    rows, rhs = [], []
    for (u, v), (x, y) in zip(image_points, floor_points):
        rows.append([u, v, 1, 0, 0, 0, -u*x, -v*x])
        rhs.append(x)
        rows.append([0, 0, 0, u, v, 1, -u*y, -v*y])
        rhs.append(y)
    ata = [[sum(r[i]*r[j] for r in rows) for j in range(8)] for i in range(8)]
    atb = [sum(r[i]*b for r, b in zip(rows, rhs)) for i in range(8)]
    h = _solve(ata, atb)
    return [h[0:3], h[3:6], [h[6], h[7], 1.]]


def apply_homography(h, point):
    u, v = point
    w = h[2][0]*u+h[2][1]*v+h[2][2]
    if abs(w) < 1e-12:
        raise ValueError('Point maps to infinity')
    return ((h[0][0]*u+h[0][1]*v+h[0][2])/w, (h[1][0]*u+h[1][1]*v+h[1][2])/w)


class FloorHomographyGeometry:
    """Calibration JSON::

        {"image_size": [1280, 720],
         "image_points": [[u, v], ...],          # pixels at image_size
         "floor_points_m": [[x, y], ...],        # metres, unit at (0,0), +x = S1 centre
         "offset_deg": 0}
    """
    name = 'floor_homography'

    def __init__(self, image_points, floor_points, image_size, offset_deg=0.):
        self.size = tuple(image_size)
        self.h = fit_homography(image_points, floor_points)
        self.offset = offset_deg
        self.rms_error_m = math.sqrt(sum(
            math.dist(apply_homography(self.h, p), q)**2 for p, q in zip(image_points, floor_points))/len(image_points))

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text())
        return cls(data['image_points'], data['floor_points_m'], data['image_size'], data.get('offset_deg', 0.))

    def floor(self, point, size):
        # Rescale if the processing resolution differs from the calibration resolution.
        sx, sy = self.size[0]/size[0], self.size[1]/size[1]
        return apply_homography(self.h, (point[0]*sx, point[1]*sy))

    def locate(self, point, size):
        x, y = self.floor(point, size)
        return (math.degrees(math.atan2(y, x))-self.offset) % 360, math.hypot(x, y)

    @property
    def range_unit(self):
        return 'm'


def range_from_bbox(bbox, *, focal_px, object_size_m):
    """Pinhole slant range from apparent size; robust to partial occlusion via max side."""
    side = max(bbox[2], bbox[3])
    if side <= 0 or focal_px <= 0 or object_size_m <= 0:
        return None
    return focal_px*object_size_m/side


def focal_px_from_fov(width_px, horizontal_fov_deg):
    return width_px/2/math.tan(math.radians(horizontal_fov_deg)/2)
