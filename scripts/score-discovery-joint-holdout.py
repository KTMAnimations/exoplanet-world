#!/usr/bin/env python3
"""Score the fixed joint review experiment with its complete coverage ledger.

Reference labels join only after decisions. Missing searches, unassessable fits,
unsupported models and unfinished posteriors remain explicit. This reports
counts, not a population precision estimate from unadjudicated alerts.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import importlib.util
import json
from pathlib import Path
import sys


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(value, message):
    if not value:
        raise ValueError(message)


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def reference_label(truth):
    disposition = truth.get('tfopwg_disp')
    return ('positive' if disposition in ('CP', 'KP') else
            'negative' if disposition in ('FP', 'FA', 'EB') else 'unadjudicated')


def frozen_flux_contract(vetting, monitoring):
    """Express existing two-event monitoring as incomplete evidence.

    The frozen review rule omitted the producer's `needs_data` spelling from
    its accepted inputs. Use its already-supported `not_evaluated` state only
    after validating the producer's original two-intact-event rule. Never turn
    this into a full clear or drop other concerns. Original artifacts stay intact.
    """
    checks, mapped = [], 0
    for check in vetting.get('checks', []):
        if check.get('status') == 'needs_data':
            require(check.get('test') == 'invalid_transits'
                    and check.get('policy') == monitoring.POLICY
                    and check.get('leo_status') == 'concern'
                    and monitoring.two_intact_transits(vetting), 'Invalid two-transit monitoring state')
            check = {**check, 'status': 'not_evaluated'}
            mapped += 1
        checks.append(check)
    return ({**vetting, 'checks': checks} if mapped else vetting), mapped


def hypothesis_vetting(record, candidate):
    """Bind flux checks to the exact exported original or fitted ephemeris."""
    provenance = candidate['provenance']
    require(provenance['search_family'] == 'bls', 'Unfrozen search family')
    result = record['result']
    rank = provenance['rank']
    original, = [c for c in result['candidates'] if c['rank'] == rank]
    variant = provenance['variant']
    if variant == 'original':
        measured, vetting = original, original.get('vetting', {})
    elif variant == 'fitted':
        fit, = [f['fit'] for f in result['timing_fits'] if f['original_rank'] == rank]
        measured = {**original, **fit}
        checks = [f for f in result.get('fitted_flux_vetting', []) if f['original_rank'] == rank]
        require(len(checks) <= 1, 'Duplicate fitted assessment')
        vetting = {}
        if checks and checks[0]['state'] == 'evaluated':
            require(checks[0]['fitted_ephemeris'] == {k: measured[k] for k in
                    ('period_days', 'epoch_btjd', 'duration_hours')}, 'Flux checks belong to another fit')
            vetting = checks[0]['vetting']
    else:
        raise ValueError('Unknown measured variant')
    expected = {'period_days': measured['period_days'],
                'epoch_bjd_tdb': measured['epoch_btjd'] + 2457000,
                'duration_days': measured['duration_hours'] / 24,
                'depth_ppm': measured['depth_ppm']}
    require(all(candidate[k] == v for k, v in expected.items()), 'Exported measurement changed')
    return vetting


def reference_summary(truth, rows, coverage, complete_search, match):
    matched = [r for r in rows if match(r['ephemeris'], truth)]
    aliases = [r for r in rows if not match(r['ephemeris'], truth) and any(
        match({**r['ephemeris'], 'period_days': r['ephemeris']['period_days'] / ratio}, truth)
        for ratio in (.5, 2.))]
    high = any(r['decision']['priority'] == 'high' for r in matched)
    review = any(r['decision']['review_alert'] for r in matched)
    unresolved = not review and (not complete_search or not matched or
                 any(r['decision']['priority'] == 'unresolved' for r in matched))
    if not matched and complete_search:
        unresolved = coverage['state'] != 'eligible'
    return {'toi': str(truth['toi']), 'label': reference_label(truth), 'coverage': coverage,
            'detected': bool(matched), 'high_priority': high, 'review_alert': review,
            'unresolved': unresolved, 'matching_hypotheses': len(matched),
            'alias_hypotheses': len(aliases),
            'alias_review_alert': any(r['decision']['review_alert'] for r in aliases),
            'alias_high_priority': any(r['decision']['priority'] == 'high' for r in aliases),
            'assessment_states': dict(Counter(r['decision']['model_state'] for r in matched))}


def score(root):
    import numpy as np
    root = root.resolve()
    frozen = read(root / 'freeze.json')
    require(sha(root / 'freeze.json') == (root / 'freeze.sha256').read_text().strip(), 'Changed policy freeze')
    require(sha(root / 'cohort.json') == frozen['cohort_sha256'], 'Changed held-out cohort')
    source = root / 'source'
    require(all(sha(source / k) == v for k, v in frozen['source_hashes'].items()), 'Frozen implementation changed')
    sys.path[:0] = [str(source / 'scripts'), str(source / 'services/worker')]
    policy = module('frozen_screening_policy', source / 'services/worker/app/discovery/screening_policy.py')
    monitoring = module('frozen_monitoring_policy', source / 'services/worker/app/discovery/vetting_policy.py')
    matcher = module('frozen_joint_matcher', source / 'scripts/score-discovery-expanded-evaluation.py')
    exporter = module('frozen_joint_exporter', source / 'scripts/export-discovery-raven.py')
    require(policy.VERSION == frozen['policy']['version'] and policy.MODEL_THRESHOLD == frozen['policy']['model_threshold'],
            'Policy differs from the predeclared decision rule')
    cohort = read(root / 'cohort.json')
    hosts = {h['tic']: h for h in cohort['hosts']}
    batch = read(root / 'batch-1-protocol.json')
    require(batch['freeze_sha256'] == sha(root / 'freeze.json'), 'Batch belongs to another freeze')
    native = root / 'native-batch-1'
    native_protocol = read(native / 'protocol.json')
    require(native_protocol['freeze_sha256'] == sha(root / 'freeze.json')
            and native_protocol['search_protocol_sha256'] == sha(root / 'batch-1-protocol.json'), 'Wrong native protocol')
    cases, totals = [], defaultdict(Counter)
    for job in batch['jobs']:
        tic = job['tic']; folder = root / 'cases' / tic; out = native / 'cases' / tic
        case = {'tic': tic, 'execution_state': 'pending', 'references': [], 'hypotheses': []}
        rows, times, complete_search = [], {}, False
        if (folder / 'outcome.json').exists():
            terminal = read(folder / 'outcome.json')
            require(terminal['protocol_sha256'] == sha(root / 'batch-1-protocol.json'), 'Wrong search outcome')
            case.update(execution_state=terminal['state'], search_stage=terminal.get('stage'))
        if (out / 'export/plan.json').exists():
            plan = read(out / 'export/plan.json'); search = folder / 'results'
            settings = read(search / 'settings.json')
            expected_source = {k: v for k, v in frozen['source_hashes'].items()
                               if k.startswith('services/worker/app/')}
            require(settings['source'] == expected_source
                    and settings['script_sha256'] == frozen['source_hashes']['scripts/run-discovery-pipeline.py']
                    and settings['partition'] == 'sealed-test'
                    and settings['refine'] and settings['vet'] and settings['vet_fits']
                    and settings['weak_short_circuit'] and settings['tls_profiles'] == []
                    and settings.get('execution_order', 'individual-first') == frozen['search']['execution_order'],
                    'Search differs from frozen source or processing settings')
            # The exporter verifies complete or terminal/quiescent source
            # evidence, every method, the manifest and its exact input arrays.
            expected, groups = exporter.build(search, folder / 'prepared/search-manifest.json', native / 'lightcurves',
                terminal_outcome=folder / 'outcome.json' if not (search / 'complete.json').exists() else None)
            require({k: v for k, v in plan.items() if k != 'groups'} ==
                    {k: v for k, v in expected.items() if k != 'groups'}, 'Export ledger changed')
            require({g['id'] for g in plan['groups']} == set(groups), 'Export lost a campaign')
            records = {}
            for m in plan['methods']:
                path = search / 'methods' / (m['id'] + '.json')
                require(sha(path) == m['sha256'], 'Changed source method')
                records[m['id']] = read(path)
            manifest = read(folder / 'prepared/search-manifest.json')
            require(read(search / 'plan.json')['profiles'] == frozen['search']['profiles'],
                    'Search profiles differ from the frozen experiment')
            require(manifest['partition'] == 'sealed-test' and manifest['options'] ==
                    {k: frozen['search'][k] for k in ('period_min', 'period_max', 'trend_days', 'mask_known')},
                    'Search options differ from the frozen experiment')
            for item in manifest['extractions']:
                with np.load(Path(item['prepared']) / 'input-curves.npz', allow_pickle=False) as z:
                    times[item['name']] = z['rows'][:, 0]
            complete_search = ((search / 'complete.json').exists()
                and all(m['state'] in ('complete', 'not_applicable') for m in plan['methods'])
                and not any(x.get('input_failures') for x in manifest.get('input_coverage', {}).get('extractions', [])))
            case['complete_search'] = complete_search
            assessed, selected = {}, set()
            if (out / 'selection.json').exists():
                selection = read(out / 'selection.json')
                require(selection['export_plan_sha256'] == sha(out / 'export/plan.json'), 'Changed representative inputs')
                selected = {g['anchor_id'] for g in selection['groups']}
            for mp in sorted((out / 'manifests').glob('*.json')):
                m = read(mp); require(m['anchor_selection_sha256'] == sha(out / 'selection.json'), 'Changed native selection')
                op = out / 'assessments' / mp.stem / 'outcome.json'
                if not op.exists(): continue  # Never consume a live intermediate posterior.
                outcome = read(op)
                require(outcome['protocol_sha256'] == sha(native / 'protocol.json')
                        and outcome['manifest_sha256'] == sha(mp), 'Changed native result lineage')
                ids = {c['id'] for c in m['candidates']}
                if outcome['state'] == 'unsupported':
                    proof = out / 'domain' / (mp.stem + '.json')
                    require(sha(proof) == outcome['domain_proof_sha256'], 'Changed unsupported-input proof')
                    p = read(proof)
                    require(p['manifest_sha256'] == sha(mp) and p['validator_sha256'] == sha(source / 'scripts/discovery_raven_inputs.py'),
                            'Unsupported-input proof belongs to another validator or input')
                    from discovery_raven_inputs import validate_manifest
                    require(p['candidates'] == validate_manifest(m), 'Incorrect domain-only classification')
                    values = p['candidates']
                elif 'status_sha256' in outcome:
                    result = op.parent / 'results'; status = result / 'status.json'
                    require(sha(status) == outcome['status_sha256'], 'Changed native posterior status')
                    s = read(status); settings = read(result / 'settings.json')
                    require(s['settings_sha256'] == sha(result / 'settings.json') and settings['manifest_sha256'] == sha(mp),
                            'Changed native input settings')
                    require(settings['release_revision'] == frozen['classifier']['release']
                            and settings['proposal_origin'] == 'blind_search'
                            and settings['proposal_processing'] == 'independent'
                            and settings['seed'] == 0 and settings['mask_multi'] is False
                            and settings['skip_per_correction'] is True
                            and settings['classifiers'] == ['GP', 'XGB'], 'Unfrozen model processing')
                    require(all(sha(source / 'scripts' / k) == v for k, v in settings['runner'].items()),
                            'Native runner differs from frozen source')
                    release_files = {}
                    for receipt in [*[Path(v['path']) for v in frozen['model_assets'].values()], out / 'prf-receipt.json']:
                        r = read(receipt)
                        require(r['revision'] == frozen['classifier']['release'], 'Wrong model release receipt')
                        for v in r['files']:
                            require(v['path'] not in release_files or release_files[v['path']] == v['sha256'],
                                    'Conflicting release-file identities')
                            release_files[v['path']] = v['sha256']
                    require(settings['release_files'] == release_files, 'Model files differ from declared release')
                    values = s['candidates']
                else:
                    values = [{'id': identity, 'state': 'incomplete'} for identity in ids]
                require({v['id'] for v in values} == ids and not ids & set(assessed), 'Lost or duplicated native candidate')
                assessed.update({v['id']: v for v in values})
            for entry in plan['groups']:
                require(sha(entry['manifest']) == entry['sha256'] and read(entry['manifest']) == groups[entry['id']], 'Changed exported group')
                group = groups[entry['id']]
                for candidate in group['candidates']:
                    identity = candidate['id']; record = records[candidate['provenance']['method']]
                    vetting = hypothesis_vetting(record, candidate)
                    policy_vetting, mapped = frozen_flux_contract(vetting, monitoring)
                    assessment = assessed.get(identity, {'state': 'unsupported' if group['domain'] != 'supported' else 'pending'})
                    decision = policy.decide(policy_vetting, {'state': assessment['state'], 'result': assessment.get('result')})
                    rows.append({'id': identity, 'ephemeris': {'period_days': candidate['period_days'],
                        'epoch_btjd': candidate['epoch_bjd_tdb'] - 2457000}, 'decision': decision,
                        'selected_native_anchor': identity in selected, 'model_reason': assessment.get('reason'),
                        'source_domain': group['domain'], 'two_transit_incomplete_checks_mapped': mapped})
            case.update(hypotheses=rows, hypothesis_counts=plan['hypothesis_counts'],
                        hypothesis_decision_counts=dict(Counter(r['decision']['priority'] for r in rows)),
                        native_assessment_counts=dict(Counter(v['state'] for v in assessed.values())),
                        unassessable_measurements=sum(len(g['unassessable_hypotheses']) for g in groups.values()))
        # Reference labels and timings only enter after every blind decision.
        for truth in hosts[tic]['references']:
            per_source = {name: matcher.eligibility(t, truth) for name, t in times.items()}
            coverage = max(per_source.values(), key=lambda c: c.get('observed_events') or -1) if per_source else {'state': 'input_unavailable', 'observed_events': None}
            r = reference_summary(truth, rows, coverage, complete_search, matcher.match)
            r['coverage_by_extraction'] = per_source
            case['references'].append(r)
            c = totals[r['label']]; c['declared_references'] += 1
            for key in ('detected', 'high_priority', 'review_alert', 'unresolved',
                        'alias_review_alert', 'alias_high_priority'): c[key] += r[key]
            c['eligible_inputs'] += coverage['state'] == 'eligible'
        for row in rows:
            row['evaluation_references'] = [str(t['toi']) for t in hosts[tic]['references'] if matcher.match(row['ephemeris'], t)]
        cases.append(case)
    return {'freeze_sha256': sha(root / 'freeze.json'), 'scorer_sha256': sha(__file__),
            'declared_holdout_hosts': len(hosts), 'batch_hosts': len(cases), 'hosts_outside_this_batch': len(hosts)-len(cases),
            'reference_counts': {k: dict(v) for k, v in totals.items()}, 'cases': cases,
            'execution_amendment': frozen.get('execution_amendment'),
            'flux_contract_compatibility': 'Existing validated two-transit needs_data checks are expressed as not_evaluated for the frozen review rule. Both mean incomplete evidence; all original artifacts and thresholds are unchanged.',
            'scope': 'Frozen-policy host holdout, first declared batch. A partial batch is not full-cohort accuracy. Detected/review-retained counts keep all declared references in the denominator; missing inputs and unfinished searches remain explicit. Unadjudicated alerts are not certified false positives. Public pretrained-model raw-target membership remains unverified.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    value = score(args.root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    print(json.dumps({k: v for k, v in value.items() if k != 'cases'}, indent=2))
