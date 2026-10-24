#!/usr/bin/env python3
"""Audit a frozen expanded-observation evaluation against its original cohort.

Only terminal complete hosts enter measured rates. The original eligible cohort
remains visible even in an interim report; newly observed signals are separate.
Neither a clear flux screen nor an unknown alert is a validated planet.
"""
import argparse
from collections import Counter
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/worker'))
from app.discovery.science import same_signal


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def label(truth):
    disposition = truth.get('tfopwg_disp')
    return ('positive' if disposition in ('CP', 'KP') else
            'negative' if disposition in ('FP', 'FA') else 'unadjudicated')


def finite(*values):
    return all(isinstance(v, (int, float)) and math.isfinite(v) for v in values)


def valid_fit(fit):
    return (not fit.get('error') and finite(*(fit.get(k) for k in
            ('period_days', 'epoch_btjd', 'duration_hours')))
            and fit['period_days'] > 0 and fit['duration_hours'] > 0)


def match(candidate, truth):
    p, epoch, duration = (truth.get(k) for k in ('pl_orbper', 'pl_tranmid', 'pl_trandurh'))
    cp, ce = candidate.get('period_days'), candidate.get('epoch_btjd')
    return bool(finite(p, epoch, duration, cp, ce) and p > 0 and duration > 0
                and abs(cp / p - 1) <= .001
                and abs((ce - (epoch - 2457000) + p / 2) % p - p / 2) <= duration / 24)


def eligibility(times, truth):
    p, epoch, duration = (truth.get(k) for k in ('pl_orbper', 'pl_tranmid', 'pl_trandurh'))
    if not finite(p, epoch, duration) or p <= 0 or duration <= 0:
        return {'state': 'unscorable_reference', 'observed_events': None}
    if not .5 <= p <= 15:
        return {'state': 'outside_period_range', 'observed_events': None}
    # Unique cadences prevent two versions of one measurement counting as two.
    times = np.unique(times)
    cycles = np.rint((times - (epoch - 2457000)) / p)
    inside = abs(times - (epoch - 2457000) - cycles * p) <= duration / 48
    _, counts = np.unique(cycles[inside], return_counts=True)
    events = int(np.sum(counts >= 2))
    return {'state': 'eligible' if events >= 2 else 'fewer_than_two_observed_events',
            'observed_events': events}


@lru_cache(maxsize=8)
def bundle(folder):
    folder = Path(folder)
    complete = read(folder / 'complete.json')
    require(sha(folder / 'index.json') == complete['index_sha256'], 'Changed method index')
    require(sha(folder / 'settings.json') == complete['settings_sha256'], 'Changed run settings')
    return read(folder / 'settings.json'), read(folder / 'index.json')


def method(folder, identity, entry):
    path = Path(folder) / 'methods' / (identity + '.json')
    require(sha(path) == entry['sha256'], 'Changed completed method')
    return read(path)


def input_times(manifest_path, settings):
    manifest = read(manifest_path)
    require(sha(manifest_path) == settings['manifest_sha256'], 'Changed blind manifest')
    require(manifest['partition'] == settings['partition'] == 'tuning', 'Unexpected cohort partition')
    times = {}
    require({x['name'] for x in manifest['extractions']} == set(settings['inputs']),
            'Changed extraction identities')
    for item in manifest['extractions']:
        folder = Path(item['prepared'])
        expected = settings['inputs'][item['name']]
        meta = read(folder / 'input-curves.json')
        require(sha(folder / 'input-curves.json') == expected['metadata_sha256']
                and sha(folder / 'input-curves.npz') == expected['arrays_sha256'] == meta['arrays_sha256'],
                'Changed prepared photons')
        require(meta['tic'] == manifest['tic'] and meta['partition'] == manifest['partition'],
                'Photons belong to another target or partition')
        with np.load(folder / 'input-curves.npz', allow_pickle=False) as data:
            times[item['name']] = np.unique(data['rows'][:, 0])
    return manifest, times


