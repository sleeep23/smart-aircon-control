"""Score aircon-demo track positions against CEPDOF/HABBOF-style ground truth.

    python tools/eval_fisheye_tracks.py --decisions runs/demo/decisions.jsonl \
        --annotations CEPDOF/annotations/Lunch2.json --first Lunch2_000601.jpg --frames 300 --size 1080

Ground-truth boxes are [cx, cy, w, h, angle] in source pixels; they are rescaled to
the clip size. A track matches a person when its centre lies within 0.6 x the
person's longer box side (greedy, one-to-one). Also reports how often the
person's *sector* (what the louvers act on) is recovered.
"""
import argparse
import json
import math


def sector(x, y, size):
    angle = math.degrees(math.atan2(size/2-y, x-size/2)) % 360
    return int((angle+30)//60) % 6


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--decisions', required=True)
    p.add_argument('--annotations', required=True)
    p.add_argument('--first', required=True, help='file_name of the clip\'s first frame')
    p.add_argument('--frames', type=int, required=True)
    p.add_argument('--size', type=int, default=1080)
    a = p.parse_args()
    data = json.load(open(a.annotations))
    images = sorted(data['images'], key=lambda i: i['file_name'])
    start = next(i for i, im in enumerate(images) if im['file_name'] == a.first)
    images = images[start:start+a.frames]
    by_image = {}
    for ann in data['annotations']:
        by_image.setdefault(ann['image_id'], []).append(ann['bbox'])
    decisions = [json.loads(line) for line in open(a.decisions)]
    tp = fp = fn = 0
    sector_hit = sector_total = 0
    for im, d in zip(images, decisions):
        scale = a.size/im['width']
        gt = [(b[0]*scale, b[1]*scale, max(b[2], b[3])*scale) for b in by_image.get(im['id'], [])]
        tracks = [t['center_px'] for t in d['targets'] if t['state'] in ('confirmed', 'coasting')]
        pairs = sorted((math.dist(t, g[:2]), ti, gi) for ti, t in enumerate(tracks) for gi, g in enumerate(gt)
                       if math.dist(t, g[:2]) <= .6*g[2])
        used_t, used_g = set(), set()
        for _, ti, gi in pairs:
            if ti not in used_t and gi not in used_g:
                used_t.add(ti)
                used_g.add(gi)
        tp += len(used_g)
        fp += len(tracks)-len(used_t)
        fn += len(gt)-len(used_g)
        gt_sectors = {sector(g[0], g[1], a.size) for g in gt}
        found = {sector(t[0], t[1], a.size) for t in tracks}
        sector_total += len(gt_sectors)
        sector_hit += len(gt_sectors & found)
    result = dict(frames=len(images), precision=round(tp/max(1, tp+fp), 3), recall=round(tp/max(1, tp+fn), 3),
                  occupied_sector_recall=round(sector_hit/max(1, sector_total), 3), tp=tp, fp=fp, fn=fn)
    print(json.dumps(result))


if __name__ == '__main__':
    main()
