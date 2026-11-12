"""A slow but updating preview must not make an expired observation actionable."""
import unittest

from aircon_control.vision_freshness import freshness_state


class VisionFreshnessTests(unittest.TestCase):
    def state(self, now=10.8, observed_at=10., preview_updated_at=10.7, status='running', valid_for_ms=1200):
        return freshness_state(now, observed_at=observed_at,
            preview_updated_at=preview_updated_at, camera_status=status, valid_for_ms=valid_for_ms)

    def test_yolo_observation_remains_usable_after_half_a_second(self):
        state = self.state()
        self.assertFalse(state['stale'])
        self.assertFalse(state['preview_stale'])
        self.assertAlmostEqual(state['frame_age_s'], .8)
        self.assertAlmostEqual(state['preview_age_s'], .1)

    def test_frozen_preview_expires_even_if_camera_status_remains_running(self):
        self.assertFalse(self.state(now=15.69)['preview_stale'])
        self.assertTrue(self.state(now=15.7)['preview_stale'])

    def test_error_and_eof_override_a_recent_preview(self):
        for status in ('starting', 'error', 'ended'):
            with self.subTest(status=status):
                state = self.state(status=status)
                self.assertTrue(state['stale'])
                self.assertTrue(state['preview_stale'])

    def test_startup_without_a_frame_has_no_fresh_preview(self):
        state = self.state(observed_at=None, preview_updated_at=None)
        self.assertIsNone(state['frame_age_s'])
        self.assertIsNone(state['preview_age_s'])
        self.assertTrue(state['stale'])
        self.assertTrue(state['preview_stale'])

    def test_control_observation_expires_at_1200_ms(self):
        self.assertFalse(self.state(now=1.199, observed_at=0., preview_updated_at=1.1)['stale'])
        state = self.state(now=1.2, observed_at=0., preview_updated_at=1.1)
        self.assertTrue(state['stale'])
        self.assertFalse(state['preview_stale'])

    def test_explicit_shorter_lifetime_is_still_honoured(self):
        self.assertTrue(self.state(valid_for_ms=500)['stale'])


if __name__ == '__main__':
    unittest.main()
