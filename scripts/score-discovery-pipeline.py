#!/usr/bin/env python3
"""Score the fixed integrated pipeline without feeding labels to its search.

Keep original, fitted and additional measurements independently addressable.
Unknown alerts are not false planets; unfinished execution is not a successful
rejection. Report the declared denominator even when coverage is incomplete.
"""
import argparse
from collections import Counter
import fcntl
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / 'services/worker'))
from app.discovery import additional_pipeline, hypothesis_groups, screening_policy
from discovery_additional_execution import check_frozen, digest, read, saved

spec = importlib.util.spec_from_file_location('fixed_pipeline_matching',
    Path(__file__).with_name('score-discovery-expanded-evaluation.py'))
matching = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matching)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def measured(identity, timing, vetting, record, stage):
    return {'id': identity, 'ephemeris': {k: timing[k] for k in
             ('period_days', 'epoch_btjd', 'duration_hours')},
            'extraction': record['extraction'], 'sectors': record['sectors'], 'stage': stage,
            'decision': screening_policy.decide(vetting, {'state': 'pending'}),
            'snr': vetting.get('metrics', {}).get('MES')}


def original_rows(identity, record):
    if record['state'] != 'complete':
        return []
    result = record['result']
    rows = [measured(identity + ':original:' + str(c['rank']), c, c.get('vetting', {}), record, 'original')
            for c in result['candidates']]
    fits = {f['original_rank']: f['fit'] for f in result.get('timing_fits', [])
            if matching.valid_fit(f['fit'])}
    evaluations = {}
    for e in result.get('fitted_flux_vetting', []):
        if e['state'] != 'evaluated':
            continue
        rank = e['original_rank']
        require(rank in fits and rank not in evaluations and e['fitted_ephemeris'] == {
            k: fits[rank][k] for k in ('period_days', 'epoch_btjd', 'duration_hours')},
            'Fitted assessment does not belong to its measured timing.')
        evaluations[rank] = e['vetting']
    for rank, fit in fits.items():
        # A timing match without its own native checks remains a detection,
        # never a review pass borrowed from the original measurement.
        rows.append(measured(identity + ':fitted:' + str(rank), fit,
                             evaluations.get(rank, {}), record, 'fitted'))
    return rows


def additional_rows(task, payload):
    rows = []
    result = payload.get('result', {})
    for number, peak in enumerate(result.get('peaks', [])):
        timing = {'period_days': peak['period'], 'epoch_btjd': peak['transit_time'],
                  'duration_hours': peak['duration'] * 24}
        rows.append(measured(task['id'] + ':peak:' + str(number), timing, {}, task, 'additional_search'))
    for number, alternative in enumerate(result.get('alternatives', [])):
        for c in alternative.get('native', {}).get('candidates', []):
            row = measured(task['id'] + ':native:' + str(number) + ':' + str(c['rank']),
                           c, c['vetting'], task, 'additional_native')
            require(row['decision'] == c['decision'], 'Additional decision differs from the frozen policy.')
            rows.append(row)
    return rows


def group_class(labels):
    labels = set(labels)
    if labels == {'positive'}:
        return 'known_positive'
    if labels == {'negative'}:
        return 'known_negative'
    if not labels or labels == {'unadjudicated'}:
        return 'unadjudicated'
    return 'conflicting_reference_matches'


def reference_rows(tic, truths, hypotheses, execution_complete, coverage_complete):
    result = []
    for truth in truths:
        found = [h for h in hypotheses if matching.match(h['ephemeris'], truth)]
        alerts = [h for h in found if h['decision']['review_alert']]
        result.append({'tic': tic, 'toi': str(truth['toi']), 'label': matching.label(truth),
            'detected': bool(found), 'review_alert': bool(alerts),
            'execution_complete': execution_complete, 'coverage_complete': coverage_complete,
            'detection_stages': dict(Counter(h['stage'] for h in found)),
            'review_evidence': [h['id'] for h in alerts]})
    return result


