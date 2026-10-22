"""Source-stage identity and bounded outage retries, without private config contents."""
from functools import lru_cache
import hashlib
from importlib.metadata import version, PackageNotFoundError
import json
import os
from pathlib import Path
import time

VERSION = 'source-stage-2'
MAX_AUTOMATIC_RETRIES = 3


@lru_cache(maxsize=64)
def _file_hash(path, size, modified):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(path):
    try:
        stat = Path(path).stat()
        return _file_hash(str(Path(path).resolve()), stat.st_size, stat.st_mtime_ns)
    except OSError:
        return 'unavailable'


def source_configuration():
    inputs = {'version': VERSION}
    for source in sorted(Path(__file__).parent.glob('*.py')):
        inputs[source.name] = fingerprint(source)
    for variable in ('DISCOVERY_TRICERATOPS_CONFIG', 'DISCOVERY_NOVELTY_MANIFEST'):
        path = os.environ.get(variable)
        inputs[variable] = fingerprint(path) if path else 'not-configured'
        if path and variable == 'DISCOVERY_TRICERATOPS_CONFIG':
            try:
                config = json.loads(Path(path).read_text())
                if not isinstance(config,dict): raise ValueError('Validation configuration must be an object')
                for key in ('trilegal_file', 'contrast_curve_file'):
                    if config.get(key): inputs[key] = fingerprint(config[key])
            except (OSError, ValueError, TypeError):
                pass
    for dependency in ('triceratops','numpy','scipy','astropy','lightkurve','batman-package'):
        try: inputs['dependency:'+dependency] = version(dependency)
        except PackageNotFoundError: inputs['dependency:'+dependency] = 'not-installed'
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def source_identity():
    return {'source_stage_version': VERSION, 'source_config_sha256': source_configuration(),
            'source_retry_day': int(time.time() // 86400)}


def source_needs_retry(job, results):
    if job.get('state') == 'failed' or not results:
        return True
    for result in results:
        checks = result.get('source_checks', {})
        if result.get('source_stage_error') or checks.get('status') == 'unavailable': return True
        if checks.get('status') == 'not_requested': continue
        if checks.get('gaia', {}).get('status') != 'checked': return True
        if 'unavailable' in checks.get('gaia_identity', {}).get('reason','').lower(): return True
        for candidate in result.get('candidates', []):
            if candidate.get('validation', {}).get('reason','').startswith('Source-aware model could not complete:'):
                return True
            for sector in candidate.get('source_attribution', {}).get('sectors', []):
                reason = sector.get('reason', '').lower()
                if any(word in reason for word in ('unavailable', 'temporarily', 'archive', 'budget', 'could not')):
                    return True
    return False
