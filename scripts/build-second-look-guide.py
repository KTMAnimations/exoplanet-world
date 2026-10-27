#!/usr/bin/env python3
"""Build the Second look guide's examples from saved review curves.

Each curve is the worker's own review_curve.py output for a SPOC TCE, fetched from
GET /discovery/<owner>/second-look/signals/<id>/curve and saved as <id>.json.
Usage: scripts/build-second-look-guide.py CURVE_DIRECTORY
"""
import ast
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / 'public/guides/second-look-examples.json'

# case, signal id, name, where it comes from, SPOC tags. "Second look signal" examples were
# open, untagged Second look signals on 27 Oct 2026; TESS dispositions are from the TOI list.
EXAMPLES = [
    ('planet', '2525b504-46e6-5614-bc1c-41f56a56e5d3', 'TOI-191.01', 'Known planet', []),
    ('planet', '5ff2f101-7953-5582-9c56-ad6036ae4c1e', 'TIC 345897708', 'Second look signal', []),
    ('planet', 'cb410c3c-6974-56e3-bd04-873da4f364b0', 'TIC 355095316', 'Second look signal', []),
    ('binary', 'db2716de-c39a-532a-9022-a92d6a994d2d', 'V690 Pup', 'SIMBAD eclipsing binary',
     ['too-large', 'binary-star', 'odd-even', 'v-shaped', 'binary-host']),
    ('binary', 'fa14fba0-8b28-563f-9e48-d7fa61dce0f4', 'TIC 55602946', 'Not a TOI', ['hot-secondary', 'too-large', 'secondary', 'binary-host']),
    ('binary', 'ffa405d2-9197-5df9-8626-6b3d7f714736', 'TOI-184.01', 'TESS false positive', ['hot-secondary', 'too-large', 'binary-star', 'secondary']),
    ('variability', '82c0284d-49c4-55bd-a56b-23cac68b01b6', 'TIC 350559457', 'Second look signal', []),
    ('variability', '1b22cc05-cd41-59ee-a8ec-6538d5dbd36a', 'TIC 410421717', 'Second look signal', []),
    ('variability', '109bd712-8927-5ac0-b1ea-2b3979d26024', 'TOI-796.01', 'TESS false alarm', ['binary-host']),
    ('systematics', '9755e27c-cac3-5dac-a9d4-fd426d953d1a', 'TIC 300295060', 'Second look signal', []),
    ('systematics', 'ddeafbcd-2dcf-58d0-a86f-32b3309f93e6', 'TIC 1740238', 'Second look signal', []),
    ('systematics', 'b1ddea3f-04f0-58ce-b39a-5f1b958b6409', 'TIC 12435154', 'Second look signal', []),
    ('systematics', 'a5c79c7a-6d4d-522e-a68c-cf02e1609ad8', 'TOI-4341.01', 'TESS false alarm', ['near-threshold']),
    # Nearby sources: two that look like planets, then one that looks like the binary it is.
    ('nearby', '69810cb9-db6c-5a9d-a09f-07a0f7ecd9ce', 'TOI-4279.01', 'TESS false positive', ['toi-neighbor', 'ctoi']),
    ('nearby', '5499d385-9ddc-5724-8f46-a222d1a6329f', 'TOI-2550.01', 'TESS false positive', ['offset', 'ctoi']),
    ('nearby', '1954a818-61bd-5475-93db-1e9a0ee02e8c', 'TOI-189.01', 'TESS false positive', ['offset', 'binary-host']),
]
SECTORS = 3  # the review shows every sector; the guide keeps the first and last ones with transits
POINTS = 100  # per sector, as averages of neighbouring timeline points; the release archive is size-capped


def bins(rows):
    return [[round(h, 2), round(f, 5), float(f'{e:.1g}'), int(n)] for h, f, e, n in rows]


def sectors(timeline):
    marked = [part for part in timeline if part['transits']] or timeline
    kept = marked if len(marked) <= SECTORS else marked[:1] + marked[1 - SECTORS:]
    result = []
    for part in kept:
        points, size = part['points'], math.ceil(len(part['points']) / POINTS)
        groups = [points[i:i + size] for i in range(0, len(points), size)]
        result.append({'sector': part['sector'], 'transits': [round(t, 3) for t in part['transits']],
                       'points': [[round(sum(p[0] for p in g) / len(g), 2), round(sum(p[1] for p in g) / len(g), 4)] for g in groups]})
    return result


def example(directory, identifier, name, note, tags):
    curve = json.loads((directory / f'{identifier}.json').read_text())
    if curve.get('state') != 'ready':
        raise SystemExit(f'{identifier} is not a ready review curve')
    measured = {key: (round(value, 2) if isinstance(value, float) else value) for key, value in curve['measured'].items()}
    return {
        'id': identifier, 'name': name, 'note': note, 'tags': tags,
        'curve': {
            'ephemeris': {'period_days': curve['ephemeris']['period_days'], 'duration_hours': round(curve['ephemeris']['duration_hours'], 2)},
            'measured': measured,
            'events': [{'epoch': round(e['epoch'], 3), 'depth_ppm': round(e['depth_ppm']), 'error_ppm': round(e['error_ppm'])} for e in curve.get('events', [])],
            'transit': {'bins': bins(curve['transit']['bins'])}, 'odd': bins(curve['odd']), 'even': bins(curve['even']),
            'secondary': bins(curve['secondary']), 'timeline': sectors(curve['timeline']),
        },
    }


def rules(tags):
    """The worker's labels for the examples' SPOC tags, so the guide needs no Second look status."""
    module = ast.parse((ROOT / 'services/worker/app/discovery/second_look.py').read_text())
    table = next(ast.literal_eval(node.value) for node in module.body
                 if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', None) == 'RULES')
    return {rule['id']: {key: rule[key] for key in ('kind', 'label', 'description')} for rule in table if rule['id'] in tags}


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    directory = Path(sys.argv[1])
    cases = {}
    for case, identifier, name, note, tags in EXAMPLES:
        cases.setdefault(case, []).append(example(directory, identifier, name, note, tags))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    tags = {tag for *_, labels in EXAMPLES for tag in labels}
    OUTPUT.write_text(json.dumps({'version': 1, 'rules': rules(tags), 'cases': cases}, separators=(',', ':')) + '\n')
    print(f'{OUTPUT}: {OUTPUT.stat().st_size:,} bytes')


if __name__ == '__main__':
    main()
