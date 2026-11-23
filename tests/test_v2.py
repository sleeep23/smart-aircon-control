import json
import math
import unittest

import cv2
import numpy as np

from aircon_control.comfort import ComfortState, ExposureGovernor, comfort_band, discomfort_index
from aircon_control.core import Detection
from aircon_control.depth import BBoxSizeRange, MonocularDepthRange, ThrottledRange
from aircon_control.geometry import (FloorHomographyGeometry, ImagePolarGeometry, apply_homography,
                                     fit_homography, focal_px_from_fov, range_from_bbox)
from aircon_control.latency import EveryN, LatencyStats, RoiPlanner, percentile
from aircon_control.louver import DEFAULT_CONFIG, LouverCommandBuilder
from aircon_control.multi_algorithm import MultiTargetAlgorithm, HsvDetector
from aircon_control.algorithms import load_algorithm
from aircon_control.simulate import run
from aircon_control.sources import Frame
from aircon_control.thermal import hotspots, map_rgb_box, newton_fit, roi_series
from aircon_control.tracking import MultiTargetTracker, Track
from aircon_control.zone_policy import ZonePolicyV2

SIZE = (1000, 1000)


def det(x, y, score=.9, side=40):
    return Detection((x, y), (x-side/2, y-side/2, side, side), side*side, score)


def at(angle, radius=250):
    a = math.radians(angle)
    return 500+radius*math.cos(a), 500-radius*math.sin(a)


def track(tid, angle, radius=250, score=.9, state='confirmed', velocity=(0., 0.), t=0.):
    x, y = at(angle, radius)
    return Track(tid, (x, y), (x-20, y-20, 40, 40), score, t, t, velocity=velocity, hits=5, state=state)


class TrackerTests(unittest.TestCase):
    def test_two_targets_keep_ids_and_single_frame_false_positive_never_confirms(self):
        tracker = MultiTargetTracker(min_hits=3)
        for i in range(5):
            dets = [det(200+i*5, 500), det(800-i*5, 500)]
            if i == 2:
                dets.append(det(500, 100, score=.3))  # one-frame blip
            confirmed = tracker.step(i*.1, dets, SIZE)
        self.assertEqual(sorted(t.id for t in confirmed), [1, 2])
        self.assertLess(confirmed[0].center[0], 300)

    def test_occlusion_coasts_then_reacquires_same_id_then_expires(self):
        tracker = MultiTargetTracker(min_hits=2, coast_s=.5)
        for i in range(4):
            tracker.step(i*.1, [det(300+10*i, 500)], SIZE)
        coasting = tracker.step(.4, [], SIZE)
        self.assertEqual([(t.id, t.state) for t in coasting], [(1, 'coasting')])
        self.assertGreater(coasting[0].predict(.4)[0], 330)  # predicted forward, not frozen
        back = tracker.step(.6, [det(360, 500)], SIZE)
        self.assertEqual([(t.id, t.state) for t in back], [(1, 'confirmed')])
        self.assertEqual(tracker.step(1.2, [], SIZE), [])

    def test_rejects_bad_time_and_parameters(self):
        tracker = MultiTargetTracker()
        tracker.step(1., [], SIZE)
        with self.assertRaises(ValueError):
            tracker.step(1., [], SIZE)
        with self.assertRaises(ValueError):
            MultiTargetTracker(alpha=0)


class GeometryTests(unittest.TestCase):
    def test_image_polar_matches_v1_convention(self):
        g = ImagePolarGeometry()
        bearing, radius = g.locate(at(60), SIZE)
        self.assertAlmostEqual(bearing, 60, places=6)
        self.assertAlmostEqual(radius, 250/math.hypot(*SIZE))

    def test_homography_recovers_perspective_mapping(self):
        truth = [[.8, .1, -300], [.05, 1.2, -500], [.0002, .0004, 1]]
        image = [(100, 100), (900, 120), (950, 800), (60, 820), (500, 450)]
        floor = [apply_homography(truth, p) for p in image]
        h = fit_homography(image, floor)
        for p in [(300, 300), (700, 600)]:
            for a, b in zip(apply_homography(h, p), apply_homography(truth, p)):
                self.assertAlmostEqual(a, b, places=4)
        geometry = FloorHomographyGeometry(image, floor, SIZE)
        self.assertLess(geometry.rms_error_m, 1e-6)
        self.assertEqual(geometry.range_unit, 'm')
        # Processing at half resolution maps to the same floor point.
        self.assertAlmostEqual(geometry.floor((150, 150), (500, 500))[0], apply_homography(truth, (300, 300))[0], places=4)

    def test_collinear_points_rejected_and_pinhole_range(self):
        with self.assertRaises(ValueError):
            fit_homography([(0, 0), (1, 1), (2, 2), (3, 3)], [(0, 0), (1, 1), (2, 2), (3, 3)])
        focal = focal_px_from_fov(1280, 90)
        self.assertAlmostEqual(focal, 640)
        self.assertAlmostEqual(range_from_bbox((0, 0, 32, 30), focal_px=focal, object_size_m=.03), .6)


