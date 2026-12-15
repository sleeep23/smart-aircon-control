import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from aircon_control.core import Detection
from aircon_control.fusion import FusionCalibration, TemperatureExtractor, ThermalBuffer
from aircon_control.fusion_policy import ThermalAllocationPolicy, YoloThermalAlgorithm
from aircon_control.sources import Frame, ThermalSerialSource
from aircon_control.tracking import MultiTargetTracker, Track


def calibration():
    return FusionCalibration([[0, 0], [319, 0], [319, 239], [0, 239]],
                             [[0, 0], [31, 0], [31, 23], [0, 23]], [320, 240], [32, 24])


def track(identity, bbox=(30, 30, 40, 40), state='confirmed'):
    x, y, w, h = bbox
    return Track(identity, (x+w/2, y+h/2), bbox, .9, 0., 0., state=state)


class RegistrationTests(unittest.TestCase):
    def test_fit_roundtrip_and_reject_other_calibration_or_tampered_matrix(self):
        cal = calibration()
        self.assertTrue(np.allclose(cal.transform([[319, 239]]), [[31, 23]], atol=1e-5))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'calibration.json'
            cal.save(path)
            self.assertEqual(FusionCalibration.load(path).thermal_size, (32, 24))
            data = cal.as_dict()
            data['matrix'][0][0] += 1
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, 'matrix'):
                FusionCalibration.load(path)
            path.write_text(json.dumps(dict(image_size=[320, 240], floor_points_m=[])))
            with self.assertRaisesRegex(ValueError, 'floor'):
                FusionCalibration.load(path)

    def test_bad_layout_finite_and_reprojection_error(self):
        for points in ([[0, 0], [10, 10], [20, 20], [30, 30]], [[0, 0], [319, 0], [319, 239], [0, 0]],
                       [[float('nan'), 0], [319, 0], [319, 239], [0, 239]]):
            with self.assertRaises(ValueError):
                FusionCalibration(points, [[0, 0], [31, 0], [31, 23], [0, 23]], [320, 240], [32, 24])
        with self.assertRaises(ValueError):
            FusionCalibration([[0, 0], [319, 0], [319, 239]], [[0, 0], [31, 0], [31, 23]], [320, 240], [32, 24])
        with self.assertRaisesRegex(ValueError, 'error'):
            FusionCalibration([[0, 0], [319, 0], [319, 239], [0, 239], [160, 120]],
                              [[0, 0], [31, 0], [31, 23], [0, 23], [5, 18]], [320, 240], [32, 24], max_error_px=.1)


class PairingTests(unittest.TestCase):
    def test_nearest_time_age_and_explicit_error_invalidate_cached_frame(self):
        buffer = ThermalBuffer()
        self.assertIsNone(buffer.match(100, now=100, max_skew_s=.2, max_age_s=1)[0])
        first = Frame(0, 0, np.zeros((24, 32)), 100.)
        second = Frame(1, .15, np.zeros((24, 32)), 100.15)
        buffer.add(first)
        buffer.add(second)
        self.assertIs(buffer.match(100.12, now=100.2, max_skew_s=.2, max_age_s=1)[0], second)
        self.assertEqual(buffer.match(100.5, now=100.5, max_skew_s=.2, max_age_s=1)[1], 'thermal_rgb_time_mismatch')
        self.assertEqual(buffer.match(100, now=102, max_skew_s=.2, max_age_s=1)[1], 'thermal_stale')
        self.assertEqual(buffer.health(102, 1), 'thermal_stale')
        buffer.fail('error', 'serial disconnected')
        self.assertEqual(buffer.match(100, now=100.2, max_skew_s=.2, max_age_s=1)[1], 'serial disconnected')

    def test_native_serial_shape_and_capture_timestamp(self):
        line = 'T,'+','.join(['30']*768)
        source = ThermalSerialSource('test', upsample=1, lines=[line])
        frame = next(iter(source))
        self.assertEqual(frame.image.shape, (24, 32))
        self.assertIsNotNone(frame.captured_at_s)
        with self.assertRaises(ValueError):
            ThermalBuffer().add(Frame(0, 0, frame.image))


