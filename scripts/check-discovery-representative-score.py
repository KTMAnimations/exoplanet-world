"""Cached tie-break ablation; no event-group membership or model decision changes.

Preserve native check-status priority, then prefer the highest finite existing
review score among qualified alerted assessments. Exact score ties remain stable.
Scores are uncalibrated review logits, not timing accuracy or planet probability.
"""
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/worker'))
from app.discovery.covariance.policy import REVIEW_VERSIONS
from app.discovery.investigations import eligible
from app.discovery.timing_refinement import review_groups


def choose(group, current):
    qualified = [c for c in group if c.get('covariance_review', {}).get('version') in REVIEW_VERSIONS
                 and c['covariance_review'].get('alert') is True
                 and isinstance(c['covariance_review'].get('score'), (float, int))
                 and not isinstance(c['covariance_review']['score'], bool)
                 and math.isfinite(c['covariance_review']['score'])]
    if not qualified:
        return current
    strength = {'clear': 0, 'not_evaluated': 1, 'concern': 2}
    return min(qualified, key=lambda c: (strength.get(c.get('vetting', {}).get('status'), 3), -c['covariance_review']['score']))


def matches(candidate, truth, negative):
    p, e, d = truth['period_days'], truth['epoch_btjd'], truth['duration_hours']
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in [p, d]):
        return False
    phase = abs((candidate['epoch_btjd'] - e + p / 2) % p - p / 2)
    return phase <= d / 24 and any(abs(candidate['period_days'] / p / f - 1) <= .001 for f in ([1, .5, 2] if negative else [1]))


def run():
    panels = [('current', ROOT/'runtime/discovery-current-panel-20261027', ROOT/'runtime/discovery-current-panel-20261027/timing-audit.json'),
              ('prospective', ROOT/'runtime/discovery-rescue-prospective-20261027', ROOT/'docs/discovery-rescue-timing-audit.json')]
    rows = []
    for name, folder, audit_path in panels:
        audit = json.loads(audit_path.read_text())
        updated = {(r['tic'], r['frozen_reference']['name']): r.get('published_reference', r['frozen_reference']) for r in audit['references']}
        for path in sorted(folder.glob('*-result.json')):
            result = json.loads(path.read_text())
            if result['state'] != 'complete':
                rows.append({'panel': name, 'tic': result['tic'], 'state': result['state']}); continue
            before, after, changed = [], [], []
            for origin, _production, group in review_groups(result['candidates']):
                # Freeze the pre-change tie policy so the ablation stays
                # reproducible after production adopts a different selector.
                alerted = [c for c in group if c.get('covariance_review', {}).get('version') in REVIEW_VERSIONS
                           and c['covariance_review'].get('alert') is True]
                qualified = [c for c in alerted if isinstance(c['covariance_review'].get('score'), (int, float))
                             and not isinstance(c['covariance_review']['score'], bool)
                             and math.isfinite(c['covariance_review']['score'])]
                strength = {'clear': 0, 'not_evaluated': 1, 'concern': 2}
                current = min(qualified or alerted or group, key=lambda c: strength.get(c.get('vetting', {}).get('status'), 3))
                alternative = choose(group, current)
                a, b = eligible(result, current), eligible(result, alternative)
                if a: before.append(current)
                if b: after.append(alternative)
                if current['rank'] != alternative['rank']:
                    changed.append({'group': origin, 'before': current['rank'], 'after': alternative['rank'],
                                    'before_eligible': a, 'after_eligible': b,
                                    'before_period': current['period_days'], 'after_period': alternative['period_days']})
            references = []
            for raw, score in zip(result['references'], result['scores']):
                disp = score.get('disposition')
                if disp not in {'CP', 'KP', 'FP', 'FA', 'EB'}: continue
                truth = {'name': raw['toi'], 'period_days': raw['pl_orbper'], 'epoch_btjd': raw['pl_tranmid']-2457000,
                         'duration_hours': raw['pl_trandurh']}
                negative = disp in {'FP', 'FA', 'EB'}
                outcomes = {}
                for mode, t in [('frozen', truth), ('published', updated.get((result['tic'], truth['name']), truth))]:
                    outcomes[mode] = [any(matches(c, t, negative) for c in candidates) for candidates in [before, after]]
                references.append({'identity': truth['name'], 'negative': negative,
                                   'coverage_eligible': bool(score.get('scorable') and score.get('observable_periodic') and score.get('within_declared_search')),
                                   'outcomes': outcomes})
            rows.append({'panel': name, 'tic': result['tic'], 'state': 'complete', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                         'changed': changed, 'baseline_alert_groups': len(before), 'alternative_alert_groups': len(after), 'references': references})
    totals = {}
    for panel, *_ in panels:
        totals[panel] = {}
        for negative in [False, True]:
            refs = [r for h in rows if h['panel'] == panel for r in h.get('references', []) if r['coverage_eligible'] and r['negative'] == negative]
            totals[panel]['negative' if negative else 'positive'] = {
                mode: {'eligible': len(refs), 'before': sum(r['outcomes'][mode][0] for r in refs),
                       'after': sum(r['outcomes'][mode][1] for r in refs),
                       'gains': sum(not r['outcomes'][mode][0] and r['outcomes'][mode][1] for r in refs),
                       'losses': sum(r['outcomes'][mode][0] and not r['outcomes'][mode][1] for r in refs)}
                for mode in ['frozen', 'published']}
    return {'scope': __doc__, 'source_revision': '32c4bef', 'totals': totals, 'hosts': rows,
            'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'limitations': 'Reused panels. A changed representative can change downstream eligibility and ephemeris accuracy even with unchanged model flags. No retraining, new search or planet-validation claim.'}


if __name__ == '__main__':
    print(json.dumps(run(), indent=2, allow_nan=False))