def proposals(record, issues, recheck=None, *, identity=None):
    """Retain complete original/fitted decisions, never combine individual tests."""
    if record['state'] != 'complete':
        if record['state'] != 'not_applicable':
            issues['method_' + record['state']] += 1
        return []
    result = record['result']
    fits = {f['original_rank']: f['fit'] for f in result.get('timing_fits', []) if valid_fit(f['fit'])}
    if recheck is not None:
        if recheck['state'] != 'complete':
            issues['recheck_' + recheck['state']] += 1
            # Keep found signals, but no fabricated clear decisions.
        else:
            require(recheck['cadence_identity'] == result['cadence_identity'], 'Changed vetted photons')
    originals = (recheck.get('original_candidates', []) if recheck is not None
                 else result.get('candidates', []))
    decisions = {c['rank']: c.get('vetting', {}) for c in originals}
    evaluations = (recheck.get('fitted_flux_vetting', []) if recheck is not None
                   else result.get('fitted_flux_vetting', []))
    out = []
    for c in result.get('candidates', []):
        vet = decisions.get(c['rank'], {})
        if vet.get('status') not in ('clear', 'concern'):
            issues['original_vetting_not_evaluated'] += 1
        # An original pass belongs to the original ephemeris. A fitted timing
        # match cannot borrow it when its own complete checks did not pass.
        out.append({'primary': c, 'variants': [c],
                    'original_clear': vet.get('status') == 'clear', 'fitted_clear': False})
    evaluated = set()
    for evaluation in evaluations:
        if evaluation['state'] != 'evaluated':
            issues['fitted_not_evaluated'] += 1
            continue
        rank = evaluation['original_rank']
        require(rank not in evaluated, 'Duplicate fitted assessment')
        evaluated.add(rank)
        require(rank in fits and evaluation['fitted_ephemeris'] == {
            k: fits[rank][k] for k in ('period_days', 'epoch_btjd', 'duration_hours')}, 'Changed fitted ephemeris')
        vet = evaluation['vetting']
        if vet['status'] == 'not_evaluated':
            issues['fitted_vetting_not_evaluated'] += 1
        ephemeris = evaluation['fitted_ephemeris']
        out.append({'primary': ephemeris, 'variants': [ephemeris],
                    'original_clear': False, 'fitted_clear': vet['status'] == 'clear'})
    for rank, fit in fits.items():
        if rank not in evaluated:
            # Keep unvetted blind timing fits as detections, never as passes.
            out.append({'primary': fit, 'variants': [fit],
                        'original_clear': False, 'fitted_clear': False})
    if identity is not None:
        for number, proposal in enumerate(out):
            proposal['provenance'] = {'id': f'{identity}:{number}',
                                      'extraction': record['extraction'],
                                      'sectors': record['sectors'], 'profile': record['profile']}
    return out