class ComfortTests(unittest.TestCase):
    def test_discomfort_index_and_bands(self):
        self.assertAlmostEqual(discomfort_index(30, 60), 79.84, places=2)
        self.assertEqual(comfort_band(65)[1], 'diffuse')
        self.assertEqual(comfort_band(70)[1], 'indirect')
        self.assertEqual(comfort_band(77)[1], 'direct_limited')
        self.assertEqual(comfort_band(85)[1], 'direct')
        self.assertEqual(ComfortState(30, 60).as_dict()['band'], 'uncomfortable')
        with self.assertRaises(ValueError):
            discomfort_index(25, 120)

    def test_exposure_governor_duty_cycle(self):
        g = ExposureGovernor(max_direct_s=2, rest_s=1)
        self.assertEqual([g.mode(1, t) for t in (0, 1.9, 2.0, 2.5, 3.0)],
                         ['direct', 'direct', 'indirect', 'indirect', 'direct'])
        g.forget(set())
        self.assertEqual(g.state, {})


class ZonePolicyTests(unittest.TestCase):
    def confirm(self, policy, tracks, start=0., steps=6, comfort=None):
        out = None
        for i in range(steps):
            out = policy.step(start+i*.1, tracks, SIZE, comfort)
        return out

    def test_single_target_plans_its_sector_backwards_compatible(self):
        out = self.confirm(ZonePolicyV2(blend_deg=0), [track(1, 0)])
        self.assertEqual(out['status'], 'tracking')
        self.assertEqual(out['sector_plan'], {'S1': 60.0})
        self.assertEqual(out['selected_sector'], 'S1')
        self.assertEqual(out['targets'][0]['aim'], 'direct')

    def test_boundary_blend_opens_neighbour(self):
        out = self.confirm(ZonePolicyV2(blend_deg=10), [track(1, 25)])
        self.assertEqual(set(out['sector_plan']), {'S1', 'S2'})

    def test_indirect_aims_beside_person_and_avoids_occupied_neighbour(self):
        out = self.confirm(ZonePolicyV2(strategy='indirect', blend_deg=0, max_active_sectors=6),
                           [track(1, 5), track(2, 60)])
        aims = {t['track_id']: t['aim_sector'] for t in out['targets']}
        self.assertEqual(aims[1], 'S6')  # S2 is occupied by track 2, so go the other way
        self.assertNotIn('S1', out['sector_plan'])

    def test_indirect_side_is_sticky_under_jitter(self):
        policy = ZonePolicyV2(strategy='indirect', blend_deg=0)
        aims = []
        for i in range(20):
            out = policy.step(i*.1, [track(1, 120+(3 if i % 2 else -3))], SIZE)
            aims.append(out['targets'][0]['aim_sector'])
        self.assertEqual(len({a for a in aims if a}), 1)

    def test_overflow_time_shares_every_sector(self):
        policy = ZonePolicyV2(blend_deg=0, max_active_sectors=2, share_period_s=1.)
        tracks = [track(i+1, b) for i, b in enumerate((0, 60, 120, 180, 240))]
        served = set()
        for i in range(80):
            out = policy.step(i*.1, tracks, SIZE)
            self.assertLessEqual(len(out['sector_plan']), 2)
            served |= set(out['sector_plan'])
        self.assertTrue(out['overflow'])
        self.assertEqual(served, {'S1', 'S2', 'S3', 'S4', 'S5'})

    def test_deadzone_becomes_diffuse_pattern(self):
        out = self.confirm(ZonePolicyV2(), [track(1, 0, radius=5)])
        self.assertEqual(out['reason'], 'diffuse_pattern')
        self.assertEqual(len(out['sector_plan']), 6)

    def test_auto_strategy_follows_discomfort_index(self):
        cases = [((22, 40), 'diffuse'), ((27, 50), 'indirect'), ((33, 80), 'direct')]
        for comfort, expected in cases:
            out = self.confirm(ZonePolicyV2(strategy='auto', blend_deg=0), [track(1, 0)],
                               comfort=dict(temp_c=comfort[0], rh_percent=comfort[1]))
            self.assertEqual(out['effective_strategy'], expected)
        self.assertEqual(self.confirm(ZonePolicyV2(strategy='auto'), [track(1, 0)])['effective_strategy'], 'direct')

    def test_throw_angle_follows_range_and_lead_only_for_moving_targets(self):
        policy = ZonePolicyV2(blend_deg=0, throw=dict(near=.1, far=.3, near_deg=70, far_deg=40))
        near = self.confirm(policy, [track(1, 0, radius=.1*math.hypot(*SIZE))])
        self.assertEqual(near['sector_plan'], {'S1': 70})
        policy = ZonePolicyV2(blend_deg=0, lead_s=1., hysteresis_deg=0, min_hold_s=0, confirm_s=0)
        still = policy.step(0, [track(1, 25, velocity=(5, 0))], SIZE)
        moving = ZonePolicyV2(blend_deg=0, lead_s=1., confirm_s=0).step(0, [track(1, 25, velocity=(0, -300))], SIZE)
        self.assertEqual(still['selected_sector'], 'S1')
        self.assertEqual(moving['selected_sector'], 'S2')

    def test_lost_targets_release_state(self):
        policy = ZonePolicyV2()
        self.confirm(policy, [track(1, 0)])
        out = policy.step(5, [], SIZE)
        self.assertEqual(out['status'], 'target_lost')
        self.assertEqual(policy.latches, {})


