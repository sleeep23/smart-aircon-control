"""Loopback-only louver console. Use SSH forwarding for remote access."""
import argparse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets

from .louver import DEFAULT_CONFIG
from .scheduler import DEFAULT_SCHEDULER_CONFIG
from .hardware_adapter import DEFAULT_PCA_CONFIG
from .manual import ManualController
from .gpio_adapter import DEFAULT_GPIO_CONFIG


WEB = Path(__file__).with_name('web')


def make_server(controller, port=8080):
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data, content_type='application/json'):
            body = json.dumps(data, allow_nan=False).encode() if content_type == 'application/json' else data
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def host_ok(self):
            host = self.headers.get('Host', '')
            return host in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')

        def do_GET(self):
            if not self.host_ok():
                return self.reply(403, {'error': 'Loopback host required'})
            if self.path == '/stream.mjpg':
                if not hasattr(controller, 'wait_jpeg'):
                    return self.reply(503, {'error': 'Start with --picamera or --video'})
                self.connection.settimeout(3)
                self.send_response(200)
                self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                sequence = 0
                try:
                    while not controller.end.is_set():
                        next_sequence, jpeg = controller.wait_jpeg(sequence)
                        if jpeg is None or next_sequence == sequence:
                            continue
                        sequence = next_sequence
                        self.wfile.write(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: '+str(len(jpeg)).encode()+b'\r\n\r\n'+jpeg+b'\r\n')
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass
                return
            if self.path == '/favicon.ico':
                return self.reply(204, b'', 'image/x-icon')
            if self.path == '/api/state':
                return self.reply(200, controller.state())
            if self.path == '/api/session':
                return self.reply(200, {'token': token})
            assets = {'/': ('index.html', 'text/html; charset=utf-8'),
                      '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
                      '/style.css': ('style.css', 'text/css; charset=utf-8')}
            if self.path not in assets:
                return self.reply(404, {'error': 'Not found'})
            file, content_type = assets[self.path]
            self.reply(200, (WEB/file).read_bytes(), content_type)

        def do_POST(self):
            origin = self.headers.get('Origin')
            if (not self.host_ok() or self.headers.get('X-Control-Token') != token or
                    (origin is not None and origin != 'http://'+self.headers.get('Host', ''))):
                return self.reply(403, {'error': 'Invalid local control session'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 4096:
                    raise ValueError('Invalid body size')
                payload = json.loads(self.rfile.read(length), parse_constant=lambda x: (_ for _ in ()).throw(ValueError('Non-finite JSON')))
                if not isinstance(payload, dict):
                    raise ValueError('Expected JSON object')
                if self.path == '/api/manual/target':
                    if set(payload) != {'louver', 'opening_deg'}:
                        raise ValueError('Expected louver and opening_deg')
                    controller.set_target(payload['louver'], payload['opening_deg'])
                elif self.path == '/api/control/mode' and set(payload) == {'mode'} and hasattr(controller, 'set_mode'):
                    controller.set_mode(payload['mode'])
                elif self.path == '/api/manual/heartbeat' and not payload:
                    controller.heartbeat()
                elif self.path == '/api/manual/stop' and not payload:
                    controller.release()
                else:
                    raise ValueError('Unknown command')
                self.reply(200, controller.state())
            except (ValueError, TypeError, KeyError) as exc:
                self.reply(400, {'error': str(exc)})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--log-dir', type=Path)
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--scheduler-config', type=Path, default=DEFAULT_SCHEDULER_CONFIG)
    parser.add_argument('--pca-config', type=Path, default=DEFAULT_PCA_CONFIG)
    parser.add_argument('--backend', choices=['pca9685', 'gpio'], default='pca9685')
    parser.add_argument('--gpio-config', type=Path, default=DEFAULT_GPIO_CONFIG)
    parser.add_argument('--enable-hardware', action='store_true')
    parser.add_argument('--bench-servo-only', action='store_true', help='Confirm a single detached servo, no fan/louver load')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--picamera', action='store_true')
    source.add_argument('--video', type=Path, help='Paced replay for development; stops at EOF')
    parser.add_argument('--algorithm', default='red_cap')
    parser.add_argument('--origin', type=float, nargs=2, default=(.5, .5))
    parser.add_argument('--offset-deg', type=float, default=0)
    args = parser.parse_args()
    vision = args.picamera or args.video is not None
    if vision and args.enable_hardware:
        parser.error('Camera integration is dry-run only; remove --enable-hardware')
    controller_class, extra = ManualController, {}
    if vision:
        from .live import LiveController
        from .sources import PiCameraSource, VideoSource
        from .algorithms import load_algorithm
        controller_class = LiveController
        extra = dict(source_factory=(lambda: PiCameraSource(None)) if args.picamera else (lambda: VideoSource(args.video)),
                     algorithm=load_algorithm(args.algorithm, origin=tuple(args.origin), offset_deg=args.offset_deg),
                     origin=tuple(args.origin), offset_deg=args.offset_deg)
    controller = controller_class(json.loads(args.louver_config.read_text()),
        json.loads(args.scheduler_config.read_text()), json.loads(args.pca_config.read_text()),
        args.log_dir or Path('runs')/datetime.now().strftime('manual_%Y%m%d_%H%M%S_%f'),
        backend=args.backend, gpio_config=json.loads(args.gpio_config.read_text()),
        enable_hardware=args.enable_hardware, bench_servo_only=args.bench_servo_only, **extra)
    try:
        server = make_server(controller, args.port)
    except Exception:
        controller.close()
        raise
    try:
        controller.start()
        mode = 'GPIO BENCH OUTPUT ENABLED' if args.enable_hardware else 'DRY RUN'
        print(f'Louver console: http://127.0.0.1:{server.server_port} ({mode})', flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        controller.close()


if __name__ == '__main__':
    main()