class TemperatureTests(unittest.TestCase):
    def test_native_roi_temperature_id_smoothing_and_no_cross_id_reuse(self):
        data = np.full((24, 32), 20., dtype='float32')
        data[3:8, 3:8] = 35.
        extractor = TemperatureExtractor(calibration(), alpha=.5, percentile=50)
        first = extractor.extract([track(1), track(2, (220, 140, 40, 40))], (320, 240), Frame(0, 0, data, 100.))
        self.assertEqual(first[1]['temperature_c'], 35.)
        self.assertEqual(first[2]['temperature_c'], 20.)
        data[3:8, 3:8] = 37.
        second = extractor.extract([track(1)], (320, 240), Frame(1, .1, data, 100.1))
        self.assertEqual(second[1]['temperature_c'], 36.)
        # Repeated processing of the same sensor frame must not repeatedly smooth it.
        self.assertEqual(extractor.extract([track(1)], (320, 240), Frame(1, .1, data, 100.1))[1]['temperature_c'], 36.)
        replacement = extractor.extract([track(7)], (320, 240), Frame(2, .2, data, 100.2))
        self.assertEqual(replacement[7]['temperature_c'], 37.)
        self.assertNotIn(1, extractor.smoothed)

    def test_bottle_body_region_is_separate_from_cap(self):
        data = np.full((24, 32), 20., dtype='float32')
        data[7:13, 3:8] = 40.
        cap = track(1, (40, 30, 20, 20))
        body = TemperatureExtractor(calibration(), body_roi=(-.5, 2., 2., 2.5), percentile=50)
        result = body.extract([cap], (320, 240), Frame(0, 0, data, 100.))
        self.assertEqual(result[1]['temperature_c'], 40.)

    def test_overlap_coasting_outside_resolution_and_invalid_pixels_are_unavailable(self):
        data = np.full((24, 32), 30., dtype='float32')
        extractor = TemperatureExtractor(calibration())
        frame = Frame(0, 0, data, 100.)
        overlap = extractor.extract([track(1), track(2, (40, 40, 40, 40))], (320, 240), frame)
        self.assertTrue(all(r['temperature_c'] is None for r in overlap.values()))
        self.assertEqual(overlap[1]['temperature_status'], 'overlapping_measurement_regions')
        coast = extractor.extract([track(1, state='coasting')], (320, 240), frame)
        self.assertIsNone(coast[1]['temperature_c'])
        outside = extractor.extract([track(1, (-10, 20, 40, 40))], (320, 240), frame)
        self.assertIsNone(outside[1]['temperature_c'])
        mismatch = extractor.extract([track(1)], (640, 480), frame)
        self.assertEqual(mismatch[1]['temperature_status'], 'calibration_resolution_mismatch')
        data[4, 4] = np.nan
        self.assertIsNone(extractor.extract([track(1)], (320, 240), frame)[1]['temperature_c'])
        self.assertIsNone(TemperatureExtractor().extract([track(1)], (320, 240), frame)[1]['temperature_c'])


