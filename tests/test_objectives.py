import math
import unittest

import numpy as np

from aircon_control.geometry import ImagePolarGeometry
from aircon_control.objectives import AvoidZone, HeatSource, ObjectiveModel, heat_sources_from_thermal, reach
from aircon_control.simulate import run
from aircon_control.tracking import Track
from aircon_control.zone_policy import ZonePolicyV2

SIZE = (1000, 1000)
GEOMETRY = ImagePolarGeometry()


def xy(angle, radius):
    a = math.radians(angle)
    return 500+radius*math.cos(a), 500-radius*math.sin(a)


def norm(angle, radius):
    x, y = xy(angle, radius)
    return dict(x=x/SIZE[0], y=y/SIZE[1])


def person(tid, angle, radius=250):
    x, y = xy(angle, radius)
    return Track(tid, (x, y), (x-20, y-20, 40, 40), .9, 0, 0, hits=5, state='confirmed')


STOVE = HeatSource('stove', delta_t=8, radius=.12, **norm(15, 300))


def settle(policy, tracks, steps=8):
    out = None
    for i in range(steps):
        out = policy.step(i*.1, tracks, SIZE)
    return out


class ObjectiveModelTests(unittest.TestCase):
    def test_reach_profile(self):
        self.assertEqual(reach(0, 10), 1)
        self.assertAlmostEqual(reach(0, 45), .5)
        self.assertEqual(reach(0, 90), 0)

    def test_heat_source_raises_need_in_cooling_and_lowers_it_in_heating(self):
        cool = ObjectiveModel(mode='cool', room_temp_c=26, setpoint_c=24, heat_sources=[STOVE])
        near, far = xy(0, 250), xy(120, 250)
        need_near, t_near, (influence, source) = cool.need(GEOMETRY, near, SIZE)
        need_far, _, _ = cool.need(GEOMETRY, far, SIZE)
        self.assertGreater(need_near, 2*need_far)
        self.assertGreater(t_near, 30)
        self.assertEqual(source.id, 'stove')
        heat = ObjectiveModel(mode='heat', room_temp_c=18, setpoint_c=22, heat_sources=[STOVE])
        self.assertEqual(heat.need(GEOMETRY, near, SIZE)[0], 0)
        self.assertGreater(heat.need(GEOMETRY, far, SIZE)[0], 3)

    def test_avoid_zone_excludes_its_sector_and_unit_cover_excludes_all(self):
        model = ObjectiveModel(avoid_zones=[AvoidZone('crib', radius=.03, **norm(60, 250))])
        self.assertEqual(model.excluded_sectors(GEOMETRY, SIZE), {1})
        edge = ObjectiveModel(avoid_zones=[AvoidZone('crib', radius=.03, **norm(30, 250))])
        self.assertEqual(edge.excluded_sectors(GEOMETRY, SIZE), {0, 1})
        cover = ObjectiveModel(avoid_zones=[AvoidZone('unit', x=.5, y=.5, radius=.1)])
        self.assertEqual(len(cover.excluded_sectors(GEOMETRY, SIZE)), 6)

    def test_surplus_only_for_passive_sources_in_cooling(self):
        wall = HeatSource('wall', delta_t=4, radius=.1, kind='passive', **norm(180, 300))
        model = ObjectiveModel(heat_sources=[STOVE, wall], surplus_weight=.1)
        self.assertEqual(set(model.surplus_demands(GEOMETRY, SIZE, set())), {3})
        self.assertEqual(model.surplus_demands(GEOMETRY, SIZE, {3}), {})
        heat = ObjectiveModel(mode='heat', heat_sources=[wall])
        self.assertEqual(heat.surplus_demands(GEOMETRY, SIZE, set()), {})

    def test_config_round_trip_and_validation(self):
        model = ObjectiveModel.from_dict(dict(mode='heat', heat_sources=[dict(id='h', x=.1, y=.2, delta_t=5, radius=.1)],
                                              avoid_zones=[dict(id='z', x=.3, y=.3, radius=.05)]))
        self.assertEqual(model.describe()['heat_sources'][0]['id'], 'h')
        with self.assertRaises(ValueError):
            ObjectiveModel(mode='dry')
        with self.assertRaises(ValueError):
            HeatSource('bad', .1, .1, 5, 0)

    def test_thermal_hotspots_become_heat_sources(self):
        frame = np.full((24, 32), 22., np.float32)
        frame[10:13, 24:27] = 40.
        sources = heat_sources_from_thermal(frame)
        self.assertEqual(len(sources), 1)
        self.assertAlmostEqual(sources[0].x, 25.5/32, delta=.05)
        self.assertAlmostEqual(sources[0].delta_t, 18, delta=1)


