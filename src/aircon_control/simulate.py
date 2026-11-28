"""Hardware-free policy evaluation: synthetic scenes -> policy -> real scheduler.

Generates ground-truth targets moving in image space, corrupts them like a real
detector would (pixel jitter, misses, occlusion gaps, false positives), runs each
policy, pushes its commands through the *real* ``LouverScheduler`` (servo speed,
batch interval, max simultaneous moves) and scores the *estimated louver pose*
against ground truth. No Raspberry Pi, camera or servo required.

    aircon-eval --output runs/eval            # all scenarios x all policies
    aircon-eval --scenario crowd_5 --policy v1 v2_direct --plot
    aircon-eval --scenario crowd_5 --policy v2_direct --sensor camera radar radar_wall --plot

Metrics (per run; people-time weighted):
  served      fraction of person-time whose own sector louver is open
  beside      ... whose own sector is closed but a neighbour is open (indirect air)
  unserved    ... with no open louver in own/neighbour sector
  false_open  fraction of open-louver-time aimed at sectors with nobody in/next to it
  worst_person  lowest per-person share of run time with own-sector airflow (fairness)
  max_direct  longest continuous direct exposure of any person [s]
  moves       scheduler move batches;   travel_deg  total commanded servo travel
  acquire_s   median delay from a person first appearing to receiving airflow
  handover_s  median delay after a person changes sector until airflow follows
"""
import argparse
import itertools
from dataclasses import dataclass
import json
import math
from pathlib import Path
import random
import statistics
import time
import uuid

from .core import Detection, SectorPolicy
from .geometry import ImagePolarGeometry
from .louver import DEFAULT_CONFIG, LouverCommandBuilder, LOUVERS
from .scheduler import DEFAULT_SCHEDULER_CONFIG, LouverScheduler
from .objectives import ObjectiveModel
from .tracking import MultiTargetTracker
from .zone_policy import N_SECTORS, WIDTH, ZonePolicyV2

SIZE = (1280, 720)
ORIGIN = (SIZE[0]/2, SIZE[1]/2)
PX_PER_M = 100  # scene scale assumption (docs/specs/radar-input.md section 8)

# Observation models. Radar values are assumptions from the LD2450 datasheet and user
# reports, not measurements: results are conditional on them.
SENSORS = {
    'camera': dict(cap=None, sigma_px=None, fov_deg=360, static_drop=0., fp_rate=None),
    'radar': dict(cap=3, sigma_px=.15*PX_PER_M, fov_deg=360, static_drop=0., fp_rate=.02),
    'radar_static': dict(cap=3, sigma_px=.15*PX_PER_M, fov_deg=360, static_drop=.5, fp_rate=.02),
    'radar_wall': dict(cap=3, sigma_px=.15*PX_PER_M, fov_deg=120, static_drop=0., fp_rate=.02),
}
STATIC_M_S = .1


def polar(bearing, radius):
    a = math.radians(bearing)
    return (ORIGIN[0]+radius*math.cos(a), ORIGIN[1]-radius*math.sin(a))