def load_completed(case, folder, outcome):
    issues = Counter()
    rows = []
    if outcome['state'] == 'complete':
        results = folder / 'results'
        settings, index = bundle(results)
        require(settings['vet'] and settings['vet_fits'] and settings['refine'], 'Incomplete screening configuration')
        require(not settings.get('tls_profiles'), 'TLS is outside this frozen comparison')
        for identity, entry in index.items():
            rows.extend(proposals(method(results, identity, entry), issues, identity=identity))
        manifest = Path(case['manifest'])
    else:
        require(outcome['state'] == 'adopted_complete', 'Unsupported adopted run state')
        results = Path(outcome['prior'])
        settings, index = bundle(results)
        require(settings['refine'] and not settings.get('tls_profiles'), 'Changed adopted search configuration')
        require(sha(results / 'complete.json') == outcome['source_complete_sha256'], 'Changed adopted source')
        manifest = Path(outcome['manifest'])
        seen = set()
        rechecked = {}
        for receipt in sorted(Path(outcome['vetting']).glob('*/outcome.json')):
            require(read(receipt)['state'] == 'complete', 'Incomplete adopted vetting batch')
            batch = receipt.parent / 'results'
            config, entries = bundle(batch)
            require(config['include_original'] and config['manifest_sha256'] == settings['manifest_sha256']
                    and config['previous_complete_sha256'] == sha(results / 'complete.json')
                    and config['previous_index_sha256'] == sha(results / 'index.json'), 'Changed recheck source')
            require(set(entries) == set(config['selected_methods']), 'Changed batch membership')
            for identity, entry in entries.items():
                require(identity in index and identity not in seen, 'Duplicate or unexpected adopted method')
                seen.add(identity)
                recheck = method(batch, identity, entry)
                require(recheck['previous_method_sha256'] == index[identity]['sha256'], 'Changed original method')
                rechecked[identity] = recheck
        require(seen == set(index), 'Missing adopted methods')
        # Preserve search order regardless of which parallel batch finished first.
        for identity, entry in index.items():
            rows.extend(proposals(method(results, identity, entry), issues, rechecked[identity], identity=identity))
    require(case['manifest_sha256'] in (None, sha(manifest)), 'Changed planned manifest')
    description, times = input_times(manifest, settings)
    require(description['tic'] == case['tic'], 'Changed host identity')
    for entry in settings['inputs'].values():
        issues['input_failures'] += len(entry.get('input_failures', []))
    return rows, times, issues


def load_partial(case, folder, outcome):
    """Read only published methods from a terminal, unlocked native run.

    A timeout does not invalidate a previously completed detection. It also
    does not establish a miss or complete the host. Keep this evidence out of
    completed-host rates and verify the immutable subset while holding the
    writer's lock. Adopted runs with separately stored vetting need their own
    adapter; this function must not infer that their search has been vetted.
    """
    import fcntl
    require(outcome['state'] in ('timeout', 'failed'), 'Partial evidence requires a terminal native run')
    results = folder / 'results'
    required = ('settings.json', 'index.json', '.lock')
    if not all((results / name).exists() for name in required):
        return [], {}, Counter(), {'state': 'no_published_methods'}
    with (results / '.lock').open('r') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return [], {}, Counter(), {'state': 'writer_active'}
        require(not (results / 'complete.json').exists(), 'Terminal receipt contradicts completed source')
        require(read(folder / 'outcome.json') == outcome, 'Changed terminal outcome')
        identities = {name: sha(results / name) for name in ('settings.json', 'index.json')}
        settings, index = read(results / 'settings.json'), read(results / 'index.json')
        require(settings['vet'] and settings['vet_fits'] and settings['refine'],
                'Incomplete partial screening configuration')
        require(not settings.get('tls_profiles'), 'TLS is outside this frozen comparison')
        manifest = Path(case['manifest'])
        require(case['manifest_sha256'] == sha(manifest), 'Changed planned manifest')
        description, times = input_times(manifest, settings)
        require(description['tic'] == case['tic'], 'Changed host identity')
        rows, issues = [], Counter()
        for identity, entry in index.items():
            rows.extend(proposals(method(results, identity, entry), issues, identity=identity))
        require(all(sha(results / name) == value for name, value in identities.items())
                and read(folder / 'outcome.json') == outcome, 'Partial evidence changed during scoring')
        return rows, times, issues, {'state': 'verified_partial', 'published_methods': len(index),
                                    'identities': identities,
                                    'terminal_outcome_sha256': sha(folder / 'outcome.json')}


