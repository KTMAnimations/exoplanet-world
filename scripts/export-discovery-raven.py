#!/usr/bin/env python3
"""Export every measured blind hypothesis for independent native RAVEN assessment.

No labels, vetting verdicts or representative-peak selection enter this adapter.
Each manifest keeps one exact extraction/campaign. Missing measurements, failed
methods and unsupported source products remain in the export ledger.
"""
import argparse
from collections import Counter
import fcntl
import hashlib
import json
import math
from pathlib import Path

from discovery_raven_inputs import save, sha, validate_lightcurves, validate_manifest


def read(path):
    return json.loads(Path(path).read_text())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def measured_variants(record, identity, digest, family='bls'):
    """Retain whole timing fits, including their measured depth when available."""
    result = record['result']
    originals = result.get('candidates', [])
    ranks = [c['rank'] for c in originals]
    require(len(set(ranks)) == len(ranks), 'Duplicate original candidate rank')
    fits = result.get('timing_fits', [])
    require(len({f['original_rank'] for f in fits}) == len(fits)
            and {f['original_rank'] for f in fits} <= set(ranks), 'Invalid fitted candidate identities')
    fits = {f['original_rank']: f['fit'] for f in fits}
    for original in originals:
        provenance = {'method': identity, 'method_sha256': digest, 'rank': original['rank'],
                      'profile': record['profile'], 'extraction': record['extraction'],
                      'sectors': record['sectors'], 'search_family': family}
        variants = [('original', original, None, 'original_search')]
        if original['rank'] in fits:
            fit = fits[original['rank']]
            # A timing-only fit may retain the original measured depth. Never
            # substitute a different candidate's depth or a catalogue value.
            variants.append(('fitted', {**original, **fit}, fit.get('error'),
                             'fit' if 'depth_ppm' in fit else 'original_search'))
        for kind, value, error, depth_source in variants:
            epoch, duration = value.get('epoch_btjd'), value.get('duration_hours')
            candidate = {'id': f'{identity}:{family}:{original["rank"]}:{kind}',
                         'period_days': value.get('period_days'),
                         'epoch_bjd_tdb': 2457000 + epoch if finite(epoch) else None,
                         'duration_days': duration / 24 if finite(duration) else None,
                         'depth_ppm': value.get('depth_ppm'),
                         'provenance': {**provenance, 'variant': kind, 'depth_source': depth_source}}
            yield candidate, error
    if family == 'bls' and 'transit_template_search' in result:
        yield from measured_variants({**record, 'result': result['transit_template_search']},
                                     identity, digest, family='tls')


def build(search, source_manifest, fits_dir, *, terminal_outcome=None):
    search, source_manifest, fits_dir = map(Path, (search, source_manifest, fits_dir))
    if terminal_outcome is None:
        require((search / 'complete.json').exists(),
                'Incomplete search requires an explicit terminal outcome')
        complete = read(search / 'complete.json')
        require(sha(search / 'index.json') == complete['index_sha256']
                and sha(search / 'settings.json') == complete['settings_sha256'], 'Changed completed search')
        return _build(search, source_manifest, fits_dir,
                      {'complete_sha256': sha(search / 'complete.json')})
    terminal_outcome = Path(terminal_outcome)
    require(terminal_outcome.resolve() == (search.parent / 'outcome.json').resolve(),
            'Terminal outcome must belong to this search directory')
    with (search / '.lock').open('r') as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('Search writer is still active') from error
        require(not (search / 'complete.json').exists(),
                'Completed search must not be exported as partial')
        outcome = read(terminal_outcome)
        require(outcome['state'] in ('timeout', 'failed'), 'Partial export requires a terminal timeout or failure')
        settings, index = read(search / 'settings.json'), read(search / 'index.json')
        description = read(source_manifest)
        require(outcome.get('tic') == description['tic'], 'Terminal outcome belongs to another target')
        fingerprints = {path: sha(path) for path in
                        (search / 'settings.json', search / 'index.json', source_manifest, terminal_outcome)}
        for item in description['extractions']:
            folder = Path(item['prepared'])
            fingerprints[folder / 'input-curves.json'] = settings['inputs'][item['name']]['metadata_sha256']
            fingerprints[folder / 'input-curves.npz'] = settings['inputs'][item['name']]['arrays_sha256']
        for identity, entry in index.items():
            fingerprints[search / 'methods' / (identity + '.json')] = entry['sha256']
        result = _build(search, source_manifest, fits_dir,
                        {'complete_sha256': None, 'search_state': 'partial',
                         'terminal_outcome': str(terminal_outcome.resolve()),
                         'terminal_outcome_sha256': fingerprints[terminal_outcome],
                         'terminal_state': outcome['state'], 'published_methods': len(index),
                         'coverage_scope': 'Published methods only. Unfinished searches provide no negative evidence.'})
        require(not (search / 'complete.json').exists()
                and all(sha(path) == value for path, value in fingerprints.items()),
                'Partial search evidence changed during export')
        return result


