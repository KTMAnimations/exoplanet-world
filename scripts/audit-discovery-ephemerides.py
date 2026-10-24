#!/usr/bin/env python3
"""Audit published timing references separately from unchanged transit recovery.

This never feeds timings to a search, alters its denominator, or promotes a
candidate. Reference selection uses identity, published uncertainty and input
coverage only. Both old/new matches and regressions are retained.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def uncertainty(row, key):
    values = [abs(row[key + suffix]) for suffix in ('err1', 'err2') if finite(row.get(key + suffix))]
    return max(values) if values and max(values) > 0 else None


def select_reference(truth, rows, midpoint_jd):
    period = truth['pl_orbper']
    nearby = [r for r in rows if r.get('pl_tsystemref') == 'BJD-TDB'
              and finite(r.get('pl_orbper')) and r['pl_orbper'] > 0
              and abs(r['pl_orbper'] / period - 1) <= .01]
    names = {r['pl_name'] for r in nearby}
    if len(names) != 1:
        return {'state': 'ambiguous_identity' if names else 'no_explicit_tdb_reference', 'planet_names': sorted(names)}
    choices = []
    for row in nearby:
        pe, ee = uncertainty(row, 'pl_orbper'), uncertainty(row, 'pl_tranmid')
        if pe is None or ee is None or not finite(row.get('pl_tranmid')):
            continue
        cycles = (midpoint_jd - row['pl_tranmid']) / row['pl_orbper']
        proxy = math.hypot(ee, cycles * pe)
        date = str(row.get('pl_pubdate') or '').replace('-', '')
        choices.append((proxy, -int(date or 0), row.get('pl_refname') or '', row))
    if not choices:
        return {'state': 'missing_timing_uncertainty', 'planet_names': sorted(names)}
    chosen = min(choices, key=lambda item: item[:3])
    return {'state': 'selected', 'row': chosen[3], 'ranking_error_proxy_days': chosen[0],
            'input_midpoint_jd_approx': midpoint_jd, 'eligible_published_rows': len(choices)}


def match(candidate, period, epoch_jd, tolerance_hours):
    cp, ce = candidate.get('period_days'), candidate.get('epoch_btjd')
    if not all(finite(v) for v in (period, epoch_jd, tolerance_hours, cp, ce)) or period <= 0 or tolerance_hours <= 0:
        return False
    phase_error = abs((ce - (epoch_jd - 2457000) + period / 2) % period - period / 2)
    return abs(cp / period - 1) <= .001 and phase_error <= tolerance_hours / 24


def candidates(case, root):
    values = [('baseline', c) for c in case.get('original_candidates', [])]
    names = ('development-v1', 'published-development-v4', 'fixed-preprocessing-v5',
             'targeted-fixed-v1', 'targeted-multisector-v1')
    folders = [(name, root / name / 'cases' / case['tic']) for name in names]
    folders.extend((str(p.parent.parent.parent.relative_to(root)), p.parent)
                   for p in (root / 'targeted-omitted-sectors-v1').glob(f'sector-*/cases/{case["tic"]}/result.json'))
    for name, folder in folders:
        path = folder / 'result.json'
        if not path.exists():
            continue
        result = read(path)
        for profile, record in result.get('profiles', {}).items():
            values.extend((name + ':raw:' + profile, c) for c in record.get('candidates', []))
        path_fit = folder / 'refinement-v1.json'
        if path_fit.exists():
            fitted = read(path_fit)
            # Early development-v1 fits predate this provenance field.
            if fitted.get('input_result_sha256'):
                assert fitted['input_result_sha256'] == digest(path)
            for profile, fits in fitted.get('profiles', {}).items():
                values.extend((name + ':fit:' + profile, f['fit']) for f in fits)
    return values


def audit(root):
    path = root / 'development-manifest-v1.json'
    manifest = read(path)
    assert all(c['partition'] == 'development' for c in manifest['cases'])
    catalog_path = root / 'published-bjd-tdb-ephemerides-v1.json'
    catalog = defaultdict(list)
    for row in read(catalog_path):
        tic = str(row.get('tic_id') or '').removeprefix('TIC').strip()
        catalog[tic].append(row)
    rows, counts = [], Counter()
    for case in manifest['cases']:
        eligible = {s['toi'] for s in case['scores'] if s['disposition'] in ('CP', 'KP')
                    and s.get('observable_periodic') and s.get('within_declared_search')}
        if not eligible:
            continue
        # MAST time bounds are used only to rank published uncertainties, never
        # as a transit timestamp or an input to candidate fitting.
        midpoint = (min(p['t_min'] for p in case['products']) + max(p['t_max'] for p in case['products'])) / 2 + 2400000.5
        proposals = candidates(case, root)
        for truth in case['references']:
            if truth['toi'] not in eligible:
                continue
            counts['original_eligible_signals'] += 1
            selected = select_reference(truth, catalog[case['tic']], midpoint)
            counts[selected['state']] += 1
            row = {'tic': case['tic'], 'toi': truth['toi'], 'reference_selection': selected,
                   'original': {k: truth[k] for k in ('pl_orbper', 'pl_tranmid', 'pl_trandurh')}}
            old_matches = [name for name, c in proposals if match(c, truth['pl_orbper'], truth['pl_tranmid'], truth['pl_trandurh'])]
            row['original_matches'] = sorted(set(old_matches))
            if selected['state'] == 'selected':
                reference = selected['row']
                revised_matches = [name for name, c in proposals if match(c, reference['pl_orbper'], reference['pl_tranmid'], truth['pl_trandurh'])]
                row['published_reference_matches'] = sorted(set(revised_matches))
                counts['selected_original_recovered'] += bool(old_matches)
                counts['selected_published_recovered'] += bool(revised_matches)
                counts['reference_only_gains'] += bool(revised_matches) and not old_matches
                counts['reference_only_losses'] += bool(old_matches) and not revised_matches
            rows.append(row)
    assert counts['original_eligible_signals'] == 631
    return {'scope': __doc__, 'checked_at': datetime.now(timezone.utc).isoformat(),
            'protocol': read(root / 'published-ephemeris-audit-v1-protocol.json'),
            'counts': dict(counts), 'rows': rows,
            'manifest_sha256': digest(path), 'catalog_sha256': digest(catalog_path),
            'script_sha256': digest(Path(__file__))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.root)
    temporary = args.output.with_suffix('.tmp')
    temporary.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    temporary.replace(args.output)
    print(json.dumps(result['counts'], indent=2))