def load_adopted_partial(case, outcome, protocol_path, source):
    """Join separately completed checks to every published partial-search method.

    This explicit supplement never changes the frozen cohort receipt or makes
    the unfinished search complete. No batch or method may be picked by result.
    """
    import fcntl
    protocol_path, source = Path(protocol_path), Path(source)
    protocol = read(protocol_path)
    require(outcome['state'] == 'incomplete_adopted', 'Supplement requires an incomplete adopted search')
    results, manifest, terminal = (Path(protocol[k]) for k in ('prior', 'manifest', 'terminal'))
    require(protocol['tic'] == case['tic'] == outcome['tic']
            and results.resolve() == Path(outcome['prior']).resolve()
            and manifest.resolve() == Path(outcome['manifest']).resolve() == Path(case['manifest']).resolve(),
            'Partial supplement belongs to another search')
    expected = {protocol_path: sha(protocol_path), terminal: protocol['terminal_sha256'],
                manifest: protocol['manifest_sha256'],
                results / 'settings.json': protocol['source_settings_sha256'],
                results / 'index.json': protocol['source_index_sha256']}
    require(case['manifest_sha256'] == expected[manifest], 'Changed planned manifest')
    with (results / '.lock').open('r') as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        require(not (results / 'complete.json').exists(), 'Partial source is already complete')
        require(all(sha(p) == value for p, value in expected.items()), 'Changed partial supplement source')
        require(read(terminal)['state'] in ('timeout', 'failed') and read(terminal)['tic'] == case['tic'],
                'Invalid partial terminal receipt')
        settings, index = read(results / 'settings.json'), read(results / 'index.json')
        require(settings['refine'] and not settings.get('tls_profiles'), 'Changed partial search configuration')
        require(all(sha(source / name) == value for name, value in settings['source'].items()),
                'Adopted search science changed')
        description, times = input_times(manifest, settings)
        require(description['tic'] == case['tic'], 'Changed host identity')
        planned = [identity for group in protocol['groups'] for identity in group]
        require(len(planned) == len(set(planned)) == protocol['available_methods'] == len(index)
                and set(planned) == set(index), 'Partial plan must cover every published method exactly once')
        groups = {frozenset(group) for group in protocol['groups']}
        seen, rechecked, batches = set(), {}, []
        for receipt in sorted((protocol_path.parent / 'batches').glob('*/outcome.json')):
            record = read(receipt)
            require(record['state'] == 'complete' and record['protocol_sha256'] == expected[protocol_path],
                    'Incomplete or changed partial vetting batch')
            ids = record['method_ids']
            require(len(ids) == len(set(ids)) and frozenset(ids) in groups,
                    'Unexpected partial batch membership')
            batch = receipt.parent / 'results'
            config, entries = bundle(batch)
            require(config['include_original'] and config['previous_state'] == 'partial'
                    and config['previous_complete_sha256'] is None
                    and config['previous_index_sha256'] == expected[results / 'index.json']
                    and config['previous_settings_sha256'] == expected[results / 'settings.json']
                    and config['manifest_sha256'] == expected[manifest]
                    and config['terminal_outcome_sha256'] == expected[terminal]
                    and Path(config['terminal_outcome_path']).resolve() == terminal.resolve(),
                    'Changed partial recheck source')
            require(config['new_module_sha256'] == sha(source / 'services/worker/app/discovery/fitted_vetting.py')
                    and (not config.get('weak_short_circuit') or config['screening_module_sha256']
                         == sha(source / 'services/worker/app/discovery/screening_execution.py')),
                    'Changed partial vetting science')
            require(set(entries) == set(config['selected_methods']) == set(ids), 'Changed partial batch membership')
            for identity, entry in entries.items():
                require(identity in index and identity not in seen, 'Duplicate or unexpected partial method')
                seen.add(identity)
                recheck = method(batch, identity, entry)
                require(recheck['previous_method_sha256'] == index[identity]['sha256'], 'Changed original partial method')
                rechecked[identity] = recheck
            for p in (receipt, batch / 'complete.json', batch / 'settings.json', batch / 'index.json'):
                expected[p] = sha(p)
            batches.append({'outcome': str(receipt), 'outcome_sha256': expected[receipt],
                            'complete_sha256': expected[batch / 'complete.json']})
        require(seen == set(index), 'Missing partial vetting methods')
        rows, issues = [], Counter()
        for identity, entry in index.items():
            rows.extend(proposals(method(results, identity, entry), issues, rechecked[identity], identity=identity))
        require(not (results / 'complete.json').exists() and all(sha(p) == value for p, value in expected.items()),
                'Partial supplement changed during scoring')
        return rows, times, issues, {'state': 'verified_adopted_partial', 'published_methods': len(index),
                                    'protocol': str(protocol_path), 'protocol_sha256': expected[protocol_path],
                                    'terminal_outcome_sha256': expected[terminal], 'batches': batches}


