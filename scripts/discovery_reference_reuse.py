"""Import complete reference measurements only when their science is unchanged.

The caller still walks its normal campaign order. This supplies cached method
results, not a different search plan or a selection based on expected signals.
"""
from contextlib import ExitStack
from copy import deepcopy
import fcntl
import hashlib
import json
from pathlib import Path


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def require(condition, message):
    if not condition:
        raise ValueError(message)


class ReferenceReuse:
    def __init__(self, records, receipt, fingerprints):
        self.records = records
        self.receipt = receipt
        self.fingerprints = fingerprints

    def verify(self):
        require(all(sha(path) == value for path, value in self.fingerprints.items()),
                'Reference evidence changed during execution')


def load_reference(manifest_path, prior, fitted, manifest, settings, key):
    """Validate a completed native reference and optionally its fitted checks."""
    manifest_path, prior = Path(manifest_path), Path(prior)
    fitted = Path(fitted) if fitted is not None else None
    fingerprints = {}

    def remember(path):
        path = Path(path).resolve()
        value = sha(path)
        fingerprints[str(path)] = value
        return value

    def completed(folder):
        complete = read(folder / 'complete.json')
        remember(folder / 'complete.json')
        require(remember(folder / 'settings.json') == complete['settings_sha256']
                and remember(folder / 'index.json') == complete['index_sha256'],
                'Reference completion evidence changed')
        return read(folder / 'settings.json'), read(folder / 'index.json')

    with ExitStack() as stack:
        for folder in (prior, fitted) if fitted is not None else (prior,):
            lock = stack.enter_context((folder / '.lock').open('r'))
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('Reference source is still being written') from error
        old, index = completed(prior)
        require(remember(manifest_path) == old['manifest_sha256'], 'Reference manifest changed')
        previous = read(manifest_path)
        require(previous['tic'] == manifest['tic'] and previous['partition'] == manifest['partition'],
                'Reference belongs to another target or partition')
        require(all(previous.get(k) == manifest.get(k) for k in
                    ('options', 'star', 'stellar_source', 'profiles', 'reference_sectors')),
                'Reference search or stellar configuration changed')
        require(len(previous['extractions']) == 1
                and previous['extractions'][0]['name'] == previous['reference_extraction'],
                'Reuse requires one original reference extraction')
        old_item = previous['extractions'][0]
        new_items = [x for x in manifest['extractions'] if x['name'] == manifest['reference_extraction']]
        require(len(new_items) == 1, 'Expanded reference is missing or duplicated')
        new_item = new_items[0]
        old_metadata = Path(old_item['prepared']) / 'input-curves.json'
        require(remember(old_metadata) == old['inputs'][old_item['name']]['metadata_sha256'],
                'Reference photon metadata changed')
        old_meta, new_meta = read(old_metadata), read(Path(new_item['prepared']) / 'input-curves.json')
        for item, meta in ((old_item, old_meta), (new_item, new_meta)):
            require(remember(Path(item['prepared']) / 'input-curves.npz') == meta['arrays_sha256']
                    == old['inputs'][old_item['name']]['arrays_sha256'], 'Reference photons changed')
            remember(Path(item['prepared']) / 'input-curves.json')
        columns = ['time_btjd', 'raw_flux', 'corrected_flux', 'flux_error', 'sector']
        require(all(meta.get('columns', columns) == columns for meta in (old_meta, new_meta))
                and {k: v for k, v in old_meta.items() if k != 'columns'}
                == {k: v for k, v in new_meta.items() if k != 'columns'},
                'Reference photon metadata differs')
        require(old['refine'] and old['vet'] and settings['refine'] and settings['vet'] and settings['vet_fits'],
                'Reference reuse requires refined, fully vetted measurements')
        require(not old.get('tls_profiles') and not settings['tls_profiles'],
                'Reference reuse does not cover transit-template searches')
        require(all(settings['source'].get(name) == value for name, value in old['source'].items()),
                'Reference scientific implementation changed')
        require(all(settings['dependencies'].get(name) == value for name, value in old['dependencies'].items())
                and set(settings['dependencies']) - set(old['dependencies']) <= {'transitleastsquares'},
                'Reference numerical dependencies changed')
        require(old['python'] == settings['python'] and old['platform'] == settings['platform'],
                'Reference numerical runtime changed')
        # Full native diagnostics can satisfy a weak-check shortcut run. The
        # reverse would turn skipped checks into fabricated complete evidence.
        require(not old.get('weak_short_circuit'), 'Reference diagnostics were short-circuited')
        fit_config, fit_index = (None, None)
        if fitted is not None:
            fit_config, fit_index = completed(fitted)
            require(fit_config['previous_complete_sha256'] == sha(prior / 'complete.json')
                    and fit_config['previous_index_sha256'] == sha(prior / 'index.json')
                    and fit_config['manifest_sha256'] == old['manifest_sha256']
                    and set(fit_index) == set(index), 'Fitted reference checks belong to another search')
            require(not fit_config.get('weak_short_circuit'), 'Fitted reference diagnostics were short-circuited')
            require(fit_config['new_module_sha256'] == settings['source'].get('services/worker/app/discovery/fitted_vetting.py'),
                    'Reference fitted-vetting implementation changed')
        else:
            require(old.get('vet_fits'), 'Separate fitted reference checks are required')
        records = {}
        for identity, entry in index.items():
            path = prior / 'methods' / (identity + '.json')
            require(remember(path) == entry['sha256'], 'Reference method changed')
            record = read(path)
            require(record['extraction'] == old_item['name'], 'Unexpected reference extraction')
            require(key(record['extraction'], record['group'], record.get('profile')) == identity,
                    'Reference method identity changed')
            recheck = None
            if fitted is not None:
                path = fitted / 'methods' / (identity + '.json')
                require(remember(path) == fit_index[identity]['sha256'], 'Fitted reference method changed')
                recheck = read(path)
                require(recheck['previous_method_sha256'] == entry['sha256'], 'Fitted checks changed their original method')
            if record['state'] not in ('complete', 'not_applicable'):
                continue  # A failed earlier attempt is rerun, not cached as a miss.
            record = deepcopy(record)
            if record['state'] == 'complete' and recheck is not None:
                require(recheck['state'] == 'complete'
                        and recheck['cadence_identity'] == record['result']['cadence_identity'],
                        'Fitted checks have incomplete or changed reference photons')
                record['result']['fitted_flux_vetting'] = deepcopy(recheck['fitted_flux_vetting'])
            require('csv_data' not in record['result'], 'Reference contains unpublished cadence work')
            target = key(new_item['name'], record['group'], record.get('profile'))
            record['extraction'] = new_item['name']
            record['reference_reuse'] = {'original_method': identity, 'method_sha256': entry['sha256'],
                                         'fitted_method_sha256': fit_index[identity]['sha256'] if fitted else None}
            require(target not in records, 'Duplicate reference method')
            records[target] = record
        remember(Path(__file__))
        receipt = {'manifest': str(manifest_path.resolve()), 'results': str(prior.resolve()),
                   'fitted_results': str(fitted.resolve()) if fitted else None,
                   'fingerprints': dict(fingerprints), 'methods': len(records),
                   'scope': 'Original complete reference measurements; unchanged science, runtime and photons. Full diagnostics retained even when later methods permit weak-check short-circuiting.'}
        reuse = ReferenceReuse(records, receipt, fingerprints)
        reuse.verify()
        return reuse
