import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from aircon_control.demo import main


class DemoRendererTests(unittest.TestCase):
    def test_renders_annotated_video_summary_and_contact_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            video = tmp/'caps.avi'
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 10, (640, 480))
            for i in range(30):
                image = np.full((480, 640, 3), 255, np.uint8)
                cv2.circle(image, (560, 240), 14, (0, 0, 255), -1)  # S1
                cv2.circle(image, (80, 240), 14, (0, 0, 255), -1)   # S4
                writer.write(image)
            writer.release()
            out = tmp/'demo'
            main(['--video', str(video), '--output', str(out), '--algorithm', 'red_cap_v2', '--height', '240'])
            summary = json.loads((out/'summary.json').read_text())
            self.assertEqual(summary['frames'], 30)
            self.assertGreater(summary['frames_with_plan'], 20)
            self.assertGreater(summary['louver_open_s']['L1'], 0)
            self.assertGreater(summary['louver_open_s']['L4'], 0)
            self.assertEqual(summary['louver_open_s']['L3'], 0)
            self.assertTrue((out/'contact_sheet.png').is_file())
            capture = cv2.VideoCapture(str(out/'demo.mp4'))
            ok, frame = capture.read()
            capture.release()
            self.assertTrue(ok)
            self.assertEqual(frame.shape[0], 240)
            decisions = (out/'decisions.jsonl').read_text().splitlines()
            self.assertEqual(len(decisions), 30)


if __name__ == '__main__':
    unittest.main()


class FisheyeUnwarpTests(unittest.TestCase):
    def test_unwarped_detection_maps_back_to_fisheye_position(self):
        import math
        from aircon_control.multi_algorithm import FisheyeUnwarpDetector, HsvDetector
        detector = FisheyeUnwarpDetector(HsvDetector())
        for angle_deg in (40, 200, 359):
            image = np.full((800, 800, 3), 255, np.uint8)
            a = math.radians(angle_deg)
            x, y = 400+250*math.cos(a), 400-250*math.sin(a)
            cv2.circle(image, (round(x), round(y)), 14, (0, 0, 255), -1)
            found = detector.detect(image)
            self.assertEqual(len(found), 1, angle_deg)  # wrap padding must not duplicate
            self.assertLess(math.dist(found[0].center, (x, y)), 6, angle_deg)
