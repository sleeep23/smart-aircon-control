import math
import unittest

import cv2
import numpy as np

from aircon_control.core import Detection, RedCapDetector, SectorPolicy


def point(angle, radius=200):
    a = math.radians(angle)
    return Detection((500+radius*math.cos(a), 500-radius*math.sin(a)),
                     (0, 0, 40, 40), 1200, .9)


class PolicyTests(unittest.TestCase):
    def test_confirmation_and_missing_observation_never_emit_stale_aim(self):
        p = SectorPolicy(confirm_s=.4)
        self.assertIsNone(p.step(0, [point(0)], (1000, 1000))['selected_sector'])
        self.assertEqual(p.step(.4, [point(0)], (1000, 1000))['selected_sector'], 'S1')
        waiting = p.step(.5, [], (1000, 1000))
        self.assertEqual(waiting['status'], 'waiting')
        self.assertIsNone(waiting['raw_center_px'])
        self.assertIsNone(waiting['smoothed_center_px'])
        lost = p.step(1., [], (1000, 1000))
        self.assertEqual(lost['status'], 'target_lost')
        self.assertIsNone(lost['selected_sector'])

    def test_boundary_wrap_and_persistent_challenger(self):
        p = SectorPolicy(confirm_s=.2, min_hold_s=.5)
        p.step(0, [point(359)], (1000, 1000))
        self.assertEqual(p.step(.2, [point(1)], (1000, 1000))['selected_sector'], 'S1')
        self.assertEqual(p.step(.4, [point(34)], (1000, 1000))['selected_sector'], 'S1')
        p.step(.6, [point(45)], (1000, 1000))
        self.assertEqual(p.step(.8, [point(45)], (1000, 1000))['selected_sector'], 'S2')

    def test_jump_gate_then_reacquisition(self):
        p = SectorPolicy(confirm_s=0, max_jump_fraction=.05)
        p.step(0, [point(0)], (1000, 1000))
        self.assertIsNone(p.step(.1, [point(180)], (1000, 1000))['raw_center_px'])
        self.assertEqual(p.step(.7, [point(180)], (1000, 1000))['selected_sector'], 'S4')

    def test_center_has_no_direction_and_time_must_increase(self):
        p = SectorPolicy(confirm_s=0)
        self.assertEqual(p.step(0, [point(0, 0)], (1000, 1000))['status'], 'center_deadzone')
        with self.assertRaises(ValueError):
            p.step(0, [], (1000, 1000))

    def test_detector_red_circle_and_clipped_rejection(self):
        im = np.zeros((720, 1280, 3), np.uint8)
        cv2.circle(im, (400, 300), 30, (0, 0, 220), -1)
        detector = RedCapDetector()
        candidates = detector.detect(im)
        self.assertEqual(len(candidates), 1)
        self.assertLess(math.dist(candidates[0].center, (400, 300)), 1)
        im[:] = 0
        cv2.circle(im, (0, 300), 30, (0, 0, 220), -1)
        self.assertEqual(detector.detect(im), [])


if __name__ == '__main__':
    unittest.main()