class FusedAlgorithmTests(unittest.TestCase):
    def algorithm(self, detector, **kwargs):
        return YoloThermalAlgorithm(detector, tracker=MultiTargetTracker(min_hits=2),
                                    policy=ThermalAllocationPolicy(confirm_s=0, hold_s=0), **kwargs)

    def test_tracker_confirmation_occlusion_and_modes_without_real_cameras(self):
        one = Detection((260, 120), (250, 110, 20, 20), 400, .9)
        two = Detection((60, 120), (50, 110, 20, 20), 400, .9)
        detector = Mock()
        detector.detect.side_effect = [[one], [one], [], [one, two], [one, two], [one]]
        detector.metadata = {}
        algorithm = self.algorithm(detector)
        modes = []
        for i in range(6):
            out = algorithm.process(Frame(i, i*.1, np.zeros((240, 320, 3), 'uint8'), time.monotonic()))
            modes.append((out['person_count'], out['integrated_mode']))
        self.assertEqual(modes, [(0, 'idle'), (1, 'single'), (1, 'single'), (1, 'single'), (2, 'thermal'), (2, 'thermal')])
        self.assertEqual(out['status'], 'blocked')

    def test_rgb_to_temperature_to_real_builder_command_and_stale_guard(self):
        detections = [Detection((260, 120), (240, 100, 30, 30), 900, .8), Detection((60, 120), (40, 100, 30, 30), 900, .9)]
        detector = Mock(metadata={}, detect=Mock(return_value=detections))
        algorithm = self.algorithm(detector, calibration=calibration())
        now = time.monotonic()
        for i in range(2):
            stamp = now+i*.1
            algorithm.buffer.add(Frame(i, i*.1, np.full((24, 32), 30., 'float32'), stamp))
            with patch('aircon_control.fusion_policy.time.monotonic', return_value=stamp+.01):
                out = algorithm.process(Frame(i, i*.1, np.zeros((240, 320, 3), 'uint8'), stamp))
        from aircon_control.louver import DEFAULT_CONFIG, LouverCommandBuilder
        cmd = LouverCommandBuilder(json.loads(DEFAULT_CONFIG.read_text())).build(out, 'live_camera')
        self.assertEqual(set(cmd['active_louvers']), {'L1', 'L4'})
        self.assertTrue(cmd['dry_run'])
        self.assertFalse(cmd['actuation_permitted'])
        self.assertEqual(algorithm.control_error(now+2), 'thermal_stale')

    def test_ambiguous_rgb_identity_rejects_temperature(self):
        data = np.full((24, 32), 30., 'float32')
        extractor = TemperatureExtractor(calibration())
        person = track(1)
        person.extra['fusion_association_uncertain'] = True
        out = extractor.extract([person], (320, 240), Frame(0, 0, data, 100.))
        self.assertEqual(out[1]['temperature_status'], 'rgb_track_association_uncertain')
        self.assertIsNone(out[1]['temperature_c'])

    def test_invalid_calibration_file_still_allows_single_target(self):
        from aircon_control.fusion_policy import build_fusion_algorithm
        with patch('aircon_control.multi_algorithm.YoloDetector', return_value=Mock(metadata={})):
            algorithm = build_fusion_algorithm(fusion_calibration='missing-registration.json')
        self.assertIn('fusion_calibration_invalid', algorithm.calibration_error)
        one = track(1, (240, 100, 30, 30))
        first = algorithm.policy.step(0, [one], (320, 240), input_error=algorithm.calibration_error)
        out = algorithm.policy.step(.5, [one], (320, 240), input_error=algorithm.calibration_error)
        self.assertEqual(out['integrated_mode'], 'single')
        self.assertTrue(out['sector_plan'])
        self.assertIsNone(out['allocation_error'])

    def test_live_control_rechecks_thermal_expiry_and_web_read_model_without_new_rgb(self):
        from aircon_control.live import LiveController
        from aircon_control.louver import DEFAULT_CONFIG
        from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
        from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG
        algorithm = self.algorithm(Mock(metadata={}))
        algorithm.policy.mode = 'thermal'
        algorithm.last_sync = 100.
        algorithm.buffer.add(Frame(0, 0, np.full((24, 32), 30., 'float32'), 100.))
        with tempfile.TemporaryDirectory() as directory:
            controller = LiveController(*(json.loads(p.read_text()) for p in
                (DEFAULT_CONFIG, DEFAULT_SCHEDULER_CONFIG, DEFAULT_PCA_CONFIG)), Path(directory)/'logs',
                source_factory=lambda: iter(()), algorithm=algorithm)
            try:
                controller.set_mode('auto')
                controller.camera_status, controller.observed_at = 'running', 100.
                controller.decision = dict(time_s=0, status='tracking', sector_plan={'S1': 60}, selected_sector='S1',
                                           raw_center_px=[260, 120], targets=[], integrated_mode='thermal')
                controller.computed_command = controller.preview_builder.build(controller.decision, 'live_camera')
                self.assertEqual(controller._command(100.1)['mode'], 'target')
                self.assertEqual(controller._command(101.1)['mode'], 'idle')
                with patch('aircon_control.live.time.monotonic', return_value=101.1):
                    state = controller.state()
                self.assertEqual(state['vision']['decision']['allocation_error'], 'thermal_stale')
                self.assertEqual(state['vision']['computed_command']['mode'], 'idle')
                self.assertTrue(state['dry_run'])
            finally:
                controller.close()


if __name__ == '__main__':
    unittest.main()
