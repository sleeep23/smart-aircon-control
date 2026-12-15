"""Loopback-only louver console. Use SSH forwarding for remote access."""
import argparse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from urllib.parse import urlsplit, parse_qs
import mimetypes

from .louver import DEFAULT_CONFIG
from .scheduler import DEFAULT_SCHEDULER_CONFIG
from .hardware_adapter import DEFAULT_PCA_CONFIG
from .manual import ManualController
from .log_storage import LogPolicy, MIB
from .local_config import resolve_web_port
from .gpio_adapter import DEFAULT_GPIO_CONFIG
from .arduino_bridge import DEFAULT_ARDUINO_CONFIG
from .pca_servo import DEFAULT_PCA_SERVO_CONFIG
from .instance_lock import single_instance
from .algorithms import add_algorithm_arguments, algorithm_from_args
from .privacy import DEFAULT_PREVIEW, PREVIEW_MODES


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
            # Radix slider geometry and dialog scroll locking use inline styles.
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; style-src-attr 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def host_ok(self):
            host = self.headers.get('Host', '')
            return host in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}')

        def do_GET(self):
            if not self.host_ok():
                return self.reply(403, {'error': 'Loopback host required'})
            path = urlsplit(self.path).path
            if path == '/api/logs':
                try:
                    query = parse_qs(urlsplit(self.path).query)
                    before = int(query['before'][0]) if 'before' in query else None
                    limit = int(query.get('limit', ['50'])[0])
                    return self.reply(200, controller.transmissions(before, limit))
                except (ValueError, TypeError):
                    return self.reply(400, {'error': 'Invalid log cursor or limit'})
            downloads = {'/api/logs/transmissions.jsonl': 'transmissions',
                         '/api/logs/decisions.jsonl': 'decisions',
                         '/api/logs/scheduled_events.jsonl': 'scheduled_events',
                         '/api/logs/adapter_events.jsonl': 'adapter_events'}
            if path in downloads:
                self.connection.settimeout(3)
                with controller.logs.snapshot_stream(downloads[path]) as files:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/x-ndjson')
                    self.send_header('Content-Length', str(sum(size for _, size in files)))
                    self.send_header('Content-Disposition', 'attachment; filename="'+downloads[path]+'.jsonl"')
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    try:
                        for file, remaining in files:
                            while remaining:
                                chunk = file.read(min(65536, remaining))
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                                remaining -= len(chunk)
                    except (BrokenPipeError, ConnectionResetError, TimeoutError):
                        pass
                return
            if self.path == '/stream.mjpg':
                if not getattr(controller, 'preview_enabled', True):
                    return self.reply(404, {'error': 'Preview disabled by privacy mode'})
                if not hasattr(controller, 'wait_jpeg'):
                    return self.reply(503, {'error': 'Start with --picamera, --camera or --video'})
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
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                    pass
                return
            if self.path == '/favicon.ico':
                return self.reply(204, b'', 'image/x-icon')
            if self.path == '/api/state':
                return self.reply(200, controller.state())
            if self.path == '/api/session':
                return self.reply(200, {'token': token})
            if path == '/':
                file = WEB/'index.html'
            elif path.startswith('/assets/'):
                # Only bundled files, with traversal and nested paths rejected.
                name = path.removeprefix('/assets/')
                if not name or '/' in name or '\\' in name or name.startswith('.'):
                    return self.reply(404, {'error': 'Not found'})
                file = WEB/'assets'/name
            else:
                return self.reply(404, {'error': 'Not found'})
            if not file.is_file():
                return self.reply(404, {'error': 'Not found'})
            content_type = mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
            self.reply(200, file.read_bytes(), content_type+'; charset=utf-8')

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


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, help='Override WEB_PORT from the environment or local .env')
    parser.add_argument('--env-file', type=Path, help='Local environment file; defaults to .env in the working directory')
    parser.add_argument('--log-dir', type=Path)
    parser.add_argument('--log-file-mb', type=int, default=5, help='Maximum MiB per JSONL generation')
    parser.add_argument('--log-backups', type=int, default=2, help='Retained older generations per stream')
    parser.add_argument('--log-total-mb', type=int, default=200, help='Budget for managed sessions in the log parent directory')
    parser.add_argument('--log-retention-days', type=float, default=7)
    parser.add_argument('--log-max-sessions', type=int, default=20)
    parser.add_argument('--louver-config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--scheduler-config', type=Path, default=DEFAULT_SCHEDULER_CONFIG)
    parser.add_argument('--pca-config', type=Path, default=DEFAULT_PCA_CONFIG)
    parser.add_argument('--backend', choices=['pca9685', 'gpio', 'arduino', 'pi-pca9685'], default='pca9685',
                        help='pi-pca9685: Pi + PCA9685 board (recommended on Pi 4); pca9685: legacy dry-run planner')
    parser.add_argument('--gpio-config', type=Path, default=DEFAULT_GPIO_CONFIG)
    parser.add_argument('--arduino-config', type=Path, default=DEFAULT_ARDUINO_CONFIG)
    parser.add_argument('--pca-servo-config', type=Path, default=DEFAULT_PCA_SERVO_CONFIG,
                        help='Channel map and measured pulses for --backend pi-pca9685')
    parser.add_argument('--serial-port', help='Arduino serial device, e.g. /dev/cu.usbmodem1101 or COM3')
    parser.add_argument('--enable-hardware', action='store_true')
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--bench-servo-only', action='store_true', help='Confirm a single detached servo, no fan/louver load')
    scope.add_argument('--live-actuation', action='store_true',
                       help='Drive every mapped, calibrated louver from manual web and camera auto mode')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--picamera', action='store_true')
    source.add_argument('--camera', type=int, metavar='INDEX', help='Laptop/USB camera via OpenCV (Pi-less)')
    source.add_argument('--video', type=Path, help='Paced replay for development; stops at EOF')
    thermal_source = parser.add_mutually_exclusive_group()
    thermal_source.add_argument('--thermal-npz', type=Path, help='Thermal-only replay (MLX90640 .npz); use --algorithm thermal_v2')
    thermal_source.add_argument('--thermal-serial', metavar='PORT', help='MLX90640 serial: thermal_v2 alone, or with --camera/--picamera in yolo26n_thermal_v3')
    source.add_argument('--radar-serial', metavar='PORT', help='HLK-LD2450 radar (256000 bps); use --algorithm radar_v2')
    source.add_argument('--radar-replay', type=Path, help='Radar JSONL replay; use --algorithm radar_v2')
    parser.add_argument('--radar-facing-deg', type=float, default=0., help='Radar boresight bearing (0 = S1 centre, CCW)')
    parser.add_argument('--radar-position', type=float, nargs=2, metavar=('X_M', 'Y_M'), default=(0., 0.),
                        help='Radar position relative to the indoor unit [m]')
    parser.add_argument('--preview', choices=PREVIEW_MODES, default=DEFAULT_PREVIEW,
                        help='Camera preview privacy: pixelate (default), schematic, off, or full (calibration only)')
    add_algorithm_arguments(parser)
    parser.add_argument('--origin', type=float, nargs=2, default=(.5, .5))
    parser.add_argument('--offset-deg', type=float, default=0)
    args = parser.parse_args()
    try:
        args.port = resolve_web_port(args.port, args.env_file)
        log_policy = LogPolicy(file_bytes=args.log_file_mb*MIB, backups=args.log_backups,
            total_bytes=args.log_total_mb*MIB, retention_days=args.log_retention_days,
            max_sessions=args.log_max_sessions)
    except ValueError as exc:
        parser.error(str(exc))
    thermal = args.thermal_npz is not None or args.thermal_serial is not None
    fusion = args.algorithm == 'yolo26n_thermal_v3'
    rgb = args.picamera or args.camera is not None or args.video is not None
    if not fusion and thermal != (args.algorithm == 'thermal_v2'):
        parser.error('Thermal sources and --algorithm thermal_v2 go together')
    if not fusion and thermal and (rgb or args.radar_serial is not None or args.radar_replay is not None):
        parser.error('RGB and thermal inputs can only be combined with --algorithm yolo26n_thermal_v3')
    if fusion and (not (args.picamera or args.camera is not None) or args.video is not None or args.thermal_npz is not None):
        parser.error('yolo26n_thermal_v3 needs live --camera or --picamera; optional --thermal-serial. Replay fusion has no common capture clock')
    radar = args.radar_serial is not None or args.radar_replay is not None
    if radar != (args.algorithm == 'radar_v2'):
        parser.error('Radar sources and --algorithm radar_v2 go together')
    vision = args.picamera or args.video is not None or args.camera is not None or thermal or radar
    if vision and args.enable_hardware and not args.live_actuation:
        parser.error('Camera-driven output needs --live-actuation (--bench-servo-only is manual-only)')
    if (args.bench_servo_only or args.live_actuation) and not args.enable_hardware:
        parser.error('--bench-servo-only/--live-actuation only apply with --enable-hardware')
    controller_class, extra = ManualController, {}
    if vision:
        from .live import LiveController
        from .sources import PiCameraSource, ThermalNpzSource, ThermalSerialSource, VideoSource, WebcamSource
        from .radar import FloorCanvas, LD2450Source, RadarMount, RadarReplaySource
        controller_class = LiveController
        mount, args.radar_canvas = RadarMount(tuple(args.radar_position), args.radar_facing_deg), FloorCanvas()
        try:
            algorithm = algorithm_from_args(args)
        except ValueError as exc:
            parser.error(str(exc))
        if fusion:
            factory = (lambda: PiCameraSource(None)) if args.picamera else (lambda: WebcamSource(args.camera))
            if args.thermal_serial is not None:
                algorithm.attach_thermal(lambda: ThermalSerialSource(args.thermal_serial, upsample=1))
        elif args.picamera:
            factory = lambda: PiCameraSource(None)  # noqa: E731
        elif args.thermal_npz is not None:
            factory = lambda: ThermalNpzSource(args.thermal_npz)  # noqa: E731
        elif args.thermal_serial is not None:
            factory = lambda: ThermalSerialSource(args.thermal_serial)  # noqa: E731
        elif args.radar_serial is not None:
            factory = lambda: LD2450Source(args.radar_serial, mount, args.radar_canvas)  # noqa: E731
        elif args.radar_replay is not None:
            factory = lambda: RadarReplaySource(args.radar_replay, mount, args.radar_canvas)  # noqa: E731
        elif args.camera is not None:
            factory = lambda: WebcamSource(args.camera)  # noqa: E731
        else:
            factory = lambda: VideoSource(args.video)  # noqa: E731
        extra = dict(source_factory=factory,
                     algorithm=algorithm,
                     origin=tuple(args.origin), offset_deg=args.offset_deg,
                     preview=args.preview, sensor='rgb' if fusion else 'thermal' if thermal else 'radar' if radar else 'rgb')
    controller = controller_class(json.loads(args.louver_config.read_text()),
        json.loads(args.scheduler_config.read_text()), json.loads(args.pca_config.read_text()),
        args.log_dir or Path('runs')/datetime.now().strftime('manual_%Y%m%d_%H%M%S_%f'),
        backend=args.backend, gpio_config=json.loads(args.gpio_config.read_text()),
        arduino_config=json.loads(args.arduino_config.read_text()), serial_port=args.serial_port,
        pca_servo_config=json.loads(args.pca_servo_config.read_text()),
        enable_hardware=args.enable_hardware, bench_servo_only=args.bench_servo_only,
        live_actuation=args.live_actuation, log_policy=log_policy, **extra)
    try:
        server = make_server(controller, args.port)
    except Exception:
        controller.close()
        raise
    try:
        controller.start()
        mode = (f'{args.backend.upper()} {"LIVE" if args.live_actuation else "BENCH"} OUTPUT ENABLED'
                if args.enable_hardware else 'DRY RUN')
        print(f'Louver console: http://127.0.0.1:{server.server_port} ({mode})', flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        controller.close()


def main():
    try:
        with single_instance():
            _main()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == '__main__':
    main()