class BuilderPlanTests(unittest.TestCase):
    def setUp(self):
        self.builder = LouverCommandBuilder(json.loads(DEFAULT_CONFIG.read_text()))

    def test_sector_plan_opens_several_louvers_clipped(self):
        cmd = self.builder.build(dict(time_s=1, status='tracking', selected_sector='S2', raw_center_px=[1, 1],
                                      sector_plan={'S2': 50, 'S5': 200}))
        self.assertEqual(cmd['mode'], 'target')
        self.assertEqual(cmd['louver_deg'], [0, 50, 0, 0, 75, 0])
        self.assertEqual(cmd['active_louvers'], ['L2', 'L5'])
        self.assertEqual(cmd['target_louver'], 'L2')

    def test_plan_ignored_when_stale_and_malformed_plan_rejected(self):
        cmd = self.builder.build(dict(time_s=1, status='tracking', sector_plan={'S1': 60}), stop_reason='camera_stale')
        self.assertEqual(cmd['mode'], 'idle')
        with self.assertRaises(ValueError):
            self.builder.build(dict(time_s=1, status='tracking', sector_plan={'S9': 60}))


class LatencyAndDepthTests(unittest.TestCase):
    def test_percentile_stats_and_every_n(self):
        self.assertEqual(percentile([1, 2, 3, 4], .5), 2.5)
        stats = LatencyStats()
        stats.add(dict(detect=10))
        stats.add(dict(detect=20))
        self.assertEqual(stats.summary()['detect']['max'], 20)
        gate = EveryN(3)
        self.assertEqual([gate.due() for _ in range(6)], [True, False, False, True, False, False])

    def test_roi_planner_full_then_crop_then_periodic_full(self):
        planner = RoiPlanner(full_every=3)
        tracks = [track(1, 0)]
        plans = [planner.plan(tracks, SIZE, 0) for _ in range(4)]
        self.assertIsNone(plans[0])
        x1, y1, x2, y2 = plans[1]
        self.assertTrue(x1 < 750 < x2 and y1 < 500 < y2)
        self.assertEqual((x1 % 32, y1 % 32), (0, 0))
        self.assertIsNone(plans[3])
        self.assertIsNone(planner.plan([track(1, 0, state='coasting')], SIZE, 0))

    def test_depth_providers(self):
        image = np.zeros((100, 100, 3), np.uint8)
        tracks = [Track(1, (50, 50), (40, 40, 20, 20), .9, 0, 0)]
        bbox = BBoxSizeRange(focal_px=100, object_size_m=.2)
        self.assertAlmostEqual(bbox.estimate(image, tracks)[1], 1.)

        class FakeSession:
            calls = 0

            def run(self, _names, feeds):
                FakeSession.calls += 1
                tensor = next(iter(feeds.values()))
                self_shape = tensor.shape
                assert self_shape == (1, 3, 28, 28)
                return [np.full((1, 28, 28), 4., np.float32)]
        depth = MonocularDepthRange(session=FakeSession(), input_size=28, reference=bbox)
        self.assertAlmostEqual(depth.estimate(image, tracks)[1], 1.)  # scale aligned to bbox range
        throttled = ThrottledRange(depth, every_n=3)
        for _ in range(3):
            throttled.estimate(image, tracks)
        self.assertEqual(FakeSession.calls, 2)


