"""Loopback browser UI for RGB/thermal click calibration; never opens a servo backend."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlsplit

import cv2
import numpy as np

from .fusion import FusionCalibration, ThermalBuffer, ThermalWorker
from .sources import PiCameraSource, ThermalSerialSource, WebcamSource


class CalibrationSession:
    def __init__(self, rgb_factory, thermal_factory, output, *, max_skew_s=.25, max_error_px=2., load=None):
        self.rgb_factory, self.output = rgb_factory, Path(output)
        self.max_skew, self.max_error = max_skew_s, max_error_px
        self.buffer = ThermalBuffer()
        self.worker = ThermalWorker(thermal_factory, self.buffer)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.rgb = self.source = None
        self.frozen = None
        self.points, self.pending = [], None
        self.calibration, self.error = None, None
        self.thread = threading.Thread(target=self._capture, daemon=True)
        if load:
            self.load(FusionCalibration.load(load).as_dict())

    def start(self):
        self.worker.start()
        self.thread.start()

    def _capture(self):
        try:
            self.source = self.rgb_factory()
            for frame in self.source:
                if self.stop.is_set():
                    break
                if frame.captured_at_s is None:
                    frame.captured_at_s = time.monotonic()
                with self.lock:
                    self.rgb, self.error = frame, None
        except Exception as exc:
            self.error = str(exc)
        finally:
            if self.source:
                self.source.close()

    def _pair(self):
        if self.frozen is not None:
            return self.frozen
        if self.rgb is None:
            raise ValueError(self.error or 'Waiting for RGB frame')
        if time.monotonic()-self.rgb.captured_at_s > 1.:
            raise ValueError(self.error or 'RGB input stale')
        thermal, error = self.buffer.match(self.rgb.captured_at_s, now=time.monotonic(), max_skew_s=self.max_skew, max_age_s=1.)
        if thermal is None:
            raise ValueError(error)
        return self.rgb, thermal

    def load(self, data):
        if data.get('schema_version') != 1 or data.get('kind') != FusionCalibration.kind:
            raise ValueError('Select an RGB/thermal registration JSON, not a floor/servo calibration')
        cal = FusionCalibration(data['rgb_points'], data['thermal_points'], data['rgb_size'], data['thermal_size'],
                                max_error_px=self.max_error)
        matrix = np.asarray(data['matrix'])
        if matrix.shape != (3, 3) or not np.allclose(matrix, cal.matrix, atol=1e-6):
            raise ValueError('Saved transform disagrees with point pairs')
        self.points = [[list(p), list(q)] for p, q in zip(cal.rgb_points, cal.thermal_points)]
        self.calibration, self.pending = cal, None

    def state(self):
        with self.lock:
            try:
                rgb, thermal = self._pair()
                sizes = dict(rgb_size=[rgb.image.shape[1], rgb.image.shape[0]],
                             thermal_size=[thermal.image.shape[1], thermal.image.shape[0]],
                             skew_s=thermal.captured_at_s-rgb.captured_at_s)
                error = self.error
                if self.calibration and (tuple(sizes['rgb_size']) != self.calibration.rgb_size or tuple(sizes['thermal_size']) != self.calibration.thermal_size):
                    error = 'Loaded calibration resolution differs from the current cameras'
            except ValueError as exc:
                sizes, error = {}, str(exc)
            return dict(**sizes, frozen=self.frozen is not None, points=self.points, pending=self.pending,
                        error=error, calibration=self.calibration.as_dict() if self.calibration else None,
                        output=str(self.output))

    def command(self, payload):
        with self.lock:
            action = payload.get('action')
            if action == 'freeze':
                self.frozen = self._pair()
            elif action == 'live':
                self.frozen, self.pending = None, None
            elif action == 'reset':
                self.points, self.pending, self.calibration = [], None, None
            elif action == 'undo':
                if self.pending is not None:
                    self.pending = None
                elif self.points:
                    self.points.pop()
                self.calibration = None
            elif action == 'delete':
                index = payload['index']
                if type(index) is not int or not 0 <= index < len(self.points):
                    raise ValueError('Invalid point number')
                self.points.pop(index)
                self.calibration = None
            elif action == 'point':
                if self.frozen is None:
                    raise ValueError('Freeze a matching frame pair before clicking points')
                rgb, thermal = self.frozen
                side = payload['side']
                if side not in ('rgb', 'thermal'):
                    raise ValueError('Unknown camera')
                if side == 'thermal' and self.pending is None:
                    raise ValueError('Click the RGB point first')
                image = rgb.image if side == 'rgb' else thermal.image
                point = FusionCalibration._points([payload['point']], (image.shape[1], image.shape[0]))[0].tolist()
                if side == 'rgb':
                    self.pending = point
                else:
                    self.points.append([self.pending, point])
                    self.pending = None
                self.calibration = None
            elif action in ('compute', 'save'):
                if self.pending is not None:
                    raise ValueError('Complete or cancel the pending RGB point')
                rgb, thermal = self._pair()
                self.calibration = FusionCalibration([p[0] for p in self.points], [p[1] for p in self.points],
                    (rgb.image.shape[1], rgb.image.shape[0]), (thermal.image.shape[1], thermal.image.shape[0]),
                    max_error_px=self.max_error)
                if action == 'save':
                    self.calibration.save(self.output)
            elif action == 'load':
                self.load(payload['data'])
            else:
                raise ValueError('Unknown calibration action')
            return self.state()

    def image(self, side):
        with self.lock:
            rgb, thermal = self._pair()
            if side == 'rgb':
                image = rgb.image.copy()
            else:
                data = thermal.image
                image = cv2.applyColorMap(cv2.normalize(data, None, 0, 255, cv2.NORM_MINMAX).astype('uint8'), cv2.COLORMAP_INFERNO)
                if side == 'overlay':
                    if self.calibration is None:
                        raise ValueError('Compute a valid transform first')
                    if (rgb.image.shape[1], rgb.image.shape[0]) != self.calibration.rgb_size or (data.shape[1], data.shape[0]) != self.calibration.thermal_size:
                        raise ValueError('Calibration resolution mismatch')
                    warped = cv2.warpPerspective(rgb.image, self.calibration.matrix, (data.shape[1], data.shape[0]))
                    image = cv2.addWeighted(warped, .5, image, .5, 0)
                image = cv2.resize(image, None, fx=10, fy=10, interpolation=cv2.INTER_NEAREST)
            ok, encoded = cv2.imencode('.jpg', image)
            if not ok:
                raise ValueError('Image encoding failed')
            return encoded.tobytes()

    def close(self):
        self.stop.set()
        self.worker.close()
        if self.source:
            self.source.close()
        if self.thread.is_alive():
            self.thread.join(timeout=3)


def make_calibration_server(session, port=8081):
    token = secrets.token_urlsafe(32)
    assets = Path(__file__).with_name('web')/'calibration'

    class Handler(BaseHTTPRequestHandler):
        def valid_host(self):
            return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')

        def reply(self, status, value, mime='application/json'):
            body = json.dumps(value, allow_nan=False).encode() if mime == 'application/json' else value
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self.valid_host():
                return self.reply(403, {'error': 'Loopback host required'})
            path = urlsplit(self.path).path
            try:
                if path == '/api/session':
                    return self.reply(200, {'token': token})
                if path == '/api/state':
                    return self.reply(200, session.state())
                if path in ('/rgb.jpg', '/thermal.jpg', '/overlay.jpg'):
                    return self.reply(200, session.image(path[1:-4]), 'image/jpeg')
                if path in ('/', '/calibration.js', '/calibration.css'):
                    name = 'index.html' if path == '/' else path[1:]
                    mime = {'html': 'text/html; charset=utf-8', 'js': 'text/javascript; charset=utf-8', 'css': 'text/css; charset=utf-8'}[name.split('.')[-1]]
                    return self.reply(200, (assets/name).read_bytes(), mime)
                return self.reply(404, {'error': 'Not found'})
            except (ValueError, OSError) as exc:
                return self.reply(409, {'error': str(exc)})

        def do_POST(self):
            origin = self.headers.get('Origin')
            if not self.valid_host() or self.headers.get('X-Control-Token') != token or (origin is not None and origin != 'http://'+self.headers.get('Host')):
                return self.reply(403, {'error': 'Invalid local calibration session'})
            try:
                if self.path != '/api/calibrate':
                    raise ValueError('Unknown endpoint')
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 65536:
                    raise ValueError('Invalid body size')
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError('Expected JSON object')
                self.reply(200, session.command(payload))
            except (ValueError, TypeError, KeyError, OSError) as exc:
                self.reply(400, {'error': str(exc)})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server


def run(args):
    factory = (lambda: PiCameraSource(None)) if args.picamera else (lambda: WebcamSource(args.camera))
    session = CalibrationSession(factory, lambda: ThermalSerialSource(args.thermal_serial, upsample=1), args.output,
                                 max_skew_s=args.sensor_max_skew_s, max_error_px=args.fusion_max_error_px, load=args.load)
    server = make_calibration_server(session, args.port)
    try:
        session.start()
        print(f'RGB/thermal click calibration: http://127.0.0.1:{server.server_port}', flush=True)
        print('Freeze frames, click RGB then matching thermal point, compute, inspect overlay, save. Ctrl+C exits. No motor outputs.')
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        session.close()
