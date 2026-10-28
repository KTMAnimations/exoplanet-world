"""Cumulative, evidence-linked handoff for a single investigated signal.

Attempts stay immutable. Earlier checks never override the current scientific
assessment, and alternative periods never acquire invented probabilities.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID

SCHEMA = 1


def build(request, result, candidate, report, previous=None):
    from .compression import stored_bytes, stored_exists
    identity = {'tic': result['tic'], 'rank': candidate['rank'],
                'investigation_id': request.get('investigation_id'),
                'source_sha256': request.get('source_hash')}
    history, visited = [], set()
    while previous is not None and str(previous) not in visited and len(visited) < 256:
        visited.add(str(previous))
        if not stored_exists(previous, 'investigation.json'):
            break
        raw = stored_bytes(previous, 'investigation.json')
        old = json.loads(raw)
        # Reuse is scoped by the manager; independently check the candidate here.
        if (str(old.get('tic')) == str(result['tic']) and old.get('rank') == candidate['rank']
                and old.get('source_sha256') == request.get('source_hash')):
            if stored_exists(previous, 'dossier.json'):
                prior = json.loads(stored_bytes(previous, 'dossier.json'))
                if prior.get('schema') == SCHEMA and prior.get('identity') == identity:
                    history.extend(prior.get('prior_attempts', []))
            entry = {'job_id': Path(previous).name, 'report_sha256': hashlib.sha256(raw).hexdigest(),
                     'created_at': old.get('created_at'), 'method_version': old.get('method_version'),
                     'science_state': old.get('science_state')}
            if not any(h.get('report_sha256') == entry['report_sha256'] for h in history):
                history.append(entry)
            # Job records stay loose, outside the scientific-artifact allowlist.
            try:
                previous_job = json.loads((Path(previous) / 'job.json').read_text())
            except (OSError, ValueError):
                break
            try:
                reuse = str(UUID(previous_job['reuse_job']))
            except (ValueError, TypeError, KeyError, AttributeError):
                break
            previous = Path(previous).parent / reuse
        else:
            break
    history = list({h['report_sha256']: h for h in history}.values())
    history.sort(key=lambda h: h.get('created_at') or 0)
    joint = next((s for s in (result.get('followup', {}).get('joint') or {}).get('signals', [])
                  if s.get('rank') == candidate['rank']), None)
    checks = report.get('checks', [])
    gaps = [dict(row) for row in checks if row.get('status') not in {'clear', 'available', 'none'}]
    # Keep independent tasks visible when one provider is unavailable. No gap
    # is declared resolved merely because another test or an earlier attempt passed.
    tasks = []
    for gap in gaps:
        key = gap.get('key')
        action = ('restore_catalog_access' if gap.get('status') == 'unavailable' and key == 'catalog'
                  else 'resolve_transit_source' if key in {'pixels', 'nearby'}
                  else 'resolve_period_hypotheses' if key in {'timing', 'ephemeris'}
                  else 'adjudicate_flux_evidence' if key == 'flux'
                  else 'resolve_evidence_gap')
        tasks.append({'action': action, 'check': key, 'status': gap.get('status'),
                      'question': gap.get('finding'), 'automatic_retry': gap.get('status') == 'unavailable'})
    if not report.get('novelty_verified'):
        tasks.append({'action': 'verify_novelty', 'automatic_retry': False,
                      'question': 'Check coordinates, periods, epochs and competing aliases against publications and current catalogs.'})
    if not report.get('planet_validated'):
        tasks.append({'action': 'scientific_validation', 'automatic_retry': False,
                      'question': 'Assess target and neighboring-star false-positive scenarios with verified stellar, aperture, population and imaging inputs; obtain observations for remaining degeneracies.'})
    coverage = result.get('initial_coverage') or {}
    photons = [{k: p[k] for k in ('sector', 'pipeline', 'uri', 'sha256', 'cadence_seconds', 'aperture_pixels') if k in p}
               for p in result.get('products', [])]
    fields = ('period_days', 'epoch_btjd', 'epoch_bjd_tdb', 'duration_hours', 'depth_ppm', 'depth_error_ppm',
              'snr', 'transits', 'analysis_lane', 'events', 'sectors', 'physical_fit', 'matches', 'vetting')
    return {'schema': SCHEMA, 'identity': identity, 'created_at': report.get('created_at'),
            'science_state': report.get('science_state'), 'state': report.get('state'),
            'novelty_verified': bool(report.get('novelty_verified')), 'planet_validated': bool(report.get('planet_validated')),
            'signal': {k: candidate[k] for k in fields if k in candidate},
            'stellar_inputs': result.get('star', {}),
            'joint_period_assessment': joint, 'input_photometry': photons,
            'coverage': coverage, 'checks': checks, 'unresolved_questions': tasks,
            'observing_opportunities': report.get('followup_plan'), 'validation': report.get('validation'),
            'prior_attempts': history,
            'interpretation': 'Current evidence and unresolved questions for scientific review. Reprocessing and alternate extractions of the same photons are not independent observations; prior reports do not override current gaps.'}


def write(directory, request, result, candidate, report, previous=None):
    from .archive import atomic_json
    from .reports import json_numbers
    directory = Path(directory)
    dossier = json_numbers(build(request, result, candidate, report, previous))
    evidence = {}
    if previous is not None:
        from .compression import stored_bytes
        for attempt in dossier['prior_attempts']:
            try:
                job_id = str(UUID(attempt['job_id']))
                content = stored_bytes(Path(previous).parent / job_id, 'investigation.json')
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                attempt['report_available'] = False
                continue
            if hashlib.sha256(content).hexdigest() != attempt['report_sha256']:
                raise ValueError('Prior investigation report changed during dossier assembly.')
            name = f'prior-attempts/{job_id}/investigation.json'
            path = directory / name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            attempt.update(report_available=True, report_file=name)
            evidence[name] = attempt['report_sha256']
    for name in ('investigation.json', f"result-{result['tic']}.json", 'source-check.json',
                 'archive-checks.json', 'validation-input.json'):
        path = directory / name
        if path.is_file():
            evidence[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    dossier['evidence_sha256'] = evidence
    atomic_json(directory / 'dossier.json', dossier)
    lines = [f"# TIC {result['tic']} — signal {candidate['rank']}", '',
             report.get('issue', 'Scientific review required.'), '',
             '## Questions to resolve', '']
    lines.extend(f"- {task['question']}" for task in dossier['unresolved_questions'])
    photons = dossier['input_photometry']
    lines += ['', '## Evidence', '',
              f"{len(photons)} selected sector products; "
              f"{len({p.get('sector') for p in photons})} distinct sectors. "
              'Source identification and independent observations are assessed separately.', '',
              'Period alternatives, event measurements, observing opportunities, original-input hashes and prior attempts are retained in `dossier.json`.', '',
              dossier['interpretation'], '']
    available = [h for h in dossier['prior_attempts'] if h.get('report_available')]
    if available:
        lines += ['## Prior attempts', '']
        lines.extend(f"- [{h.get('method_version') or 'Earlier report'} — {h['job_id']}]({h['report_file']})" for h in available)
        lines.append('')
    (directory / 'dossier.md').write_text('\n'.join(lines))
    return dossier


def ensure(directory):
    """Make an old completed investigation exportable without rerunning science.

    Partial/legacy reports without their numerical result remain exportable as
    before. This path performs no catalog, image or validation requests.
    """
    from .archive import tic_id
    directory = Path(directory)
    if (directory / 'dossier.json').is_file() and (directory / 'dossier.md').is_file():
        return
    try:
        report = json.loads((directory / 'investigation.json').read_text())
        tic = tic_id(report['tic'])
        result = json.loads((directory / f'result-{tic}.json').read_text())
        candidate = next(c for c in result['candidates'] if c['rank'] == report['rank'])
        request = json.loads((directory / 'job.json').read_text()) if (directory / 'job.json').is_file() else {}
        if str(result.get('tic')) != tic or not report.get('source_sha256'):
            return
        request = {**request, 'source_hash': report['source_sha256']}
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        return
    try:
        previous = directory.parent / str(UUID(request['reuse_job']))
    except (ValueError, TypeError, KeyError, AttributeError):
        previous = None
    write(directory, request, result, candidate, report, previous)
