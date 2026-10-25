"""A fixed, label-blind schedule for supplementary native transit checks.

Original search assessments stay intact. Every grouped proposal is followed on
each declared campaign, with both fixed trend windows. Optional companion masks
use measurements made on that campaign, never an extrapolated catalog period.
"""
import hashlib
import json
import math

import numpy as np

from . import additional_search, campaigns, hypothesis_groups, science, seeded_coverage

VERSION = 'additional-campaign-pipeline-1'
WINDOWS = (.25, 2.)


def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                                    separators=(',', ':')).encode()).hexdigest()


def _strength(candidate):
    value = candidate.get('snr', candidate.get('vetting', {}).get('metrics', {}).get('MES', 0.))
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else 0.


def plan(extractions, records, options):
    """Plan from measured timing and observed coverage, without classifications.

    Follow the original blind proposals. Fitted assessments remain in the
    original results and can supply their own measured companion timing, but
    do not multiply this follow-up schedule. Grouping retains every origin.
    """
    coverage = {name: {int(c['sector'][0]): np.asarray(c['time']) for c in curves}
                for name, curves in extractions.items()}
    hypotheses, measured = [], {}
    for method, record in sorted(records.items()):
        if record.get('state') != 'complete':
            continue
        result = record.get('result', {})
        proposals = [('original-' + str(c['rank']), c) for c in result.get('candidates', [])]
        proposals += [('fitted-' + str(c['original_rank']),
                       {**c['fitted_ephemeris'], 'vetting': c['vetting']})
                      for c in result.get('fitted_flux_vetting', []) if c['state'] == 'evaluated']
        for origin, candidate in proposals:
            timing = seeded_coverage.blind_seed(candidate)
            if timing['duration_hours'] / 24 >= timing['period_days']:
                continue
            key = method + ':' + origin
            row = {'id': key, 'extraction': record['extraction'], 'sectors': record['sectors'],
                   'ephemeris': timing, 'snr': _strength(candidate)}
            hypotheses.append(row)
            measured[key] = candidate
    grouped = hypothesis_groups.group_hypotheses(
        [h for h in hypotheses if ':original-' in h['id']], coverage)
    by_id = {h['id']: h for h in hypotheses}
    seeds = []
    for group in grouped['groups']:
        anchor = by_id[group['anchor_id']]
        times = coverage[anchor['extraction']]
        span = max(times[s][-1] for s in anchor['sectors']) - min(times[s][0] for s in anchor['sectors'])
        seeds.append({'id': anchor['id'], 'candidate': anchor['ephemeris'],
                      'training_span': float(span), 'members': group['member_ids']})
    # Same campaign identity regardless of the original method execution order.
    groups = []
    for extraction, curves in sorted(extractions.items()):
        groups += [{**g, 'extraction': extraction}
                   for g in campaigns.plan_campaigns(curves, options)['groups']]
    groups.sort(key=lambda g: (len(g['sectors']), g['cadences'], g['extraction'], g['key']))
    tasks = []
    for seed in seeds:
        for group in groups:
            times = np.concatenate([coverage[group['extraction']][s] for s in group['sectors']])
            # No short-baseline ephemeris is projected onto another campaign
            # to erase data. Companions must have been measured here.
            local = [h for h in hypotheses if h['extraction'] == group['extraction']
                     and set(h['sectors']) == set(group['sectors'])]
            local.sort(key=lambda h: (-h['snr'], h['id']))
            companions = []
            companion_ids = []
            for h in local:
                supported = additional_search.supported_companions([measured[h['id']]])
                if not supported:
                    continue
                companion = supported[0]
                if (science.same_signal(companion, seed['candidate'], times)
                        or any(science.same_signal(companion, other, times) for other in companions)):
                    continue
                companions.append(companion)
                companion_ids.append(h['id'])
            variants = [('unmasked', [], [])]
            if companions:
                variants.append(('companion-masked', companions, companion_ids))
            for window in WINDOWS:
                for variant, masks, origins in variants:
                    task = {'version': VERSION, 'seed': seed, 'extraction': group['extraction'],
                            'group': group['key'], 'sectors': group['sectors'],
                            'window_days': window, 'view': variant,
                            'companions': masks, 'companion_origins': origins}
                    tasks.append({'id': identity(task), **task})
    return {'version': VERSION, 'windows': list(WINDOWS), 'grouping': grouped,
            'seeds': seeds, 'campaigns': groups, 'tasks': tasks,
            'seed_policy': 'Every grouped original blind proposal; retain fitted assessments separately and use their own measured companion support.',
            'scope': 'Supplementary review evidence; all original results and conflicting campaigns remain separate.'}


def selected_curves(task, extractions):
    selected = set(task['sectors'])
    curves = [{**{k: c[k] for k in ('time', 'raw', 'flux', 'error')}, 'sector': int(c['sector'][0])}
              for c in extractions[task['extraction']] if int(c['sector'][0]) in selected]
    if {c['sector'] for c in curves} != selected:
        raise ValueError('Additional view is missing declared observations.')
    return curves


def unresolved_mask(task, extractions, context):
    """Return the identical unresolved result without starting a native worker.

    A mask that leaves too few events never reaches the period search. Reuse
    that same check in the parent; this changes execution cost, not coverage.
    """
    if task.get('companions'):
        _, receipt = additional_search.companion_view(selected_curves(task, extractions),
            task['seed']['candidate'], task['companions'])
        if receipt['state'] != 'sufficient':
            return execute(task, extractions, context)
    return None


def execute(task, extractions, context, *, checkpoint=None):
    """Run exactly the declared view; the artifact owner enforces time limits."""
    curves = selected_curves(task, extractions)
    return additional_search.follow_view(curves, task['seed']['candidate'], task['seed']['training_span'],
        context, window_days=task['window_days'], companions=task['companions'], checkpoint=checkpoint)
