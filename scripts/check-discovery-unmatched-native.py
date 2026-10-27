"""Fixed cached ablation: retain clear eligible native signals without a GP match.

Reused regression evidence, not an independent validation or field precision.
No threshold tuning, training, light-curve search or altered measurements.
"""
import collections
import copy
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
from app.discovery.covariance import review
from app.discovery.covariance.policy import VERSION
from app.discovery.investigations import eligible
from app.discovery.timing_refinement import selected_candidates


def rescue(prediction, native):
    return bool(prediction['gp_rank'] is None and native
                and native.get('vetting', {}).get('status') == 'clear'
                and review.native_eligible(native))


def matches(signal, truth, aliases=False):
    period = truth['period_days']
    offset = abs((signal['epoch_btjd'] - truth['epoch_btjd'] + period / 2) % period - period / 2)
    return offset <= truth['duration_hours'] / 24 and any(
        abs(signal['period_days'] / period / ratio - 1) <= .001
        for ratio in ([1, .5, 2] if aliases else [1]))


def panel_result(result):
    alternative = copy.deepcopy(result)
    added = []
    for c in alternative['candidates']:
        r = c.get('covariance_review', {})
        if (r.get('version') == VERSION and r.get('origin') == 'native'
                and 'associated_covariance_rank' in r and not r.get('alert')
                and rescue({'gp_rank': r['associated_covariance_rank']}, c)):
            r['alert'] = True
            added.append(c['rank'])
    ranks = [{c['rank'] for c in selected_candidates(row['candidates']) if eligible(row, c)}
             for row in [result, alternative]]
    scores = []
    for s in result['scores']:
        if s.get('disposition') not in {'CP', 'KP', 'FP', 'FA', 'EB'}:
            continue
        matches_ = set(s['matched_ranks'])
        if s['disposition'] in {'FP', 'FA', 'EB'}:
            matches_.update(s['aliases'])
        scores.append({'identity': s['toi'], 'disposition': s['disposition'],
                       'coverage_eligible': bool(s['scorable'] and s['observable_periodic'] and s['within_declared_search']),
                       'baseline': bool(matches_ & ranks[0]), 'alternative': bool(matches_ & ranks[1])})
    return {'added_hypothesis_ranks': added, 'baseline_alert_ranks': sorted(ranks[0]),
            'alternative_alert_ranks': sorted(ranks[1]), 'scores': scores}


def run(folder):
    started = time.monotonic()
    names = ['regression-native.json', 'regression-gls.json', 'regression-original-predictions.json']
    hashes = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in names}
    receipt = json.loads((folder / 'regression-cache-receipt.json').read_text())
    for name in names:
        assert hashes[name] == receipt[name]['sha256'], name
    native, gp = [json.loads((folder / name).read_text()) for name in names[:2]]
    predictions = json.loads((folder / names[2]).read_text())
    old = {r['id']: r for r in native['cases']}
    rows = {r['id']: r for r in gp['cases']}
    assert old.keys() == rows.keys()
    by = collections.defaultdict(list)
    for p in predictions:
        by[p['id']].append(p)
    totals = collections.defaultdict(collections.Counter)
    changed = []
    score_error = 0.
    for case, row in rows.items():
        nr = old[case]
        for key in ['input_sha256', 'coverage_sha256', 'input_cadences', 'truths', 'coverage']:
            assert nr.get(key) == row.get(key), (case, key)
        ns = {c['rank']: c for c in nr.get('candidates', [])}
        gs = {c['rank']: c for c in row.get('candidates', [])}
        selected = [[], []]
        for p in by[case]:
            n, g = ns.get(p['native_rank']), gs.get(p['gp_rank'])
            score = review.predict(g, n, row)
            assert (score is None) == (p['score'] is None)
            if score is not None:
                score_error = max(score_error, abs(score - p['score']))
                assert abs(score - p['score']) < 1e-10
            baseline = score >= 1.5 if score is not None else p['original_review']
            assert baseline == p['primary_review']
            alternative = baseline or rescue(p, n)
            signal = n if p['origin'] == 'native' else g['joint_assessment']
            for index, keep in enumerate([baseline, alternative]):
                if keep:
                    selected[index].append(signal)
            if alternative and not baseline:
                changed.append({'case': case, 'tic': row['tic'], 'kind': row['kind'], 'rank': p['rank'], 'score': score,
                                'period_days': signal['period_days'],
                                'matching_references': [s['truth'] for s in row.get('scores', [])
                                    if s['common_search_scope'] and matches(signal, s['truth'], s['truth'].get('label') == 0)]})
        if row['kind'] in ['native', 'inverted', 'block-permuted']:
            group = totals[row['kind']]
            group['cases'] += 1
            group['baseline_alerted'] += bool(selected[0])
            group['alternative_alerted'] += bool(selected[1])
        for s in row.get('scores', []):
            if not s['common_search_scope']:
                continue
            truth = s['truth']
            label = 'injection' if row['kind'] == 'injection' else 'positive' if truth['label'] else 'negative'
            group = totals[label]
            group['eligible'] += 1
            for index, name in enumerate(['baseline', 'alternative']):
                group[name] += any(matches(c, truth, label == 'negative') for c in selected[index])
    for label, expected in [('positive', (308, 178)), ('negative', (297, 24)), ('injection', (220, 78))]:
        assert (totals[label]['eligible'], totals[label]['baseline']) == expected
    return {'scope': __doc__, 'input_sha256': hashes, 'cases': len(rows),
            'failed_native_cases': sum(r['state'] != 'complete' for r in old.values()),
            'failed_covariance_cases': sum(r['state'] != 'complete' for r in rows.values()),
            'totals': dict(totals), 'added_hypotheses': changed, 'maximum_archived_score_error': score_error,
            'seconds': time.monotonic() - started,
            'limitations': 'Hypotheses may duplicate signals. Unmatched alerts are unlabelled, not proven false positives. All failed cases remain counted. This is a predeclared simple alternative on reused data, not a tuned policy or independent performance estimate.'}


if __name__ == '__main__':
    print(json.dumps(run(Path(sys.argv[1])), indent=2, allow_nan=False))
