import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import cv2
import numpy as np

from aircon_control.algorithms import RedCapAlgorithm
from aircon_control.hardware_adapter import DEFAULT_PCA_CONFIG
from aircon_control.live import LiveController
from aircon_control.louver import DEFAULT_CONFIG
from aircon_control.multi_algorithm import ThermalPersonDetector, build_multi_algorithm
from aircon_control.privacy import privacy_preview
from aircon_control.scheduler import DEFAULT_SCHEDULER_CONFIG
from aircon_control.sources import Frame, ThermalNpzSource, ThermalSerialSource, parse_thermal_line
from aircon_control.web_server import make_server


def thermal_scene(people=((100, 120),), stoves=((250, 120),), room=24., size=(240, 320)):
    """Synthetic upsampled degC frame: Gaussian bodies (~33 degC) and stoves (~70 degC)."""
    yy, xx = np.mgrid[0:size[0], 0:size[1]].astype('float32')
    frame = np.full(size, room, dtype='float32')
    for x, y in people:
        frame = np.maximum(frame, room+9.5*np.exp(-((xx-x)**2/(2*14**2)+(yy-y)**2/(2*30**2))))
    for x, y in stoves:
        frame = np.maximum(frame, room+46*np.exp(-((xx-x)**2+(yy-y)**2)/(2*12**2)))
    return frame


class MarkerSource:
    def __iter__(self):
        rng = np.random.default_rng(0)
        for i in range(20):
            image = rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)  # "face-like" fine detail
            cv2.circle(image, (240, 120), 9, (0, 0, 255), -1)
            yield Frame(i, i*.05, image)

    def close(self):
        pass


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.image = np.random.default_rng(1).integers(0, 255, (240, 320, 3), dtype=np.uint8)

    def test_pixelate_leaves_only_coarse_blocks(self):
        out = privacy_preview(self.image, 'pixelate', cells=16)
        self.assertEqual(out.shape, self.image.shape)
        self.assertLessEqual(len(np.unique(out.reshape(-1, 3), axis=0)), 16*12)
        self.assertFalse(np.array_equal(out, self.image))

    def test_schematic_has_no_camera_pixels_and_off_has_nothing(self):
        self.assertEqual(np.unique(privacy_preview(self.image, 'schematic')).tolist(), [32])
        self.assertIsNone(privacy_preview(self.image, 'off'))
        self.assertTrue(np.array_equal(privacy_preview(self.image, 'full'), self.image))
        with self.assertRaises(ValueError):
            privacy_preview(self.image, 'blurry')

    def test_thermal_frame_becomes_false_colour(self):
        out = privacy_preview(thermal_scene(), 'full')
        self.assertEqual(out.shape, (240, 320, 3))
        self.assertEqual(out.dtype, np.uint8)


class LivePrivacyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.configs = [json.loads(path.read_text()) for path in
                        (DEFAULT_CONFIG, DEFAULT_SCHEDULER_CONFIG, DEFAULT_PCA_CONFIG)]
        self.controllers = []

    def tearDown(self):
        for controller in self.controllers:
            controller.close()
        self.temp.cleanup()

    def controller(self, **kwargs):
        controller = LiveController(*self.configs, Path(self.temp.name)/'logs', source_factory=MarkerSource,
                                    algorithm=RedCapAlgorithm(), **kwargs)
        self.controllers.append(controller)
        return controller

    def wait_for(self, predicate):
        until = time.monotonic()+4
        while time.monotonic() < until:
            if predicate():
                return
            time.sleep(.01)
        self.fail('Timed out')

    def test_preview_off_still_decides_but_never_serves_pixels(self):
        controller = self.controller(preview='off')
        controller.start()
        self.wait_for(lambda: (controller.state()['vision']['decision'] or {}).get('selected_sector') == 'S1')
        self.assertIsNone(controller.jpeg)
        state = controller.state()['vision']['privacy']
        self.assertEqual(state['preview'], 'off')
        self.assertFalse(state['frames_written_to_disk'])
        server = make_server(controller, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(f'http://127.0.0.1:{server.server_port}/stream.mjpg', timeout=3)
            self.assertEqual(caught.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()

    def test_default_preview_is_pixelated_and_logs_hold_no_images(self):
        controller = self.controller()
        controller.start()
        self.wait_for(lambda: controller.jpeg is not None)
        self.assertEqual(controller.state()['vision']['privacy']['preview'], 'pixelate')
        controller.close()
        media = [p for p in Path(self.temp.name).rglob('*')
                 if p.suffix.lower() in ('.jpg', '.jpeg', '.png', '.mp4', '.avi', '.npy', '.npz')]
        self.assertEqual(media, [])


class ThermalTests(unittest.TestCase):
    def test_detector_splits_people_from_heat_sources(self):
        detector = ThermalPersonDetector()
        people = detector.detect(thermal_scene(people=((80, 120), (180, 60))))
        self.assertEqual(len(people), 2)
        self.assertEqual(sorted(round(p.center[0]/20) for p in people), [4, 9])
        heat = detector.heat_sources()
        self.assertEqual(len(heat), 1)
        self.assertAlmostEqual(heat[0].x, 250/320, delta=.02)
        self.assertGreater(heat[0].delta_t, 30)

    def test_warm_ring_around_stove_is_not_a_person(self):
        detector = ThermalPersonDetector()
        self.assertEqual(detector.detect(thermal_scene(people=())), [])
        self.assertEqual(len(detector.heat_sources()), 1)

    def test_rejects_rgb_frames(self):
        with self.assertRaises(ValueError):
            ThermalPersonDetector().detect(np.zeros((24, 32, 3), np.uint8))

    def test_thermal_v2_tracks_person_and_feeds_heat_source_to_objectives(self):
        algorithm = build_multi_algorithm('thermal_v2')
        decision = None
        for i in range(8):
            decision = algorithm.process(Frame(i, i*.1, thermal_scene()))
        ids = [h.id for h in algorithm.policy.objectives.heat_sources]
        self.assertEqual(ids, ['thermal_hot0'])
        confirmed = [t for t in decision['targets'] if t['state'] == 'confirmed']
        self.assertEqual(len(confirmed), 1)
        self.assertLess(confirmed[0]['center_px'][0], 160)

    def test_serial_lines_and_npz_replay(self):
        good = 'T,'+','.join(['24.5']*768)
        self.assertEqual(parse_thermal_line(good).shape, (24, 32))
        for bad in ('T,1,2,3', 'hello', 'T,'+','.join(['nan']*768), b'T,'+b','.join([b'x']*768)):
            self.assertIsNone(parse_thermal_line(bad))
        frames = list(ThermalSerialSource(None, lines=iter([b'noise\n', good.encode(), good.encode()])))
        self.assertEqual([f.index for f in frames], [0, 1])
        self.assertEqual(frames[0].image.shape, (240, 320))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'thermal_raw.npz'
            np.savez(path, temperature_c=np.full((3, 24, 32), 25, 'float32'),
                     read_end_monotonic_ns=np.array([0, 250_000_000, 500_000_000]))
            frames = list(ThermalNpzSource(path))
            self.assertEqual([round(f.time_s, 2) for f in frames], [0, .25, .5])

    def test_cli_requires_thermal_algorithm_with_thermal_source(self):
        result = subprocess.run([sys.executable, '-m', 'aircon_control.web_server', '--thermal-npz', 'x.npz'],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 2)
        self.assertIn('thermal_v2', result.stderr)


if __name__ == '__main__':
    unittest.main()
