"""Shared latest-frame camera, inference and web preview; strictly dry-run."""
import copy
import math
import threading
import time

from .manual import ManualController
from .louver import LouverCommandBuilder
from .vision_freshness import freshness_state


class LiveController(ManualController):
    def __init__(self, *args, source_factory, algorithm, origin=(.5, .5), offset_deg=0, **kwargs):
        if kwargs.get('enable_hardware'):
            raise ValueError('Vision console supports dry-run only')
        super().__init__(*args, **kwargs)
        self.source_factory, self.algorithm = source_factory, algorithm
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
                 detector_config=getattr(algorithm, 'metadata', None)))

    def start(self):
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
                decision = self.algorithm.process(frame)
                image = self._annotate(frame.image.copy(), decision)
                ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 75])
                if not ok:
                    raise ValueError('JPEG encoding failed')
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
                with self.frame_condition:
                    self.jpeg, self.jpeg_sequence = encoded.tobytes(), sequence
                    self.frame_condition.notify_all()
        except Exception as exc:
            with self.lock:
                self.camera_status, self.camera_error = 'error', str(exc)

    def _annotate(self, image, decision):
        import cv2
        height, width = image.shape[:2]
        center = (round(width*self.origin[0]), round(height*self.origin[1]))
        radius = math.hypot(width, height)
        for i in range(6):
            boundary = math.radians(self.offset+i*60-30)
            end = (round(center[0]+radius*math.cos(boundary)), round(center[1]-radius*math.sin(boundary)))
            cv2.line(image, center, end, (160, 160, 160), 1)
            angle = math.radians(self.offset+i*60)
            label = (round(center[0]+width*.23*math.cos(angle)), round(center[1]-height*.3*math.sin(angle)))
            plan = decision.get('sector_plan') or {}
            selected = f'S{i+1}' in plan if plan else decision.get('selected_sector') == f'S{i+1}'
            cv2.putText(image, f'S{i+1}', label, cv2.FONT_HERSHEY_SIMPLEX, .7,
                        (80, 240, 80) if selected else (230, 230, 230), 2)
        box = decision.get('bbox_xywh')
        if box:
            x, y, w, h = map(round, box)
            cv2.rectangle(image, (x, y), (x+w, y+h), (80, 240, 80), 2)
            confidence = decision.get('detection_confidence')
            if confidence is not None:
                cv2.putText(image, f'coke_cap {confidence:.2f}', (x, max(15, y-6)),
                            cv2.FONT_HERSHEY_SIMPLEX, .5, (80, 240, 80), 1)
        for target in decision.get('targets') or []:
            x, y, w, h = map(round, target['bbox_xywh'])
            colour = (80, 240, 80) if target['state'] == 'confirmed' else (0, 200, 255)
            cv2.rectangle(image, (x, y), (x+w, y+h), colour, 2)
            cv2.putText(image, f"#{target['track_id']} {target.get('aim') or ''} {target.get('aim_sector') or ''}",
                        (x, max(15, y-6)), cv2.FONT_HERSHEY_SIMPLEX, .5, colour, 1)
        objective = decision.get('objective') or {}
        for source in objective.get('heat_sources', []):
            point = (round(source['x']*width), round(source['y']*height))
            cv2.circle(image, point, 14, (40, 90, 230), 2)
            cv2.putText(image, f"{source['id']} +{source['delta_t']:.0f}K", (point[0]+16, point[1]),
                        cv2.FONT_HERSHEY_SIMPLEX, .45, (40, 90, 230), 1)
        for zone in objective.get('avoid_zones', []):
            point = (round(zone['x']*width), round(zone['y']*height))
            cv2.drawMarker(image, point, (60, 60, 220), cv2.MARKER_TILTED_CROSS, 22, 2)
            cv2.putText(image, f"avoid {zone['id']}", (point[0]+14, point[1]),
                        cv2.FONT_HERSHEY_SIMPLEX, .45, (60, 60, 220), 1)
        roi = decision.get('roi_xyxy')
        if roi:
            cv2.rectangle(image, tuple(roi[:2]), tuple(roi[2:]), (255, 160, 0), 1)
        cv2.circle(image, center, 5, (255, 255, 255), -1)
        sectors = ','.join(sorted(decision.get('sector_plan') or {})) or decision.get('selected_sector') or '-'
        cv2.putText(image, f"DRY RUN | {decision.get('status')} | {sectors}",
                    (12, 28), cv2.FONT_HERSHEY_SIMPLEX, .6, (80, 240, 80), 2)
        return image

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
            result.update(control_mode=self.control_mode, requested_command=copy.deepcopy(self.requested),
                vision=dict(status=self.camera_status, error=self.camera_error,
                    decision=copy.deepcopy(self.decision), computed_command=copy.deepcopy(self.computed_command), **freshness,
                    processed_frames=self.processed, processing_fps=self.processing_fps))
            return result

    def close(self):
        self.end.set()
        with self.frame_condition:
            self.frame_condition.notify_all()
        for thread in (self.capture_thread, self.vision_thread):
            if thread.is_alive():
                thread.join(timeout=5)
        super().close()
