"""Stream a consistent search over independent TESS extraction campaigns.

Reference measurements, profile measurements and extraction provenance stay
separate. Agreement between pipelines is not independent photons or planet
validation. The caller persists each yielded artifact before requesting more
work, so a large target need not retain every method's arrays in memory.
"""
import numpy as np

from .campaigns import plan_campaigns
from .legacy_search import search as reference_search
from .search_profiles import iter_group, PRESERVATION_PROFILES

VERSION = 'tess-campaign-pipeline-1'


def iter_search(extractions, known, options, *, reference_extraction, reference_sectors,
                profiles=PRESERVATION_PROFILES, progress=lambda *_: None,
                restored=None, execution_order='individual-first'):
    """Search prepared observations without consulting expected outcomes.

    ``extractions`` maps source names to decoded curves, with one product per
    sector in each source. Explicit reference inputs preserve the original user
    selection. A failed method/source cannot remove another source's result.
    ``restored`` is an artifact-owner callback: it must verify implementation,
    dependency, input and output hashes before returning completed profiles.
    """
    if execution_order not in ('individual-first', 'coverage-first', 'round-robin'):
        raise ValueError('Unknown campaign execution order')
    if reference_extraction not in extractions:
        raise ValueError('The reference extraction is missing.')
    requested = set(reference_sectors)
    if not requested or len(requested) != len(reference_sectors):
        raise ValueError('Declare distinct reference sectors.')
    plans = {}
    for source, curves in extractions.items():
        if not isinstance(source, str) or not source:
            raise ValueError('Each extraction needs a source identity.')
        plans[source] = plan_campaigns(curves, options)
    reference = [c for c in extractions[reference_extraction]
                 if int(np.asarray(c['sector'])[0]) in requested]
    present = {int(np.asarray(c['sector'])[0]) for c in reference}
    if present != requested:
        raise ValueError('The declared reference observations are missing.')
    yield {'kind': 'plan', 'version': VERSION, 'extractions': plans,
           'reference_extraction': reference_extraction, 'reference_sectors': sorted(requested),
           'profiles': list(profiles)}
    descriptor = {'kind': 'search', 'extraction': reference_extraction,
                  'group': 'reference', 'sectors': sorted(requested), 'profile': 'baseline-reference'}
    try:
        prior_reference = restored(reference_extraction, {'key': 'reference'}, ('baseline-reference',)) if restored else {}
        result = prior_reference.get('baseline-reference')
        if result is None:
            result = reference_search(reference, known, options, progress)
    except Exception as error:
        yield {**descriptor, 'state': 'failed', 'error': type(error).__name__ + ': ' + str(error)}
    else:
        yield {**descriptor, 'state': 'complete', 'result': result}
    # Individual observations come first across all sources. Slow combined
    # searches do not prevent early evidence from another extraction arriving.
    tasks = [(len(group['sectors']), group['cadences'], source, group)
             for source, plan in plans.items() for group in plan['groups']]
    if execution_order == 'coverage-first':
        # Start with recent combined observations and seasons, while keeping
        # every individual observation and every unchanged profile in the plan.
        # This brings faint multi-transit evidence forward in bounded runs.
        def priority(task):
            group = task[3]
            roles = set(group['roles'])
            role = (0 if task[0] > 1 and 'recent' in roles else
                    1 if task[0] > 1 and 'observing_season' in roles else
                    2 if task[0] > 1 else 3)
            return role, task[1], task[2], group['key']
        tasks.sort(key=priority)
    else:
        tasks.sort(key=lambda task: (task[0], task[1], task[2], task[3]['key']))
    def records_for(source, group):
        descriptor = {'kind': 'search', 'extraction': source, 'group': group['key'],
                      'sectors': group['sectors'], 'roles': group['roles']}
        if not group['within_search_budget']:
            yield {**descriptor, 'state': 'unavailable', 'coverage': group['coverage']}
            return
        selected = set(group['sectors'])
        curves = sorted((c for c in extractions[source] if int(np.asarray(c['sector'])[0]) in selected),
                        key=lambda c: float(c['time'][0]))
        completed = restored(source, group, profiles) if restored else None
        for name, result, error in iter_group(curves, known, options, profiles=profiles,
                                              progress=progress, completed=completed):
            yield {**descriptor, 'profile': name,
                   **({'state': 'failed', 'error': error} if error is not None else
                      {'state': result.get('state', 'complete'), 'result': result})}

    if execution_order == 'round-robin':
        # Each campaign supplies one unchanged profile before any campaign
        # starts its next profile. Keep each group's own generator/SHO seed:
        # interleaving must never mix measurements or profile dependencies.
        # Streaming consumers release csv_data before requesting another item.
        pending = [records_for(source, group) for _, _, source, group in tasks]
        try:
            while pending:
                following = []
                for iterator in pending:
                    try:
                        record = next(iterator)
                    except StopIteration:
                        continue
                    following.append(iterator)
                    yield record
                pending = following
        finally:
            for iterator in pending:
                iterator.close()
    else:
        for _, _, source, group in tasks:
            yield from records_for(source, group)