class ObjectivePolicyTests(unittest.TestCase):
    def test_person_next_to_stove_wins_single_louver_not_the_stove(self):
        model = ObjectiveModel(heat_sources=[STOVE])
        out = settle(ZonePolicyV2(objectives=model, max_active_sectors=1, blend_deg=0),
                     [person(1, 0), person(2, 120)])
        self.assertEqual(out['sector_plan'], {'S1': 60.0})
        needs = {t['track_id']: t['need'] for t in out['targets']}
        self.assertGreater(needs[1], needs[2])
        self.assertEqual(out['targets'][0]['dominant_source'], 'stove')

    def test_heating_mode_flips_priority(self):
        model = ObjectiveModel(mode='heat', room_temp_c=18, setpoint_c=22, heat_sources=[STOVE])
        out = settle(ZonePolicyV2(objectives=model, max_active_sectors=1, blend_deg=0),
                     [person(1, 0), person(2, 120)])
        self.assertEqual(out['sector_plan'], {'S3': 60.0})
        self.assertEqual(out['targets'][0]['aim'], 'no_thermal_need')

    def test_avoid_zone_redirects_direct_aim(self):
        model = ObjectiveModel(room_temp_c=28, avoid_zones=[AvoidZone('crib', radius=.03, **norm(65, 200))])
        out = settle(ZonePolicyV2(objectives=model, blend_deg=0), [person(1, 60)])
        self.assertNotIn('S2', out['sector_plan'])
        self.assertTrue(out['targets'][0]['redirected_by_avoid_zone'])
        self.assertEqual(out['objective']['excluded_sectors'], ['S2'])

    def test_indirect_intercepts_heat_plume(self):
        model = ObjectiveModel(heat_sources=[STOVE])
        out = settle(ZonePolicyV2(objectives=model, strategy='indirect'), [person(1, 0), person(2, 120)])
        aims = {t['track_id']: (t['aim'], t['aim_sector']) for t in out['targets']}
        self.assertEqual(aims[1], ('intercept', 'S2'))
        self.assertEqual(aims[2], ('intercept', 'S2'))
        self.assertEqual(out['sector_plan'], {'S2': 60.0})

    def test_surplus_never_runs_in_an_empty_room(self):
        wall = HeatSource('wall', delta_t=4, radius=.1, kind='passive', **norm(180, 300))
        policy = ZonePolicyV2(objectives=ObjectiveModel(heat_sources=[wall]))
        self.assertEqual(policy.step(0, [], SIZE)['sector_plan'], {})
        out = settle(ZonePolicyV2(objectives=ObjectiveModel(heat_sources=[wall]), blend_deg=0), [person(1, 0)])
        self.assertEqual(set(out['sector_plan']), {'S1', 'S4'})
        self.assertTrue(out['objective']['surplus_used'])

    def test_no_need_means_no_airflow(self):
        model = ObjectiveModel(room_temp_c=22, setpoint_c=24)
        out = settle(ZonePolicyV2(objectives=model), [person(1, 0)])
        self.assertEqual(out['sector_plan'], {})
        self.assertEqual(out['reason'], 'no_thermal_need')


class ObjectiveSimulationTests(unittest.TestCase):
    def test_stove_priority_and_heat_flip(self):
        unaware = run('stove_two_people', 'v2_direct')['served_by_person']
        cool = run('stove_two_people', 'v2_objective')['served_by_person']
        heat = run('stove_two_people', 'v2_objective_heat')['served_by_person']
        self.assertLess(abs(unaware[0]-unaware[1]), .2)
        self.assertGreater(cool[0], 2*cool[1])
        self.assertGreater(cool[1], 0)  # need-weighted fair share, not starvation
        self.assertGreater(heat[1], .8)
        self.assertEqual(heat[0], 0)

    def test_avoid_zone_never_opened(self):
        self.assertGreater(run('avoid_crib', 'v2_direct')['avoid_open'], .5)
        aware = run('avoid_crib', 'v2_objective')
        self.assertEqual(aware['avoid_open'], 0)
        self.assertGreater(aware['beside'], .8)


if __name__ == '__main__':
    unittest.main()