def true_sector(point):
    dx, dy = point[0]-ORIGIN[0], ORIGIN[1]-point[1]
    if math.hypot(dx, dy) < .03*math.hypot(*SIZE):
        return None
    return int(((math.degrees(math.atan2(dy, dx)) % 360)+WIDTH/2)//WIDTH) % N_SECTORS


@dataclass
class Person:
    path: object          # t -> (bearing, radius)
    gaps: tuple = ()      # (start, end) occlusion windows


def _static(b, r):
    return lambda t: (b, r)


def _norm(bearing, radius):
    x, y = polar(bearing, radius)
    return dict(x=x/SIZE[0], y=y/SIZE[1])


STOVE = dict(id='stove', delta_t=8, radius=.12, kind='active', **_norm(15, 300))
CRIB = dict(id='crib', radius=.04, **_norm(68, 200))


SCENARIOS = {
    'single_orbit': dict(duration=36, people=[Person(lambda t: (10*t, 250))],
                         note='one person walks a full circle (sector hand-over x6)'),
    'boundary_dwell': dict(duration=20, people=[Person(lambda t: (30+6*math.sin(t*2.1), 260))],
                           note='person stands on the S1/S2 edge (chatter stress test)'),
    'occlusion': dict(duration=20, people=[Person(lambda t: (-20+5*t, 240), gaps=((4, 4.7), (9, 9.8), (14, 14.6)))],
                      note='walks slowly; detector loses it 3 times for 0.6-0.8 s'),
    'false_positives': dict(duration=20, people=[Person(_static(120, 230))], fp_rate=.25,
                            note='static person + 25% chance per frame of a spurious detection'),
    'fast_walk': dict(duration=8, people=[Person(lambda t: (-30+40*t, 260))],
                      note='fast crossing, ~1 sector per 1.5 s (latency lead test)'),
    'under_unit': dict(duration=16, people=[Person(lambda t: (200 if t < 8 else 20, abs(t-8)*35+5))],
                       note='walks straight under the unit (direction undefined at centre)'),
    'multi_3': dict(duration=24, people=[Person(_static(0, 250)), Person(_static(120, 250)),
                                         Person(lambda t: (180+5*t, 230))],
                    note='two seated people + one walker'),
    'crowd_5': dict(duration=30, people=[Person(_static(b, 240)) for b in (0, 60, 120, 180, 240)],
                    note='five occupied sectors, louver budget 2 -> time sharing'),
    'stove_two_people': dict(duration=30, budget=1, people=[Person(_static(0, 250)), Person(_static(120, 250))],
                             objectives=dict(mode='cool', room_temp_c=26, setpoint_c=24, heat_sources=[STOVE]),
                             note='person A sits next to a stove, B is far; one louver only'),
    'avoid_crib': dict(duration=20, people=[Person(_static(60, 250))], avoid_sectors={1},
                       objectives=dict(mode='cool', room_temp_c=28, setpoint_c=24, avoid_zones=[CRIB]),
                       note='person stands beside a crib (avoid zone) in S2'),
}

POLICIES = ('v1', 'v2_nolead', 'v2_direct', 'v2_indirect', 'v2_auto', 'v2_budget3', 'v2_objective',
            'v2_objective_indirect', 'v2_objective_heat')


def make_policy(name, spec=None):
    """Return step(t, detections) -> decision."""
    spec = spec or {}
    if name == 'v1':
        policy = SectorPolicy()
        return lambda t, dets, comfort: policy.step(t, dets, SIZE)
    options = dict(v2_direct=dict(strategy='direct'), v2_indirect=dict(strategy='indirect'),
                   v2_auto=dict(strategy='auto'), v2_budget3=dict(strategy='direct', max_active_sectors=3),
                   v2_nolead=dict(strategy='direct', lead_s=0.), v2_lead1=dict(strategy='direct', lead_s=1.), v2_noblend=dict(strategy='direct', blend_deg=0.),
                   v2_objective=dict(strategy='direct'), v2_objective_heat=dict(strategy='direct'),
                   v2_objective_indirect=dict(strategy='indirect'))
    if name not in options:
        raise ValueError(f'Unknown policy {name}')
    tracker = MultiTargetTracker()
    kwargs = dict(lead_s=.8, max_active_sectors=2)
    kwargs.update(options[name])
    if spec.get('budget'):
        kwargs['max_active_sectors'] = spec['budget']
    if name.startswith('v2_objective'):
        config = dict(spec.get('objectives') or dict(room_temp_c=26, setpoint_c=24))
        if name.endswith('_heat'):
            config.update(mode='heat', room_temp_c=18, setpoint_c=22)
        kwargs['objectives'] = ObjectiveModel.from_dict(config)
    policy = ZonePolicyV2(ImagePolarGeometry(), **kwargs)
    return lambda t, dets, comfort: policy.step(t, tracker.step(t, dets, SIZE), SIZE, comfort)


def _speed_m_s(person, t, dt=.05):
    a, b = polar(*person.path(t)), polar(*person.path(t+dt))
    return math.dist(a, b)/PX_PER_M/dt


def detections_at(t, people, rng, *, jitter_px, miss_rate, fp_rate, sensor='camera'):
    model = SENSORS[sensor]
    sigma = jitter_px if model['sigma_px'] is None else model['sigma_px']
    half = 20 if sensor == 'camera' else .25*PX_PER_M
    out, truth, visible = [], [], []
    for person in people:
        bearing, radius = person.path(t)
        point = polar(bearing, radius)
        truth.append(point)
        if any(a <= t < b for a, b in person.gaps) or rng.random() < miss_rate:
            continue
        if model['fov_deg'] < 360 and abs((bearing+180) % 360-180) > model['fov_deg']/2:
            continue  # wall-mount radar facing S1: outside its field of view
        if model['static_drop'] and _speed_m_s(person, t) < STATIC_M_S and rng.random() < model['static_drop']:
            continue  # stationary target dropped by clutter removal
        # noise drawn here, in the original order, so camera runs reproduce earlier results exactly
        noisy = (point[0]+rng.gauss(0, sigma), point[1]+rng.gauss(0, sigma))
        visible.append((radius, noisy))
    if model['cap'] is not None:
        visible = sorted(visible, key=lambda v: v[0])[:model['cap']]  # "nearest first" is an assumption
    for _radius, noisy in visible:
        out.append(Detection(noisy, (noisy[0]-half, noisy[1]-half, 2*half, 2*half), 4*half*half,
                             rng.uniform(.6, .95) if sensor == 'camera' else .9))
    if model['fp_rate'] is not None:
        fp_rate = model['fp_rate']
    if rng.random() < fp_rate:
        p = (rng.uniform(0, SIZE[0]), rng.uniform(0, SIZE[1]))
        out.append(Detection(p, (p[0]-18, p[1]-18, 36, 36), 1300, rng.uniform(.25, .5)))
    return out, truth


def run(scenario, policy_name, *, fps=10, infer_ms=120, seed=0, jitter_px=6, miss_rate=.05,
        louver_config=None, scheduler_config=None, timeline=False, sensor='camera'):
    spec = SCENARIOS[scenario]
    rng = random.Random(seed)
    louver_config = louver_config or json.loads(Path(DEFAULT_CONFIG).read_text())
    scheduler_config = scheduler_config or json.loads(Path(DEFAULT_SCHEDULER_CONFIG).read_text())
    builder = LouverCommandBuilder(louver_config, session_id=str(uuid.UUID(int=seed)))
    scheduler = LouverScheduler(scheduler_config, louver_config)
    scheduler.pose = louver_config['idle_deg'][:]  # assume homed: score steady-state, not boot time
    step = make_policy(policy_name, spec)
    sector_of_louver = {v: int(k[1:])-1 for k, v in louver_config['sector_to_louver'].items()}
    idle = louver_config['idle_deg']
    tick = scheduler_config['tick_ms']/1000
    duration = spec['duration']
    frames = [i/fps for i in range(int(duration*fps))]
    pending = []  # (arrival_time, command)
    rows, compute_ms, travel = [], [], 0.
    moves = 0
    frame_i = 0
    now = 0.
    last_comfort_t = None
    while now < duration:
        while frame_i < len(frames) and frames[frame_i] <= now+1e-9:
            t = frames[frame_i]
            dets, _ = detections_at(t, spec['people'], rng, jitter_px=jitter_px, miss_rate=miss_rate,
                                    fp_rate=spec.get('fp_rate', .02), sensor=sensor)
            # Room cools from 31 C to 25 C over the run: exercises auto strategy hand-over.
            comfort = dict(temp_c=31-6*t/duration, rh_percent=60)
            started = time.perf_counter()
            decision = step(t, dets, comfort)
            compute_ms.append((time.perf_counter()-started)*1000)
            command = builder.build(decision, 'offline_replay')
            pending.append((t+infer_ms/1000, command))
            frame_i += 1
        while pending and pending[0][0] <= now+1e-9:
            scheduler.submit(pending.pop(0)[1], now)
        for event in scheduler.tick(now):
            if event['event'] == 'move_batch':
                moves += 1
                travel += sum(abs(m['opening_deg']-(scheduler.pose[LOUVERS.index(m['louver'])] or 0))
                              for m in event['moves'])
        open_sectors = {sector_of_louver[LOUVERS[i]] for i, a in enumerate(scheduler.pose)
                        if a is not None and a-idle[i] > 10}
        truth = [true_sector(polar(*p.path(now))) for p in spec['people']]
        rows.append((now, truth, open_sectors))
        now = round(now+tick, 6)
    result = score(rows, tick, spec.get('avoid_sectors', ()))
    result.update(scenario=scenario, policy=policy_name, sensor=sensor, moves=moves, travel_deg=round(travel, 1),
                  policy_ms_p50=round(statistics.median(compute_ms), 4) if compute_ms else None)
    if timeline:
        result['timeline'] = [dict(t=r[0], truth=r[1], open=sorted(r[2])) for r in rows]
    return result


def score(rows, dt, avoid_sectors=()):
    served = beside = unserved = person_time = 0.
    avoid_open = 0.
    by_person = {}
    open_time = false_open = 0.
    exposure, longest = {}, 0.
    settle = {}  # person -> (sector, since, served_at)
    acquire, handover = [], []
    for t, truth, open_sectors in rows:
        occupied = {s for s in truth if s is not None}
        near = occupied | {(s+d) % N_SECTORS for s in occupied for d in (-1, 1)}
        if any(s is None for s in truth):
            near = set(range(N_SECTORS))  # someone under the unit: every outlet reaches them
        if open_sectors & set(avoid_sectors):
            avoid_open += dt
        for s in open_sectors:
            open_time += dt
            if s not in near:
                false_open += dt
        for person, sector in enumerate(truth):
            if sector is None:
                continue
            person_time += dt
            neighbours = {(sector-1) % N_SECTORS, (sector+1) % N_SECTORS}
            direct = sector in open_sectors
            if direct:
                served += dt
                by_person[person] = by_person.get(person, 0.)+dt
            elif open_sectors & neighbours:
                beside += dt
            else:
                unserved += dt
            exposure[person] = exposure.get(person, 0.)+dt if direct else 0.
            longest = max(longest, exposure[person])
            entry = settle.get(person)
            if entry is None or entry[0] != sector:
                settle[person] = [sector, t, None, entry is not None]
                entry = settle[person]
            if entry[2] is None and (direct or open_sectors & neighbours):
                entry[2] = t
                (handover if entry[3] else acquire).append(t-entry[1])
    total = max(person_time, 1e-9)
    return dict(served=round(served/total, 3), beside=round(beside/total, 3), unserved=round(unserved/total, 3),
                false_open=round(false_open/open_time, 3) if open_time else 0.,
                max_direct_s=round(longest, 1),
                avoid_open=round(avoid_open/(len(rows)*dt), 3) if avoid_sectors else None,
                served_by_person=[round(by_person.get(i, 0.)/(len(rows)*dt), 3)
                                  for i in range(len(rows[0][1]) if rows else 0)],
                acquire_s=round(statistics.median(acquire), 2) if acquire else None,
                handover_s=round(statistics.median(handover), 2) if handover else None)


def markdown(results):
    head = ('| scenario | policy | sensor | served | beside | unserved | worst_person | false_open | max_direct_s '
            '| acquire_s | handover_s | moves | travel_deg |')
    lines = [head, '|'+'---|'*13]
    for r in results:
        r = dict(r, worst=min(r.get('served_by_person') or [0.]))
        lines.append('| {scenario} | {policy} | {sensor} | {served:.2f} | {beside:.2f} | {unserved:.2f} | {worst:.2f} | {false_open:.2f} | '
                     '{max_direct_s} | {acquire_s} | {handover_s} | {moves} | {travel_deg} |'.format(**r))
    return '\n'.join(lines)


def plot(results, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    scenarios = list(dict.fromkeys(r['scenario'] for r in results))
    policies = list(dict.fromkeys(r['policy'] for r in results))
    if len(set(r.get('sensor', 'camera') for r in results)) > 1:
        return plot_sensors(results, path.with_name('sensor_comparison.png'))
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.2))
    width = .8/len(policies)
    for i, policy in enumerate(policies):
        rs = {r['scenario']: r for r in results if r['policy'] == policy}
        xs = [j+i*width for j in range(len(scenarios))]
        axes[0].bar(xs, [rs[s]['served']+rs[s]['beside'] for s in scenarios], width, label=policy)
        axes[1].bar(xs, [rs[s]['moves'] for s in scenarios], width, label=policy)
    for ax, title in zip(axes, ('people-time with airflow (own or neighbour louver open)', 'servo move batches (lower = calmer)')):
        ax.set_xticks([j+.4-width/2 for j in range(len(scenarios))], scenarios, rotation=30, ha='right')
        ax.set_title(title, fontsize=10)
        ax.spines[['top', 'right']].set_visible(False)
    axes[0].set_ylim(0, 1)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc='upper center', ncol=len(policies), fontsize=8, frameon=False)
    fig.tight_layout(rect=(0, 0, 1, .93))
    fig.savefig(path, dpi=160)
    plt.close(fig)


