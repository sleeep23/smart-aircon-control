"""Shared latest-frame camera, inference and web preview; dry-run unless --live-actuation."""
import copy
import threading
import time

from .manual import ManualController
from .louver import LouverCommandBuilder
from .overlay import annotate
from .privacy import DEFAULT_PREVIEW, check_preview_mode, privacy_preview, privacy_state
from .vision_freshness import freshness_state


class LiveController(ManualController):
    def __init__(self, *args, source_factory, algorithm, origin=(.5, .5), offset_deg=0,
                 preview=DEFAULT_PREVIEW, sensor='rgb', **kwargs):
        if kwargs.get('enable_hardware') and not kwargs.get('live_actuation'):
            raise ValueError('Camera-driven output needs live actuation (bench mode is manual-only)')
        self.preview = check_preview_mode(preview)
        self.sensor = sensor
        super().__init__(*args, **kwargs)
        self.source_factory, self.algorithm = source_factory, algorithm
        self.thermal_fusion = getattr(algorithm, 'uses_thermal_fusion', False) is True
        self.origin, self.offset = origin, offset_deg
        self.control_mode = 'manual'
        self.preview_builder = LouverCommandBuilder(self.builder.config)
        self.computed_command = None
        self.decision = None
        self.observed_at = None
        self.preview_updated_at = None
        self.requested = None
        self.camera_status = 'starting'
        self.camera_error = None
        self.processed = 0
        self.processing_fps = 0.
        self.frame_condition = threading.Condition()
        self.raw = None
        self.raw_sequence = 0
        self.jpeg = None
        self.jpeg_sequence = 0
        self.capture_thread = threading.Thread(target=self._capture, daemon=True)
        self.vision_thread = threading.Thread(target=self._vision, daemon=True)
        self.logs.snapshot('vision_config_used.json',
            dict(origin=list(origin), offset_deg=offset_deg,
                 algorithm=type(algorithm).__module__+':'+type(algorithm).__name__,
                 privacy=privacy_state(self.preview, self.sensor),
                 detector_config=getattr(algorithm, 'metadata', None)))

    def start(self):
        if self.thermal_fusion:
            self.algorithm.start()
        super().start()
        self.capture_thread.start()
        self.vision_thread.start()

    def set_mode(self, mode):
        if mode not in ('manual', 'auto'):
            raise ValueError('Expected manual or auto mode')
        with self.lock:
            self.release()
            self.control_mode = mode

    def set_target(self, louver, angle):
        with self.lock:
            if self.control_mode != 'manual':
                raise ValueError('Switch to manual mode before setting a target')
            super().set_target(louver, angle)

    def _command(self, now):
        if self.control_mode == 'manual':
            command = super()._command(now)
        else:
            fresh = (self.camera_status == 'running' and self.observed_at is not None
                     and now-self.observed_at < self.builder.config['valid_for_ms']/1000)
            decision = copy.deepcopy(self.decision) if fresh else {'status': 'target_lost'}
            decision['time_s'] = now
            fusion_error = self.algorithm.control_error(now) if fresh and self.thermal_fusion else None
            if fusion_error:
                decision.update(status='blocked', sector_plan={}, selected_sector=None,
                                allocation_error=fusion_error, reason='allocation_blocked')
            command = self.builder.build(decision, 'live_camera',
                                         stop_reason=None if fresh else 'camera_stale_or_unavailable')
        self.requested = command
        return command

    def _capture(self):
        source = None
        try:
            source = self.source_factory()
            start = time.monotonic()
            for frame in source:
                if self.end.is_set():
                    break
                # File replay follows observation time; live camera naturally blocks on capture.
                if self.end.wait(max(0, start+frame.time_s-time.monotonic())):
                    break
                if self.thermal_fusion and frame.captured_at_s is None:
                    frame.captured_at_s = time.monotonic()
                with self.frame_condition:
                    self.raw_sequence += 1
                    self.raw = (frame, time.monotonic())
                    self.frame_condition.notify_all()
            with self.lock:
                self.camera_status = 'ended'
        except Exception as exc:
            with self.lock:
                self.camera_status, self.camera_error = 'error', str(exc)
        finally:
            if source is not None:
                source.close()
            with self.frame_condition:
                self.frame_condition.notify_all()

    def _vision(self):
        try:
            import cv2
            sequence = 0
            previous = None
            while not self.end.is_set():
                with self.frame_condition:
                    self.frame_condition.wait_for(lambda: self.raw_sequence != sequence or self.end.is_set(), timeout=.5)
                    if self.end.is_set():
                        break
                    if self.raw_sequence == sequence:
                        continue
                    sequence = self.raw_sequence
                    frame, captured = self.raw
                if self.thermal_fusion:
                    with self.lock:
                        self.algorithm.set_output_active(self.control_mode == 'auto')
                decision = self.algorithm.process(frame)
                encoded = None
                base = privacy_preview(frame.image, self.preview)
                if base is not None:
                    ok, encoded = cv2.imencode('.jpg', self._annotate(base, decision), [cv2.IMWRITE_JPEG_QUALITY, 75])
                    if not ok:
                        raise ValueError('JPEG encoding failed')
                del frame, base  # nothing below this line holds camera pixels
                now = time.monotonic()
                with self.lock:
                    self.decision, self.observed_at = decision, captured
                    self.preview_updated_at = now
                    self.computed_command = self.preview_builder.build(decision, 'live_camera')
                    if self.camera_status not in ('ended', 'error'):
                        self.camera_status = 'running'
                    self.processed += 1
                    if previous is not None:
                        self.processing_fps = 1/max(now-previous, 1e-6)
                    previous = now
                    self.logs.write('decisions', decision)
                if encoded is not None:
                    with self.frame_condition:
                        self.jpeg, self.jpeg_sequence = encoded.tobytes(), sequence
                        self.frame_condition.notify_all()
        except Exception as exc:
            with self.lock:
                self.camera_status, self.camera_error = 'error', str(exc)

    def _annotate(self, image, decision):
        return annotate(image, decision, self.origin, self.offset)

    @property
    def preview_enabled(self):
        return self.preview != 'off'

    def wait_jpeg(self, sequence):
        with self.frame_condition:
            self.frame_condition.wait_for(lambda: self.jpeg_sequence != sequence or self.end.is_set(), timeout=1)
            return self.jpeg_sequence, self.jpeg

    def state(self):
        with self.lock:
            result = super().state()
            freshness = freshness_state(time.monotonic(), observed_at=self.observed_at,
                preview_updated_at=self.preview_updated_at, camera_status=self.camera_status,
                valid_for_ms=self.builder.config['valid_for_ms'])
            decision = copy.deepcopy(self.decision)
            computed = copy.deepcopy(self.computed_command)
            if decision is not None and self.thermal_fusion:
                fusion_error = self.algorithm.control_error(time.monotonic())
                if fusion_error:
                    decision.update(status='blocked', allocation_error=fusion_error, reason='allocation_blocked',
                                    sector_plan={}, active_sectors=[], selected_sector=None)
                    for target in decision.get('targets', []):
                        target.update(temperature_c=None, temperature_status=fusion_error, receiving_airflow=False)
                    if computed is not None:
                        computed.update(mode='idle', reason='allocation_blocked', active_louvers=[], target_louver=None,
                                        selected_sector=None, louver_deg=self.builder.config['idle_deg'][:], fan_stop_required=True)
            result.update(control_mode=self.control_mode, requested_command=copy.deepcopy(self.requested),
                vision=dict(status=self.camera_status, error=self.camera_error,
                    decision=decision, computed_command=computed, **freshness,
                    processed_frames=self.processed, processing_fps=self.processing_fps,
                    privacy=privacy_state(self.preview, self.sensor)))
            return result

    def close(self):
        self.end.set()
        if self.thermal_fusion:
            self.algorithm.close()
        with self.frame_condition:
            self.frame_condition.notify_all()
        for thread in (self.capture_thread, self.vision_thread):
            if thread.is_alive():
                thread.join(timeout=5)
        super().close()