def _build(search, source_manifest, fits_dir, completion):
    settings, index = read(search / 'settings.json'), read(search / 'index.json')
    manifest = read(source_manifest)
    require(sha(source_manifest) == settings['manifest_sha256'], 'Changed search manifest')
    require(manifest['options']['mask_known'] is False, 'Catalogue-masked search is not blind')
    require(manifest['partition'] == settings['partition'], 'Changed source partition')
    require({x['name'] for x in manifest['extractions']} == set(settings['inputs'])
            and len(manifest['extractions']) == len(settings['inputs']), 'Changed extraction identities')
    products = {}
    for item in manifest['extractions']:
        folder = Path(item['prepared'])
        expected = settings['inputs'][item['name']]
        metadata = read(folder / 'input-curves.json')
        require(sha(folder / 'input-curves.json') == expected['metadata_sha256']
                and sha(folder / 'input-curves.npz') == expected['arrays_sha256'] == metadata['arrays_sha256'],
                'Changed prepared observations')
        require(metadata['tic'] == manifest['tic'] and metadata['partition'] == manifest['partition'],
                'Wrong prepared target or partition')
        by_sector = {}
        for entry in metadata['inputs']:
            sector = entry['metadata']['sector']
            require(finite(sector) and int(sector) == sector and sector > 0
                    and sector not in by_sector, 'Invalid or duplicated input sectors')
            require(entry['sha256'] == entry['metadata']['sha256'], 'Conflicting source FITS hashes')
            by_sector[int(sector)] = entry
        products[item['name']] = by_sector
    source = {'search': str(search.resolve()), **completion,
              'index_sha256': sha(search / 'index.json'), 'settings_sha256': sha(search / 'settings.json'),
              'manifest': str(source_manifest.resolve()), 'manifest_sha256': sha(source_manifest),
              'exporter_sha256': sha(__file__)}
    methods, groups = [], {}
    for identity, entry in index.items():
        path = search / 'methods' / (identity + '.json')
        require(sha(path) == entry['sha256'], 'Changed search method')
        record = read(path)
        sectors = record['sectors']
        require(sectors and all(finite(s) and int(s) == s and s > 0 for s in sectors)
                and len(set(sectors)) == len(sectors), 'Invalid method sectors')
        sectors = sorted(int(s) for s in sectors)
        require(record['extraction'] in products and set(sectors) <= set(products[record['extraction']]),
                'Method lacks original source observations')
        method = {'id': identity, 'sha256': entry['sha256'], 'profile': record['profile'],
                  'extraction': record['extraction'], 'sectors': sectors, 'state': record['state'],
                  'error': record.get('error'), 'hypotheses': []}
        methods.append(method)
        if record['state'] != 'complete':
            continue
        template = record['result'].get('transit_template_search')
        if template is not None:
            method['template_search'] = {k: template.get(k) for k in ('state', 'error', 'reason', 'failed_iteration')}
        inputs = [products[record['extraction']][s] for s in sectors]
        domain = all(i['metadata']['pipeline'] == 'TESS-SPOC' for i in inputs) and max(sectors) <= 55
        group_id = hashlib.sha256(json.dumps([record['extraction'], sectors]).encode()).hexdigest()
        group = groups.setdefault(group_id, {'schema': 1, 'tic': manifest['tic'],
            'proposal_origin': 'blind_search', 'extraction': record['extraction'], 'sectors': sectors,
            'source': source, 'candidates': [], 'unassessable_hypotheses': [], 'lightcurves': [],
            'source_products': [], 'domain': 'supported' if domain else 'unsupported_source_products'})
        if domain and not group['lightcurves']:
            for sector, item in zip(sectors, inputs):
                name = f'hlsp_tess-spoc_tess_phot_{int(manifest["tic"]):016}-s{sector:04}_tess_v1_lc.fits'
                require(item['product']['dataURL'].rsplit('/', 1)[-1] == name,
                        'Unexpected native source product identity')
                group['lightcurves'].append({'path': str((fits_dir / name).resolve()), 'sha256': item['sha256']})
                group['source_products'].append({'sector': sector, 'uri': item['product']['dataURL'],
                                                'sha256': item['sha256']})
        for candidate, fit_error in measured_variants(record, identity, entry['sha256']):
            try:
                if fit_error:
                    raise ValueError(fit_error)
                validation = validate_manifest({'schema': 1, 'tic': manifest['tic'],
                    'proposal_origin': 'blind_search', 'candidates': [candidate]})[0]
            except (ValueError, TypeError) as exc:
                state, reason = 'unassessable_input', str(exc)
                group['unassessable_hypotheses'].append({**candidate, 'state': state, 'reason': reason})
            else:
                state = validation['state'] if domain else 'unsupported_source_products'
                reason = validation['reason'] if domain else 'Requires released-domain TESS-SPOC sectors 1–55'
                group['candidates'].append(candidate)
            method['hypotheses'].append({'id': candidate['id'], 'state': state, 'reason': reason})
    counts = Counter(h['state'] for m in methods for h in m['hypotheses'])
    plan = {'schema': 1, 'tic': manifest['tic'], 'partition': manifest['partition'], 'source': source,
            'scope': __doc__, 'methods': methods, 'hypothesis_counts': dict(counts), 'groups': []}
    return plan, groups