SENSOR_COLOURS = dict(camera='#4c5a6b', radar='#c2410c', radar_static='#e8a07a', radar_wall='#b9b2a6')


def plot_sensors(results, path):
    """Grouped bars per scenario: direct (solid) + neighbour (light) airflow share for each sensor."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    keys = list(dict.fromkeys((r['scenario'], r['policy']) for r in results))
    sensors = list(dict.fromkeys(r['sensor'] for r in results))
    fig, ax = plt.subplots(figsize=(11, 4))
    width = .8/len(sensors)
    for i, sensor in enumerate(sensors):
        rs = {(r['scenario'], r['policy']): r for r in results if r['sensor'] == sensor}
        xs = [j+i*width for j in range(len(keys))]
        served = [rs[k]['served'] for k in keys]
        beside = [rs[k]['beside'] for k in keys]
        colour = SENSOR_COLOURS.get(sensor, '#888888')
        ax.bar(xs, served, width*.92, color=colour, label=sensor)
        ax.bar(xs, beside, width*.92, bottom=served, color=colour, alpha=.35)
    ax.set_xticks([j+.4-width/2 for j in range(len(keys))], [k[0] for k in keys])
    ax.set_ylim(0, 1)
    ax.set_ylabel('person-time with airflow')
    ax.set_title('solid: own sector open, light: neighbour only', fontsize=9, loc='left')
    ax.spines[['top', 'right']].set_visible(False)
    ax.legend(loc='upper center', bbox_to_anchor=(.5, 1.12), ncol=len(sensors), frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--scenario', nargs='+', default=list(SCENARIOS), choices=list(SCENARIOS))
    parser.add_argument('--policy', nargs='+', default=list(POLICIES))
    parser.add_argument('--fps', type=float, default=10)
    parser.add_argument('--infer-ms', type=float, default=120, help='capture->decision latency to simulate')
    parser.add_argument('--seeds', type=int, default=3)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--plot', action='store_true')
    parser.add_argument('--sensor', nargs='+', default=['camera'], choices=list(SENSORS),
                        help='Observation model(s); radar values are assumptions (docs/specs/radar-input.md)')
    args = parser.parse_args()
    results = []
    for scenario in args.scenario:
        for policy, sensor in itertools.product(args.policy, args.sensor):
            runs = [run(scenario, policy, fps=args.fps, infer_ms=args.infer_ms, seed=s, sensor=sensor)
                    for s in range(args.seeds)]
            merged = dict(scenario=scenario, policy=policy, sensor=sensor)
            for key in runs[0]:
                if key in merged:
                    continue
                values = [r[key] for r in runs if r[key] is not None]
                if values and isinstance(values[0], list):
                    merged[key] = [round(statistics.mean(v), 3) for v in zip(*values)]
                else:
                    merged[key] = round(statistics.mean(values), 3) if values else None
            results.append(merged)
    table = markdown(results)
    print(table)
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output/'results.json').write_text(json.dumps(dict(
            scenarios={k: v['note'] for k, v in SCENARIOS.items() if k in args.scenario},
            fps=args.fps, infer_ms=args.infer_ms, seeds=args.seeds, sensors=args.sensor,
            sensor_models={k: SENSORS[k] for k in args.sensor}, results=results), indent=2))
        (args.output/'results.md').write_text(table+'\n')
        if args.plot:
            plot(results, args.output/'policy_comparison.png')


if __name__ == '__main__':
    main()
