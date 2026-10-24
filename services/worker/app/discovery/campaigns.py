"""Supplemental search groups chosen only from observation coverage.

Keep individual observations and partition observing seasons at long gaps. Each
season is split further when necessary to retain the existing period-grid and
cadence limits. Every input remains represented, including an explicit failure
if even a single observation exceeds those limits. Existing reference/expanded
searches remain separate; this planner does not replace or rank their results.
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np

from .science import bounded_combined_curves

VERSION = 'tess-coverage-campaigns-2'
DEFAULT_GAP_DAYS = 90.


def plan_campaigns(curves, options, *, gap_days=DEFAULT_GAP_DAYS):
    """Return deterministic sector groups without reading fluxes or labels.

    Overlapping observation intervals are kept in separate supplemental
    campaigns to avoid counting alternate reductions of the same exposures as
    independent photons. Actual arrays, uncertainty values and quality masks
    are untouched. Short or oversized inputs are reported, never silently lost.
    """
    if not math.isfinite(gap_days) or gap_days <= 0:
        raise ValueError('Campaign gap must be a finite positive duration.')
    ordered = []
    seen = set()
    for curve in curves:
        t, labels = np.asarray(curve['time']), np.asarray(curve['sector'])
        if (t.ndim != 1 or labels.shape != t.shape or not len(t)
                or not np.all(np.isfinite(t)) or np.any(np.diff(t) <= 0)
                or not np.all(labels == labels[0]) or not np.isfinite(labels[0])
                or float(labels[0]) != int(labels[0])):
            raise ValueError('Campaign inputs need ordered distinct timestamps and one sector identity per curve.')
        label = int(labels[0])
        if label in seen:
            raise ValueError('Choose one extraction per sector before planning campaigns.')
        seen.add(label)
        ordered.append((float(t[0]), float(t[-1]), label, curve))
    ordered.sort(key=lambda item: item[:3])
    groups = {}

    def add(selected, role, coverage):
        sectors = tuple(int(np.asarray(c['sector'])[0]) for c in selected)
        if sectors not in groups:
            identity = {'version': VERSION, 'sectors': sectors, 'gap_days': gap_days}
            key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]
            groups[sectors] = {'key': 'campaign-' + key, 'sectors': list(sectors), 'roles': [],
                              'start_btjd': min(float(c['time'][0]) for c in selected),
                              'end_btjd': max(float(c['time'][-1]) for c in selected),
                              'cadences': sum(len(c['time']) for c in selected),
                              'within_search_budget': bool(coverage['selected_sectors']),
                              'coverage': coverage}
        if role not in groups[sectors]['roles']:
            groups[sectors]['roles'].append(role)

    # Cheap single-observation passes always remain available, including a
    # sector which would otherwise be omitted from a combined search.
    for _, _, _, curve in ordered:
        selected, coverage = bounded_combined_curves([curve], options)
        add(selected, 'individual', coverage)

    # Preserve the existing recent-observation lane, plus any longer baseline
    # the unchanged grid can support. Season grouping alone can lose a weak
    # coherent signal whose evidence spans multiple observing visits.
    for members, role in ((ordered[-8:], 'recent'), (ordered, 'combined')):
        if members:
            selected, coverage = bounded_combined_curves([item[3] for item in members], options)
            nonoverlapping = all(float(a['time'][-1]) <= float(b['time'][0])
                                 for a, b in zip(selected, selected[1:]))
            if coverage['selected_sectors'] and nonoverlapping:
                add(selected, role, coverage)

    seasons, boundaries, current = [], [], []
    for item in ordered:
        if current:
            previous = current[-1]
            gap = item[0] - previous[1]
            if gap > gap_days or gap < 0:
                seasons.append(current)
                boundaries.append({'before_sector': item[2], 'after_sector': previous[2],
                                   'gap_days': gap, 'reason': 'long_gap' if gap > gap_days else 'overlapping_intervals'})
                current = []
        current.append(item)
    if current:
        seasons.append(current)

    pending = [[item[3] for item in season] for season in seasons]
    while pending:
        season = pending.pop(0)
        selected, coverage = bounded_combined_curves(season, options)
        if not coverage['selected_sectors']:
            # Every member already has an explicit individual group above.
            # A failed multi-observation grid is not a reason to drop those.
            continue
        add(selected, 'observing_season', coverage)
        selected_labels = set(coverage['selected_sectors'])
        remainder = []
        for curve in season:
            if int(np.asarray(curve['sector'])[0]) in selected_labels:
                if remainder:
                    pending.append(remainder)
                    remainder = []
            else:
                remainder.append(curve)
        if remainder:
            pending.append(remainder)
    represented = {s for group in groups.values() for s in group['sectors']}
    assert represented == seen, 'Every supplied sector must remain represented.'
    searchable = {s for group in groups.values() if group['within_search_budget'] for s in group['sectors']}
    return {'version': VERSION, 'gap_days': gap_days, 'groups': list(groups.values()),
            'input_sectors': [item[2] for item in ordered], 'boundaries': boundaries,
            'unsearchable_sectors': sorted(seen - searchable),
            'omitted_sectors': [], 'selection_evidence': 'Observation timestamps and unchanged search budgets only; no fluxes, planet identities or ephemerides.'}
