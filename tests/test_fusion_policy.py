import math
import unittest

from aircon_control.fusion_policy import ThermalAllocationPolicy
from aircon_control.tracking import Track


SIZE = (1000, 1000)


def target(identity, sector, *, state='confirmed', score=.9, bearing=None):
    angle = math.radians((sector-1)*60 if bearing is None else bearing)
    point = (500+300*math.cos(angle), 500-300*math.sin(angle))
    return Track(identity, point, (point[0]-10, point[1]-10, 20, 20), score, 0., 0., state=state)


def temperatures(*values):
    return {i+1: dict(temperature_c=value, temperature_status='measured') for i, value in enumerate(values)}


def policy(**kwargs):
    return ThermalAllocationPolicy(confirm_s=0, hold_s=0, hysteresis_deg=0, **kwargs)


class AllocationTests(unittest.TestCase):
    def test_runtime_zero_single_multi_diffuse_and_back(self):
        p = policy()
        self.assertEqual(p.step(0, [], SIZE)['integrated_mode'], 'idle')
        single = p.step(1, [target(1, 1)], SIZE, input_error='no thermal camera')
        self.assertEqual(single['sector_plan'], {'S1': 60.})
        self.assertIsNone(single['allocation_error'])
        multi = p.step(2, [target(1, 1), target(2, 2)], SIZE, temperatures(30, 32))
        self.assertEqual(multi['integrated_mode'], 'thermal')
        self.assertEqual(set(multi['sector_plan']), {'S1', 'S2'})
        many = [target(i, i) for i in range(1, 6)]
        diffuse = p.step(3, many, SIZE, input_error='thermal disconnected')
        self.assertEqual(diffuse['integrated_mode'], 'diffuse')
        self.assertEqual(list(diffuse['sector_plan'].values()), [30.]*6)
        single = p.step(4, [many[0]], SIZE)
        self.assertEqual(single['sector_plan'], {'S1': 60.})
        self.assertEqual(p.step(5, [], SIZE)['sector_plan'], {})

    def test_occupied_counts_actual_sectors_not_boundary_neighbours_or_tentative(self):
        p = policy()
        tracks = [target(i, i, bearing=(i-1)*60+29) for i in range(1, 5)]
        tracks.append(target(5, 5, state='tentative'))
        out = p.step(0, tracks, SIZE, temperatures(20, 22, 24, 26))
        self.assertEqual(out['person_count'], 4)
        self.assertEqual(out['occupied_sector_count'], 4)
        self.assertEqual(out['integrated_mode'], 'thermal')
        same = policy().step(0, [target(i, 1) for i in range(1, 7)], SIZE, temperatures(*range(20, 26)))
        self.assertEqual(same['person_count'], 6)
        self.assertEqual(same['occupied_sectors'], ['S1'])
        self.assertEqual(same['sector_plan'], {'S1': 60.})

    def test_temperature_formula_and_sector_sums_do_not_multiply_confidence(self):
        tracks = [target(1, 1, score=.99), target(2, 2, score=.3), target(3, 2, score=.5), target(4, 3)]
        out = policy(temperature_equal_c=0).step(0, tracks, SIZE, temperatures(20, 25, 30, 20))
        self.assertEqual([r['normalized_temperature'] for r in out['targets']], [0., .5, 1., 0.])
        self.assertEqual(out['sector_scores'], {'S1': 0., 'S2': 1.5, 'S3': 0.})
        self.assertEqual(set(out['active_sectors']), {'S1', 'S2'})

    def test_equal_temperature_and_zero_score_remain_candidates(self):
        out = policy().step(0, [target(1, 1), target(2, 2), target(3, 3)], SIZE, temperatures(30, 30.1, 30.05))
        self.assertEqual(out['sector_scores'], {'S1': 0., 'S2': 0., 'S3': 0.})
        self.assertEqual(out['active_sectors'], ['S1', 'S2'])

    def test_wait_is_per_id_unbounded_and_tie_prefers_longest_wait(self):
        p = policy(temperature_equal_c=0)
        tracks = [target(1, 1), target(2, 2), target(3, 3)]
        p.step(0, tracks, SIZE, temperatures(30, 30, 30))
        out = p.step(30, tracks, SIZE, temperatures(30, 30, 30))
        self.assertIn('S3', out['active_sectors'])
        self.assertEqual(out['targets'][2]['allocation_wait_s'], 30)
        self.assertEqual(out['targets'][2]['wait_s'], 0)
        self.assertEqual(out['targets'][2]['priority_score'], .5)
        p = policy()
        p.airflow_enabled = False
        for t in (0, 60, 120, 180):
            out = p.step(t, tracks, SIZE, temperatures(30, 30, 30))
        self.assertEqual([r['wait_s'] for r in out['targets']], [180.]*3)
        self.assertEqual([r['priority_score'] for r in out['targets']], [3.]*3)

    def test_score_tie_uses_longest_individual_wait_not_sector_number(self):
        p = policy(temperature_equal_c=0)
        tracks = [target(1, 1), target(2, 2), target(3, 3)]
        p.step(0, tracks, SIZE, temperatures(30, 30, 20))
        out = p.step(60, tracks, SIZE, temperatures(30, 30, 20))
        self.assertEqual(out['sector_scores'], {'S1': 1., 'S2': 1., 'S3': 1.})
        self.assertEqual(out['active_sectors'][0], 'S3')

    def test_normal_reallocation_and_minimum_hold(self):
        tracks = [target(1, 1), target(2, 2), target(3, 3)]
        p = policy()
        first = p.step(0, tracks, SIZE, temperatures(30, 31, 20))
        for t in (1, 29.99):
            out = p.step(t, tracks, SIZE, temperatures(20, 20, 50))
            self.assertEqual(set(out['active_sectors']), set(first['active_sectors']))
        self.assertIn('S3', p.step(30, tracks, SIZE, temperatures(20, 20, 50))['active_sectors'])
        p = policy(allocation_interval_s=10, min_airflow_s=60)
        first = p.step(0, tracks, SIZE, temperatures(30, 31, 20))
        for t in (10, 20, 30, 40, 50, 59):
            self.assertEqual(set(p.step(t, tracks, SIZE, temperatures(20, 20, 50))['active_sectors']), set(first['active_sectors']))
        self.assertIn('S3', p.step(60, tracks, SIZE, temperatures(20, 20, 50))['active_sectors'])

    def test_sixty_seconds_is_not_forced_rotation(self):
        p = policy()
        tracks = [target(1, 1), target(2, 1), target(3, 2), target(4, 3)]
        for t in (0, 30, 60):
            out = p.step(t, tracks, SIZE, temperatures(40, 40, 40, 20))
            self.assertIn('S1', out['active_sectors'])

    def test_selected_ids_follow_movement_and_loss_refills_without_interval(self):
        p = policy()
        tracks = [target(1, 1), target(2, 2), target(3, 3)]
        p.step(0, tracks, SIZE, temperatures(40, 35, 20))
        moved = p.step(1, [target(1, 4), tracks[1], tracks[2]], SIZE, temperatures(40, 35, 20))
        self.assertEqual(set(moved['active_sectors']), {'S4', 'S2'})
        self.assertEqual(moved['reason'], 'following_selected_targets')
        lost = p.step(2, tracks[1:], SIZE, temperatures(40, 35, 20))
        self.assertEqual(set(lost['active_sectors']), {'S2', 'S3'})
        self.assertEqual(lost['reason'], 'selected_target_lost')

    def test_error_cancels_hold_and_recovery_does_not_wait(self):
        p = policy()
        tracks = [target(1, 1), target(2, 2)]
        p.step(0, tracks, SIZE, temperatures(30, 40))
        error = p.step(1, tracks, SIZE, {1: dict(temperature_c=30)}, input_error='thermal_stale')
        self.assertEqual(error['status'], 'blocked')
        self.assertEqual(error['sector_plan'], {})
        self.assertIsNone(error['selected_sector'])
        self.assertTrue(p.step(2, tracks, SIZE, temperatures(30, 40))['sector_plan'])

    def test_sector_stabilisation_and_coasting_do_not_flicker_count(self):
        p = ThermalAllocationPolicy()
        t = target(1, 1)
        self.assertFalse(p.step(0, [t], SIZE)['sector_plan'])
        self.assertEqual(p.step(.4, [t], SIZE)['sector_plan'], {'S1': 60.})
        coast = target(1, 1, state='coasting')
        self.assertEqual(p.step(.5, [coast], SIZE)['person_count'], 1)
        self.assertEqual(p.step(.6, [target(1, 2)], SIZE)['sector_plan'], {'S1': 60.})
        self.assertEqual(p.step(1.4, [target(1, 2)], SIZE)['sector_plan'], {'S2': 60.})

    def test_invalid_parameters(self):
        for args in (dict(allocation_interval_s=0), dict(min_airflow_s=-1), dict(wait_scale_s=float('nan')), dict(temperature_equal_c=-.1)):
            with self.assertRaises(ValueError):
                policy(**args)


if __name__ == '__main__':
    unittest.main()
