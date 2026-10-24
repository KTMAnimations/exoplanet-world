"""Evaluate complete flux checks again at a blind fitted ephemeris.

The original search and its vetting remain immutable. A second evaluation uses
the same filtered photons and original companion masks, changing only this
signal's period, epoch and duration. No catalog timing or per-check selection is
accepted, and neither evaluation establishes the transit's source.
"""
from copy import deepcopy
import math

from .reports import vet_candidate

VERSION = 'blind-fit-flux-vetting-1'
EPHEMERIS = ('period_days', 'epoch_btjd', 'duration_hours')


def valid_ephemeris(fit):
    return (not fit.get('error')
            and all(isinstance(fit.get(k), (int, float))
                    and not isinstance(fit[k], bool) and math.isfinite(fit[k])
                    for k in EPHEMERIS)
            and fit['period_days'] > 0
            and 0 < fit['duration_hours'] < fit['period_days'] * 24)


def vet_fitted_hypotheses(data, candidates, timing_fits, context, *, vetter=None):
    """Return separate fitted evaluations without altering the original ones."""
    by_rank = {c['rank']: c for c in candidates}
    if len(by_rank) != len(candidates):
        raise ValueError('Candidate ranks must be unique within one method.')
    seen, evaluations = set(), []
    for record in timing_fits:
        rank, fit = record['original_rank'], record['fit']
        if rank in seen or rank not in by_rank:
            raise ValueError('Timing fit has a duplicate or unknown origin rank.')
        seen.add(rank)
        evaluation = {'version': VERSION, 'original_rank': rank,
                      'original_ephemeris': {k: by_rank[rank][k] for k in EPHEMERIS},
                      'companion_policy': 'Unchanged original hypotheses and masks'}
        if not valid_ephemeris(fit):
            evaluation.update(state='not_evaluated', reason='Blind timing fit unavailable or invalid')
        else:
            candidate = deepcopy(by_rank[rank])
            candidate.pop('vetting', None)
            candidate.update({k: fit[k] for k in EPHEMERIS})
            candidate['epoch_bjd_tdb'] = candidate['epoch_btjd'] + 2457000
            # Only this hypothesis changes. Other fitted signals do not change
            # its masks or silently alter the measurements being compared.
            companions = [candidate if c['rank'] == rank else deepcopy(c) for c in candidates]
            (vetter or vet_candidate)(data, candidate, {**context, 'candidates': companions})
            evaluation.update(state='evaluated', fitted_ephemeris={k: fit[k] for k in EPHEMERIS},
                              vetting=candidate['vetting'])
        evaluations.append(evaluation)
    return evaluations