def summary(references, groups):
    result = {}
    for label in ('positive', 'negative', 'unadjudicated'):
        selected = [r for r in references if r['label'] == label]
        detected = sum(r['detected'] for r in selected)
        alerted = sum(r['review_alert'] for r in selected)
        complete = bool(selected) and all(r['execution_complete'] and r['coverage_complete'] for r in selected)
        result[label] = {'declared_references': len(selected), 'detected': detected,
            'review_alerts': alerted, 'not_alerted': len(selected) - alerted,
            'not_alerted_with_incomplete_execution': sum(not r['review_alert'] and not r['execution_complete'] for r in selected),
            'not_alerted_with_missing_coverage': sum(not r['review_alert'] and not r['coverage_complete'] for r in selected),
            'observed_alert_fraction': alerted / len(selected) if selected else None,
            'fraction_is_lower_bound': not complete,
            'interpretation': 'Known-positive recovery' if label == 'positive' else
                              'Known-negative reference alert rate; not final-alert false discovery rate' if label == 'negative' else
                              'Candidate retrieval; these references are not adjudicated planets'}
    counts = Counter(g['reference_class'] for g in groups)
    total = len(groups)
    unknown = counts['unadjudicated'] + counts['conflicting_reference_matches']
    result['alert_groups'] = {'total': total, 'classes': dict(counts),
        'known_false_fraction_lower_bound': counts['known_negative'] / total if total else None,
        'known_false_fraction_upper_bound': (counts['known_negative'] + unknown) / total if total else None,
        'scope': 'Bounds among saved alert groups only. Unknown or conflicting alerts are not declared false; classification is not planet validation.'}
    return result


def collect(case, *, allow_partial=False):
    root = Path(case['results'])
    with (root / '.lock').open('r') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('Cannot score a pipeline while its writer is active.') from error
        manifest = check_frozen(Path(case['manifest']), SOURCE, root)
        require(manifest['tic'] == case['tic'] and manifest['partition'] == case['partition'],
                'Scoring case belongs to another target or partition.')
        settings = read(root / 'settings.json')
        require(settings.get('additional_views') and settings['vet'] and settings['vet_fits'],
                'This scorer requires the complete declared integrated policy.')
        complete = read(root / 'complete.json') if (root / 'complete.json').exists() else None
        require(complete is not None or allow_partial, 'Pipeline is unfinished; request an explicit partial snapshot.')
        if complete:
            require(complete['index_sha256'] == digest(root / 'index.json') and
                    complete['settings_sha256'] == digest(root / 'settings.json'), 'Changed pipeline completion evidence.')
        records, rows, fingerprints = {}, [], {}
        for key, entry in read(root / 'index.json').items():
            path = root / 'methods' / (key + '.json')
            require(digest(path) == entry['sha256'], 'Changed original method.')
            record = read(path)
            require(record['state'] == entry['state'], 'Original method state differs from its index.')
            records[key] = record
            rows.extend(original_rows(key, record))
            fingerprints[str(path)] = entry['sha256']
        extractions, coverage, input_failures = {}, {}, []
        for item in manifest['extractions']:
            folder = Path(item['prepared'])
            metadata = read(folder / 'input-curves.json')
            input_failures.extend(metadata.get('input_failures', []))
            with np.load(folder / 'input-curves.npz', allow_pickle=False) as packed:
                data = packed['rows']
            extractions[item['name']] = []
            coverage[item['name']] = {}
            for s in np.unique(data[:, 4]):
                mask = data[:, 4] == s
                coverage[item['name']][int(s)] = data[mask, 0]
                extractions[item['name']].append(dict(time=data[mask, 0], raw=data[mask, 1],
                    flux=data[mask, 2], error=data[mask, 3], sector=data[mask, 4]))
        plan_path = root / 'additional-plan.json'
        states = Counter()
        if plan_path.exists():
            plan = read(plan_path)
            expected = {**additional_pipeline.plan(extractions, records, manifest['options']),
                        'initial_index_sha256': digest(root / 'index.json')}
            require(plan == expected, 'Additional schedule differs from original measurements and coverage.')
            binding = {'plan_sha256': digest(plan_path), 'settings_sha256': digest(root / 'settings.json')}
            if complete:
                receipt = read(root / 'additional-complete.json')
                require(digest(root / 'additional-complete.json') == complete['additional_sha256']
                        and all(receipt[k] == v for k, v in binding.items())
                        and set(receipt['artifacts']) == {t['id'] for t in plan['tasks']},
                        'Changed additional completion evidence.')
            for task in plan['tasks']:
                path = root / 'additional' / (task['id'] + '.json')
                payload = saved(path, task, binding)
                if payload is None:
                    require(not complete, 'Completed pipeline is missing an additional artifact.')
                    states['unvisited'] += 1
                    continue
                if complete:
                    require(digest(path) == receipt['artifacts'][task['id']], 'Changed terminal additional measurement.')
                states[payload['state']] += 1
                rows.extend(additional_rows(task, payload))
                fingerprints[str(path)] = digest(path)
        else:
            states['schedule_not_reached'] += 1
        # Insufficient optional masked coverage stays visible. It is not a
        # negative measurement and cannot erase the complete unmasked view.
        execution_complete = complete is not None
        required = Counter(r['state'] for r in records.values())
        failed_execution = any(states[s] for s in ('failed', 'timeout_unresolved', 'unvisited', 'interrupted', 'schedule_not_reached'))
        coverage_complete = (execution_complete and not input_failures and not failed_execution
                             and not required['failed'] and not required['unavailable'])
        reviewed = [r for r in rows if r['decision']['review_alert']]
        grouped = hypothesis_groups.group_hypotheses(reviewed, coverage)
        by_id = {r['id']: r for r in reviewed}
        for group in grouped['groups']:
            truths = [t for t in case['references'] if any(
                matching.match(by_id[key]['ephemeris'], t) for key in group['member_ids'])]
            group['reference_class'] = group_class(matching.label(t) for t in truths)
            group['matching_references'] = [str(t['toi']) for t in truths]
        references = reference_rows(case['tic'], case['references'], rows, execution_complete, coverage_complete)
        return {'tic': case['tic'], 'partition': case['partition'], 'execution_complete': execution_complete,
                'coverage_complete': coverage_complete, 'input_failures': input_failures,
                'original_method_states': dict(required), 'additional_states': dict(states),
                'measured_hypotheses': len(rows), 'review_hypotheses': len(reviewed),
                'references': references, 'review_groups': grouped['groups'],
                'settings_sha256': digest(root / 'settings.json'), 'snapshot': fingerprints}