def export(search, source_manifest, fits_dir, output, *, terminal_outcome=None):
    plan, groups = build(search, source_manifest, fits_dir, terminal_outcome=terminal_outcome)
    return publish(plan, groups, output)


def publish(plan, groups, output):
    """Publish an immutable export with explicit native-input readiness."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    ready = []
    for identity, manifest in sorted(groups.items()):
        path = output / 'manifests' / (identity + '.json')
        path.parent.mkdir(exist_ok=True)
        if path.exists():
            require(read(path) == manifest, 'Export inputs or implementation changed')
        else:
            save(path, manifest)
        plan['groups'].append({'id': identity, 'manifest': str(path.resolve()), 'sha256': sha(path),
                               'extraction': manifest['extraction'], 'sectors': manifest['sectors'],
                               'domain': manifest['domain'], 'hypotheses': len(manifest['candidates'])
                                   + len(manifest['unassessable_hypotheses'])})
        missing = [x['path'] for x in manifest['lightcurves'] if not Path(x['path']).exists()]
        state = ('unsupported_source_products' if manifest['domain'] != 'supported' else
                 'no_assessable_inputs' if not manifest['candidates'] else
                 'missing_lightcurves' if missing else 'ready')
        if state == 'ready':
            validate_lightcurves(manifest)
        ready.append({'id': identity, 'state': state, 'missing': missing})
    if (output / 'plan.json').exists():
        require(read(output / 'plan.json') == plan, 'Export plan changed')
    else:
        save(output / 'plan.json', plan)
    readiness = {'plan_sha256': sha(output / 'plan.json'), 'groups': ready}
    save(output / 'readiness.json', readiness)
    return plan, readiness


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--search', required=True, type=Path)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--fits-dir', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--terminal-outcome', type=Path,
                        help='Explicit timeout/failure receipt for this search; export only its verified published methods')
    args = parser.parse_args()
    plan, readiness = export(args.search, args.manifest, args.fits_dir, args.output,
                             terminal_outcome=args.terminal_outcome)
    print(json.dumps({'hypotheses': plan['hypothesis_counts'],
                      'groups': dict(Counter(x['state'] for x in readiness['groups']))}, indent=2))