def observed_signal(proposals_, truth, *, complete):
    matched = [p for p in proposals_ if any(match(v, truth) for v in p['variants'])]
    detected = bool(matched)
    retained = any(p['original_clear'] or p['fitted_clear'] for p in matched)
    return {'recovered': detected if complete or detected else None,
            'flux_clear': retained if complete or retained else None}


def alert_groups(proposals_, times):
    groups = []
    # The fixed comparison clusters original assessments before fitted ones.
    # Event-overlap matching is not transitive; completion order must not decide
    # how many alerts exist. Keep the same declared order in every adapter.
    ordered = ([p for p in proposals_ if p['original_clear']]
               + [p for p in proposals_ if p['fitted_clear'] and not p['original_clear']])
    for proposal in ordered:
        duplicate = next((g for g in groups if same_signal(g['primary'], proposal['primary'], times)), None)
        if duplicate is None:
            groups.append({'primary': proposal['primary'], 'variants': list(proposal['variants'])})
        else:
            duplicate['variants'].extend(proposal['variants'])
    return groups


def alert_audit(proposals_, refs, times):
    """Audit repeated known references without using labels to merge proposals.

    The frozen event-overlap grouping is deliberately unchanged. Over a long
    multi-season baseline, separately measured periods can fail that grouping
    yet match one catalogue reference. These are workload hypotheses, not
    independent true planets in a precision denominator.
    """
    counts = Counter()
    references = Counter()
    for group in alert_groups(proposals_, times):
        matched = [t for t in refs if any(match(v, t) for v in group['variants'])]
        labels = {label(t) for t in matched}
        counts[next(iter(labels)) if len(labels) == 1 else 'ambiguous' if labels else 'unadjudicated'] += 1
        if len(matched) == 1:
            references[str(matched[0]['toi'])] += 1
    return counts, {'matched_reference_groups': dict(references),
                    'references_with_multiple_alert_groups': sum(n > 1 for n in references.values()),
                    'extra_groups_matching_one_reference': sum(n - 1 for n in references.values())}


def alert_counts(proposals_, refs, times):
    return alert_audit(proposals_, refs, times)[0]


def false_alert_bounds(counts):
    total = sum(counts.values())
    unknown = counts['ambiguous'] + counts['unadjudicated']
    return {'total_alerts': total, 'known_false': counts['negative'], 'unknown': unknown,
            'minimum': counts['negative'] / total if total else None,
            'maximum': (counts['negative'] + unknown) / total if total else None}


def baseline_proposals(cohort, tic, fitted):
    source = cohort / 'cases' / tic / 'results'
    _, index = bundle(source)
    issues = Counter()
    if fitted is not None:
        results = fitted / 'cases' / tic / 'results'
        config, rechecks = bundle(results)
        require(config['previous_complete_sha256'] == sha(source / 'complete.json')
                and config['previous_index_sha256'] == sha(source / 'index.json')
                and config['manifest_sha256'] == sha(cohort / 'cases' / tic / 'search-manifest.json')
                and set(rechecks) == set(index), 'Changed paired baseline')
    out = []
    for identity, entry in index.items():
        record = method(source, identity, entry)
        recheck = None
        if fitted is not None:
            recheck = method(results, identity, rechecks[identity])
            require(recheck['previous_method_sha256'] == entry['sha256'], 'Changed paired baseline method')
            if not config.get('include_original'):
                recheck['original_candidates'] = record.get('result', {}).get('candidates', [])
        out.extend(proposals(record, issues, recheck))
    return out


