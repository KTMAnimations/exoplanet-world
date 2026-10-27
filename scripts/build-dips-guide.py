#!/usr/bin/env python3
"""Build the Dips guide's examples from saved dip details.

Most details are the worker's own hunt output, fetched from
GET /discovery/<owner>/hunt/dips/<id> and saved as <id>.json. The search keeps no
light curve for eclipses (they are flagged and hidden), so the eclipse examples are
hunt.analyze, hunt.groups, hunt.fold and hunt.cutouts run on the two most recent
sectors of catalogued TESS-EBs binaries with nothing masked, saved in the same shape.
Usage: scripts/build-dips-guide.py DETAIL_DIRECTORY
"""
import json
import sys
from pathlib import Path

OUTPUT = Path(__file__).resolve().parent.parent / 'public/guides/dips-examples.json'

# case, saved detail, name, where it comes from. TOI dispositions are from the TOI list on
# 27 Oct 2026; variability and systematics are dips the search flagged in Known systems.
EXAMPLES = [
    ('transit', '3e39b158-58af-52a7-af99-adc634afbf2a', 'TOI-3296.01', 'TESS planet candidate'),
    ('transit', '979b057e-e1ad-5e84-a010-8287b94f4f26', 'TOI-2398.01', 'TESS planet candidate'),
    ('transit', '2270a78d-dc12-5adb-a7fe-fe671d3ebe6a', 'TOI-2350.01', 'TESS planet candidate'),
    ('eclipse', '138650903-3364.862', 'TIC 138650903', 'Eclipsing binary, 2.53 d'),
    ('eclipse', '92743594-3019.125', 'TIC 92743594', 'Eclipsing binary, 4.23 d'),
    ('eclipse', '156577475-3675.451', 'TIC 156577475', 'Eclipsing binary, 3.13 d'),
    ('variability', '5c182c1c-1226-5829-9b4f-c66ac6c48dae', 'TIC 391903064', 'Known systems'),
    ('variability', 'a59c7313-5ff8-50e4-a236-677fb6cf42f6', 'TIC 142276270', 'Known systems'),
    ('variability', 'bac03a11-0039-5ad7-93ec-a30a2238a028', 'TIC 143842198', 'Known systems'),
    ('systematics', '5b3656b0-9240-5b98-84be-237fef6b0366', 'TIC 261136679', 'Known systems'),
    ('systematics', '68e4c6f3-aa20-54b5-bd5b-13509c627663', 'TIC 287776397', 'Known systems'),
    ('systematics', '030e3773-9884-528b-b45c-a92da0f01361', 'TIC 139702105', 'Known systems'),
]


def series(rows, step):
    """Points averaged onto an even grid: the first time, the step, and each flux column
    as (flux - 1) in units of 10 ppm, null in gaps. The release archive is size-capped."""
    start, slots = rows[0][0], {}
    for time, *values in rows:
        slots.setdefault(round((time - start) / step), []).append(values)
    columns = [[None] * (max(slots) + 1) for _ in rows[0][1:]]
    for index, values in slots.items():
        for number, column in enumerate(columns):
            column[index] = round((sum(value[number] for value in values) / len(values) - 1) * 1e5)
    return {'start': round(start, 3), 'step': step, 'flux': columns}


def example(directory, identifier, name, note):
    detail = json.loads((directory / f'{identifier}.json').read_text())
    cutout = detail['cutout']
    group = next((g for g in detail['groups'] if g.get('fold')), None)
    # Hours: 10-minute points, or 20-minute ones for the longest dips, and 20-minute raw flux. Sector: 2-hour points in days.
    fine = 1 / 6 if detail['duration_hours'] < 13 else 1 / 3
    return {
        'id': identifier, 'name': name, 'note': note,
        'detail': {
            'mid_btjd': detail['mid_btjd'], 'sector': detail['sector'], 'duration_hours': detail['duration_hours'],
            'depth_ppm': round(detail['depth_ppm']), 'sap_ratio': detail['sap_ratio'] and round(detail['sap_ratio'], 2), 'flags': detail['flags'],
            'cutout': {'dip': series(cutout['dip'], fine), 'raw': series(cutout['raw'], 1 / 3),
                       'sector': series(cutout['sector'], 1 / 12)},
            'groups': [{'fold': series(group['fold'], fine), 'best_period_days': round(group['best_period_days'], 4),
                        'members': [round(m, 3) for m in group['members']], 'duration_hours': group['duration_hours']}] if group else [],
        },
    }


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    directory = Path(sys.argv[1])
    cases = {}
    for case, identifier, name, note in EXAMPLES:
        cases.setdefault(case, []).append(example(directory, identifier, name, note))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps({'version': 1, 'cases': cases}, separators=(',', ':')) + '\n')
    print(f'{OUTPUT}: {OUTPUT.stat().st_size:,} bytes')


if __name__ == '__main__':
    main()
