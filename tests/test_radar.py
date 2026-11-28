import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from aircon_control.algorithms import load_algorithm
from aircon_control.privacy import privacy_preview
from aircon_control.radar import (CanvasFloorGeometry, FloorCanvas, LD2450Source, RadarMount, RadarReplaySource,
                                  RadarScan, encode_ld2450, parse_ld2450)
from aircon_control.simulate import SENSORS, Person, _static, detections_at, run


class ParserTest(unittest.TestCase):
    def test_sign_encoding_and_units(self):
        frames, rest = parse_ld2450(encode_ld2450([(-782, 1713, -16)]))
        self.assertEqual(rest, b'')
        (x, y, speed), = frames[0]
        self.assertAlmostEqual(x, -.782)
        self.assertAlmostEqual(y, 1.713)
        self.assertAlmostEqual(speed, -.16)

    def test_datasheet_bytes(self):
        # x = 0x0E03 -> MSB 0 -> -782 mm; y = 0x86B1 -> +1713 mm; speed 0x8010 -> +16 cm/s
        raw = bytes.fromhex('AAFF0300' '0E03' 'B186' '1080' '6801' + '00'*16 + '55CC')
        (x, y, speed), = parse_ld2450(raw)[0][0]
        self.assertAlmostEqual(x, -.782)
        self.assertAlmostEqual(y, 1.713)
        self.assertAlmostEqual(speed, .16)

    def test_empty_slots_and_resync(self):
        good = encode_ld2450([(0, 2000, 0), (500, 1000, 0)])
        broken = good[:-2]+b'\x00\x00'
        frames, rest = parse_ld2450(b'\x01\x02'+broken+good+good[:7])
        self.assertEqual(len(frames), 1)
        self.assertEqual(len(frames[0]), 2)
        self.assertEqual(rest, good[:7])
        more, rest = parse_ld2450(rest+good[7:])
        self.assertEqual(len(more), 1)
        self.assertEqual(rest, b'')

    def test_drops_behind_and_out_of_range(self):
        frames, _ = parse_ld2450(encode_ld2450([(0, -100, 0), (0, 7000, 0), (100, 3000, 0)]))
        self.assertEqual(frames[0], [(.1, 3., 0.)])


class GeometryTest(unittest.TestCase):
    def test_mount_rotation(self):
        x, y = RadarMount((0, 0), 60).to_floor(0, 2)
        self.assertAlmostEqual(x, 1)
        self.assertAlmostEqual(y, 3**.5)
        # target to the sensor's right is clockwise (lower bearing) from boresight
        x, y = RadarMount((0, 0), 0).to_floor(1, 1)
        self.assertAlmostEqual(x, 1)
        self.assertAlmostEqual(y, -1)

    def test_mount_offset(self):
        x, y = RadarMount((1, -.5), 90).to_floor(0, 1)
        self.assertAlmostEqual(x, 1)
        self.assertAlmostEqual(y, .5)

    def test_canvas_round_trip_and_bearing(self):
        canvas = FloorCanvas()
        geometry = CanvasFloorGeometry(canvas)
        size = canvas.size
        for x, y, bearing in ((2, 0, 0), (0, 2, 90), (-1, -1, 225)):
            u, v = canvas.to_px(x, y)
            got_bearing, rng = geometry.locate((u, v), size)
            self.assertAlmostEqual(got_bearing, bearing)
            self.assertAlmostEqual(rng, (x*x+y*y)**.5)
            self.assertEqual(tuple(round(c, 6) for c in geometry.floor((u, v), size)), (x, y))

    def test_scan_shape(self):
        self.assertEqual(RadarScan([], FloorCanvas()).shape, (600, 600))


def _replay(path, rows):
    with open(path, 'w') as file:
        for t, targets in rows:
            file.write(json.dumps(dict(t=t, targets=targets))+'\n')


class EndToEndTest(unittest.TestCase):
    def test_replay_opens_target_sector(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'r.jsonl'
            # facing S3 (120 deg); target straight ahead 2.5 m -> S3
            _replay(path, [(k*.1, [[0, 2500, 0]]) for k in range(30)])
            algorithm = load_algorithm('radar_v2')
            for frame in RadarReplaySource(path, RadarMount((0, 0), 120)):
                decision = algorithm.process(frame)
        self.assertEqual(list(decision['sector_plan']), ['S3'])
        self.assertEqual(algorithm.metadata['geometry'], 'canvas_floor')

    def test_serial_source_with_injected_stream(self):
        frame = encode_ld2450([(0, 1500, 0)])
        source = LD2450Source(None, stream=iter([frame[:11], frame[11:]+frame]))
        frames = list(source)
        self.assertEqual(len(frames), 2)
        self.assertEqual([round(c, 3) for c in frames[0].image.targets[0][:2]], [1.5, 0.])

    def test_metre_objectives(self):
        algorithm = load_algorithm('radar_v2', objectives=dict(
            units='m', avoid_zones=[dict(id='crib', x=0, y=2, radius=.3)]))
        model = algorithm.policy.objectives
        self.assertAlmostEqual(model.avoid_zones[0].x, .5)
        self.assertAlmostEqual(model.avoid_zones[0].y, (300-100)/600)
        self.assertEqual(model.excluded_sectors(algorithm.policy.geometry, FloorCanvas().size), {1, 2})

    def test_metre_objectives_rejected_without_floor(self):
        with self.assertRaises(ValueError):
            load_algorithm('red_cap_v2', objectives=dict(units='m'))

    def test_preview_has_no_pixels_to_hide(self):
        scan = RadarScan([(1., 1., 0.)], FloorCanvas())
        self.assertEqual(privacy_preview(scan, 'pixelate').shape, (600, 600, 3))
        self.assertIsNone(privacy_preview(scan, 'off'))

    def test_cli_requires_radar_algorithm(self):
        result = subprocess.run([sys.executable, '-m', 'aircon_control.web_server', '--radar-replay', 'x.jsonl'],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 2)
        self.assertIn('radar_v2', result.stderr)


class SimulatorSensorTest(unittest.TestCase):
    def test_radar_caps_targets(self):
        people = [Person(_static(b, 240)) for b in (0, 60, 120, 180, 240)]
        rng = random.Random(0)
        for k in range(50):
            dets, truth = detections_at(k*.1, people, rng, jitter_px=6, miss_rate=0, fp_rate=0, sensor='radar')
            self.assertEqual(len(truth), 5)
            self.assertLessEqual(len(dets), 4)  # 3 targets + at most one ghost

    def test_wall_radar_fov(self):
        people = [Person(_static(180, 240))]
        rng = random.Random(0)
        seen = sum(len(detections_at(k*.1, people, rng, jitter_px=6, miss_rate=0, fp_rate=0,
                                     sensor='radar_wall')[0]) for k in range(100))
        self.assertLessEqual(seen, 5)  # ghosts only

    def test_static_drop(self):
        people = [Person(_static(0, 240))]
        rng = random.Random(1)
        seen = sum(len(detections_at(k*.1, people, rng, jitter_px=6, miss_rate=0, fp_rate=0,
                                     sensor='radar_static')[0]) for k in range(200))
        self.assertTrue(80 < seen < 130)

    def test_result_has_sensor_key(self):
        result = run('boundary_dwell', 'v2_direct', sensor='radar')
        self.assertEqual(result['sensor'], 'radar')
        self.assertIn('radar_wall', SENSORS)


if __name__ == '__main__':
    unittest.main()