def verify_preserved_reference(cohort, case, settings, source, fitted_config=None):
    """Prove the old reference is an unchanged subset of the new search."""
    old = read(cohort / 'cases' / case['tic'] / 'search-manifest.json')
    manifest = Path(case['manifest'])
    new = read(manifest)
    require(case['manifest_sha256'] == sha(manifest), 'Changed expanded manifest')
    require(new['tic'] == old['tic'] == case['tic'] and new['partition'] == old['partition'],
            'Reference belongs to another host or partition')
    require(all(old.get(k) == new.get(k) for k in ('options', 'star', 'profiles', 'reference_sectors')),
            'Reference options, stellar inputs, profiles or sectors changed')
    require(len(old['extractions']) == 1, 'Reference reuse requires one original extraction')
    selected = [x for x in new['extractions'] if x['name'] == new['reference_extraction']]
    require(len(selected) == 1, 'Expanded reference is missing or duplicated')
    folder = Path(selected[0]['prepared'])
    meta = read(folder / 'input-curves.json')
    expected = settings['inputs'][old['extractions'][0]['name']]['arrays_sha256']
    require(meta['tic'] == case['tic'] and meta['partition'] == new['partition']
            and sha(folder / 'input-curves.npz') == meta['arrays_sha256'] == expected,
            'Expanded reference photons changed')
    require(all(sha(source / name) == value for name, value in settings['source'].items()),
            'Original reference science changed')
    if fitted_config is not None:
        require(sha(source / 'services/worker/app/discovery/fitted_vetting.py')
                == fitted_config['new_module_sha256'], 'Reference fitted-vetting science changed')
    return {'state': 'verified', 'expanded_manifest_sha256': sha(manifest),
            'reference_arrays_sha256': expected,
            'fitted_module_sha256': fitted_config['new_module_sha256'] if fitted_config else None,
            'original_settings_sha256': sha(cohort / 'cases' / case['tic'] / 'results/settings.json')}