class ThermalTests(unittest.TestCase):
    def test_newton_fit_recovers_cooling_constant(self):
        t = np.linspace(0, 600, 50)
        values = 24+(60-24)*np.exp(-.003*t)
        fit = newton_fit(t, values, ambient=24)
        self.assertAlmostEqual(fit['k_per_min'], .18, places=3)
        self.assertGreater(fit['r2'], .999)
        self.assertAlmostEqual(newton_fit(t, values)['k_per_min'], .18, delta=.02)

    def test_roi_hotspot_and_rgb_mapping(self):
        frames = np.full((3, 24, 32), 22., np.float32)
        frames[:, 10:13, 20:23] = [[[40.]], [[38.]], [[36.]]]
        self.assertEqual(list(roi_series(frames, (20, 10, 23, 13))), [40, 38, 36])
        spots = hotspots(frames[0])
        self.assertAlmostEqual(spots[0][0], 21.5, delta=1)
        self.assertEqual(map_rgb_box((640, 360, 40, 30), (1280, 720)), (16, 12, 17, 13))


class MultiAlgorithmTests(unittest.TestCase):
    def test_hsv_multi_target_pipeline_end_to_end(self):
        algorithm = MultiTargetAlgorithm(HsvDetector(), policy=ZonePolicyV2(blend_deg=0, confirm_s=0))
        decision = None
        for i in range(6):
            image = np.full((480, 640, 3), 255, np.uint8)
            cv2.circle(image, (560, 240), 14, (0, 0, 255), -1)   # S1 (image right)
            cv2.circle(image, (80, 240), 14, (0, 0, 255), -1)    # S4 (image left)
            decision = algorithm.process(Frame(i, i*.1, image))
        self.assertEqual(set(decision['sector_plan']), {'S1', 'S4'})
        self.assertIn('detect', decision['latency']['stages_ms'])
        self.assertEqual(len(decision['targets']), 2)

    def test_registry_builds_red_cap_v2(self):
        algorithm = load_algorithm('red_cap_v2', origin=(.5, .5), offset_deg=0, strategy='indirect')
        self.assertEqual(algorithm.metadata['strategy'], 'indirect')


class SimulationTests(unittest.TestCase):
    def test_v2_beats_v1_on_dropouts_and_boundary_without_more_moves(self):
        for scenario in ('occlusion', 'boundary_dwell'):
            v1, v2 = run(scenario, 'v1'), run(scenario, 'v2_direct')
            self.assertGreater(v2['served'], v1['served']+.2, scenario)
            self.assertLessEqual(v2['moves'], v1['moves'], scenario)

    def test_budget_and_indirect_tradeoffs(self):
        crowd2, crowd3 = run('crowd_5', 'v2_direct'), run('crowd_5', 'v2_budget3')
        self.assertGreater(crowd3['served'], crowd2['served'])
        direct, indirect = run('false_positives', 'v2_direct'), run('false_positives', 'v2_indirect')
        self.assertLess(indirect['max_direct_s'], direct['max_direct_s'])
        self.assertGreater(indirect['beside'], .5)


if __name__ == '__main__':
    unittest.main()