def score(plan_path, *, allow_partial=False):
    plan = read(plan_path)
    require(digest(plan['reference_source']) == plan['reference_source_sha256'], 'Scoring catalogue changed.')
    source = read(plan['reference_source'])
    hosts = {str(c.get('host', c)['tic']): c.get('host', c) for c in source['cases']}
    require(len({c['tic'] for c in plan['cases']}) == len(plan['cases']), 'Duplicate scoring target.')
    results = []
    for case in plan['cases']:
        require(case['references'] == hosts[case['tic']]['references'], 'Scoring references differ from their frozen source.')
        results.append(collect(case, allow_partial=allow_partial))
    references = [r for c in results for r in c['references']]
    groups = [g for c in results for g in c['review_groups']]
    return {'scope': plan['scope'], 'scoring_plan_sha256': digest(plan_path),
            'scorer_sha256': digest(__file__), 'matcher_sha256': digest(matching.__file__),
            'policy_version': screening_policy.VERSION, 'cases': results,
            'summary': summary(references, groups),
            'limitations': ['Development targets do not establish independent accuracy.',
                'CP/KP references are positives; FP/FA references are negatives; PC and unmatched groups remain unadjudicated.',
                'Every rate retains its declared denominator. Partial runs are explicitly lower bounds.',
                'Optional masked views with no usable events remain visible; they are not negative measurements.',
                'Flux review is not a calibrated probability or a planet validation.']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--allow-partial', action='store_true')
    args = parser.parse_args()
    result = score(args.plan, allow_partial=args.allow_partial)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    require(not args.output.exists(), 'Choose a new immutable scoring output.')
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    print(json.dumps(result['summary'], indent=2))