def score(cohort, evaluation, fitted=None, *, include_preserved_reference=False, partial_vetting_protocols=()):
    original = read(cohort / 'protocol.json')
    protocol = read(evaluation / 'protocol.json')
    require(protocol['parent_cohort_protocol_sha256'] == sha(cohort / 'protocol.json'), 'Changed parent cohort')
    hosts = {c['host']['tic']: c['host'] for c in original['cases']}
    supplements = {}
    for path in partial_vetting_protocols:
        tic = read(path)['tic']
        require(tic in hosts and tic not in supplements, 'Unknown or duplicate partial supplement target')
        supplements[tic] = Path(path)
    require(len(hosts) == len(original['cases']) == len(protocol['cases'])
            and set(hosts) == {c['tic'] for c in protocol['cases']}, 'Changed or duplicated cohort membership')
    if fitted is not None:
        require(read(fitted / 'protocol.json')['parent_protocol_sha256'] == sha(cohort / 'protocol.json'),
                'Changed paired baseline cohort')
    if include_preserved_reference:
        require(read(evaluation / 'source-identity.json') == protocol['revision'],
                'Expanded source identity differs from protocol')
    states, issues, alerts, multiplicity = Counter(), Counter(), Counter(), Counter()
    evidence_states = Counter()
    observed = {group: Counter() for group in ('positive', 'negative')}
    counts = {name: {g: Counter() for g in ('positive', 'negative')}
              for name in ('original_coverage', 'newly_covered')}
    rows = []
    for case in protocol['cases']:
        tic = case['tic']
        folder = evaluation / 'cases' / tic
        receipt = folder / 'outcome.json'
        outcome = read(receipt) if receipt.exists() else {'state': 'pending'}
        state = outcome['state']
        states[state] += 1
        if receipt.exists():
            require(outcome['tic'] == tic and outcome['protocol_sha256'] == sha(evaluation / 'protocol.json'),
                    'Changed completion receipt')
        settings, _ = bundle(cohort / 'cases' / tic / 'results')
        require(settings['refine'] and settings['vet'], 'Unsupported original comparison')
        _, reference = input_times(cohort / 'cases' / tic / 'search-manifest.json', settings)
        require(len(reference) == 1, 'Original comparison must have one declared extraction')
        reference_times = next(iter(reference.values()))
        done = state in ('complete', 'adopted_complete')
        found, expanded, host_issues = load_completed(case, folder, outcome) if done else ([], {}, Counter())
        evidence = {'state': 'complete'} if done else {'state': 'not_available'}
        available = found
        if state in ('timeout', 'failed') and case.get('mode') == 'new_complete_pipeline':
            available, _, _, evidence = load_partial(case, folder, outcome)
        if tic in supplements:
            available, _, host_issues, evidence = load_adopted_partial(
                case, outcome, supplements[tic], evaluation / 'source')
        evidence_states[evidence['state']] += 1
        baseline = baseline_proposals(cohort, tic, fitted) if done or include_preserved_reference else []
        reference_reuse = None
        if include_preserved_reference:
            fitted_config = bundle(fitted / 'cases' / tic / 'results')[0] if fitted is not None else None
            reference_reuse = verify_preserved_reference(cohort, case, settings, evaluation / 'source', fitted_config)
            available = [*available, *baseline]
        issues.update(host_issues)
        signals = []
        for truth in hosts[tic]['references']:
            group = label(truth)
            if group not in ('positive', 'negative'):
                continue
            before = eligibility(reference_times, truth)
            observed_result = observed_signal(available, truth, complete=done)
            # This endpoint has the original fixed denominator, including
            # pending/time-out hosts. Missing evidence is unresolved, never a
            # measured miss. It is distinct from completed-host rates below.
            if before['state'] == 'eligible':
                count = observed[group]
                count['fixed_eligible_signals'] += 1
                count['recovered_so_far'] += observed_result['recovered'] is True
                count['flux_clear_so_far'] += observed_result['flux_clear'] is True
                count['recovery_unresolved'] += observed_result['recovered'] is None
                count['flux_unresolved'] += observed_result['flux_clear'] is None
                count['completed_without_recovery'] += observed_result['recovered'] is False
                count['completed_without_flux_clear'] += observed_result['flux_clear'] is False
            # Count coverage within an extraction, never splice alternate reductions.
            after = max((eligibility(t, truth) for t in expanded.values()),
                        key=lambda x: x['observed_events'] or 0, default=None)
            lane = 'original_coverage' if before['state'] == 'eligible' else 'newly_covered'
            row = {'toi': truth['toi'], 'label': group, 'original_coverage': before,
                   'expanded_coverage': after, 'recovered': None, 'flux_clear': None,
                   'baseline_recovered': None, 'baseline_flux_clear': None,
                   'observed_evidence': observed_result}
            c = counts[lane][group]
            if before['state'] == 'eligible':
                c['fixed_eligible_signals'] += 1
            if before['state'] == 'eligible' or (after and after['state'] == 'eligible'):
                if done:
                    c['evaluated_signals'] += 1
                    matched = [p for p in found if any(match(v, truth) for v in p['variants'])]
                    row.update(recovered=bool(matched), flux_clear=any(
                        p['original_clear'] or p['fitted_clear'] for p in matched))
                    c['recovered'] += row['recovered']
                    c['flux_clear'] += row['flux_clear']
                    if lane == 'original_coverage':
                        previous = [p for p in baseline if any(match(v, truth) for v in p['variants'])]
                        row.update(baseline_recovered=bool(previous), baseline_flux_clear=any(
                            p['original_clear'] or p['fitted_clear'] for p in previous))
                        c['baseline_recovered'] += row['baseline_recovered']
                        c['baseline_flux_clear'] += row['baseline_flux_clear']
                        c['recovery_gains'] += row['recovered'] and not row['baseline_recovered']
                        c['recovery_losses'] += row['baseline_recovered'] and not row['recovered']
                        c['alert_gains'] += row['flux_clear'] and not row['baseline_flux_clear']
                        c['alert_losses'] += row['baseline_flux_clear'] and not row['flux_clear']
                else:
                    c['pending_signals'] += 1
            signals.append(row)
        host_alerts, audit = (alert_audit(found, hosts[tic]['references'],
                             np.unique(np.concatenate(list(expanded.values())))) if done else (Counter(), None))
        alerts.update(host_alerts)
        if audit:
            multiplicity.update({k: audit[k] for k in
                                 ('references_with_multiple_alert_groups', 'extra_groups_matching_one_reference')})
        rows.append({'tic': tic, 'state': state, 'signals': signals, 'available_evidence': evidence,
                     'preserved_reference': reference_reuse,
                     'alerts': dict(host_alerts) if done else None, 'alert_multiplicity': audit,
                     'method_issues': dict(host_issues)})
    metrics = {}
    for lane, groups in counts.items():
        metrics[lane] = {}
        for group, c in groups.items():
            n = c['evaluated_signals']
            metrics[lane][group] = {**dict(c), 'evaluated_recovery': c['recovered'] / n if n else None,
                                   'evaluated_flux_acceptance': c['flux_clear'] / n if n else None}
    return {'scope': 'Paired tuning evaluation with additional observations. Rates cover completed hosts only; missing hosts and methods stay explicit. Flux checks do not establish source attribution or planet validation. Unknown alerts are not presumed true or false.',
            'protocol_sha256': sha(evaluation / 'protocol.json'), 'parent_protocol_sha256': sha(cohort / 'protocol.json'),
            'paired_baseline': 'original_and_fitted' if fitted else 'original_only',
            'paired_baseline_protocol_sha256': sha(fitted / 'protocol.json') if fitted else None,
            'scorer_sha256': sha(__file__), 'deduplicator_sha256': sha(Path(__file__).resolve().parents[1] / 'services/worker/app/discovery/science.py'),
            'planned_hosts': len(hosts), 'cohort_states': dict(states), 'metrics': metrics,
            'observed_fixed_cohort': {
                'scope': 'Verified detections and whole flux passes from completed hosts and published methods of terminal partial runs, including explicitly supplied complete vetting batches. Original fixed eligibility denominator. Unresolved searches are not misses; no final false-alert fraction or planet-classification accuracy is inferred.',
                'evidence_states': dict(evidence_states),
                'includes_preserved_reference': include_preserved_reference,
                'reference_scope': 'Whole original/fitted reference decisions carried only after identical photons, options, stellar inputs, profiles and original scientific source are verified. Expanded search completion remains separate.' if include_preserved_reference else None,
                'signals': {group: dict(count) for group, count in observed.items()}},
            'union_alerts': dict(alerts), 'selected_cohort_false_alert_bounds': false_alert_bounds(alerts),
            'alert_multiplicity': dict(multiplicity),
            'alert_unit_warning': 'Alert counts use the frozen ephemeris grouping and may repeat one physical signal across campaigns. False-alert bounds describe these hypothesis groups, not distinct planets; resolve duplicates before reporting distinct-signal precision.',
            'method_issues': dict(issues), 'rows': rows}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cohort', required=True, type=Path)
    parser.add_argument('--evaluation', required=True, type=Path)
    parser.add_argument('--previous-fitted', type=Path, help='Completed fitted-vetting comparison for the original photons')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--include-preserved-reference', action='store_true',
                        help='Include verified unchanged original reference measurements in observed counts; never mark pending expanded searches complete.')
    parser.add_argument('--partial-vetting-protocol', action='append', type=Path, default=[],
                        help='Explicit separately completed vetting protocol for all published methods of an incomplete adopted search; repeat per target.')
    args = parser.parse_args()
    report = score(args.cohort, args.evaluation, args.previous_fitted,
                   include_preserved_reference=args.include_preserved_reference,
                   partial_vetting_protocols=args.partial_vetting_protocol)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.output.with_suffix('.tmp')
    tmp.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    tmp.replace(args.output)
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, indent=2))
