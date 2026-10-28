"""One bounded, restartable search process; never imported into the EXOTIC runner."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import shutil
import sys
import time

from .archive import (ArchiveError, atomic_json, expand_products, host_products, known_signals, tce_signals,
                      prefetch_products, select_manifest_products, select_products, snapshot_host_products,
                      snapshot_star_details, star_details)
from .cadence import write_curve, write_table
from .telemetry import Timings


def inherit_evidence(directory, request):
    """Immutable inputs are shared; mutable result JSON belongs to each stage."""
    from .manager import DiscoveryManager
    parent = DiscoveryManager().directory(request['owner'], request['parent_job'])
    patterns = ('curve-*.csv', 'curve-*.npz', '*.meta.json', 'heldout-*.csv', 'heldout-*.npz',
                '*-source-reference.json', 'source-reference.json', 'prediction-*.json',
                'pixels-*.json', 'pixels-*.fits', 'source-*.json', 'gaia-*.csv', 'validation-*', 'figure-*.png',
                'source/**/*.py', 'search-source/**/*.py', 'followup-source/**/*.py', 'recheck-source/**/*.py',
                'render-source/**/*.py', 'attribution-source/**/*.py', 'investigation-source/**/*.py',
                'investigation.json', 'original-result.json', 'report.txt', 'dossier.json', 'dossier.md',
                'prior-attempts/**/*.json', 'pixel-evidence/**/*')
    for pattern in patterns:
        for source in parent.glob(pattern):
            if not source.is_file():
                continue
            destination = directory / source.relative_to(parent)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.exists():
                if source.name.startswith(('gaia-', 'validation-', 'figure-')):
                    # A source retry may refresh these names with new catalog
                    # bytes or model inputs; never share its writable inode.
                    shutil.copyfile(source, destination)
                else:
                    os.link(source, destination)
    return parent


def evidence_stage(directory, request, progress):
    parent = inherit_evidence(directory, request)
    operation = request['operation']
    timings = Timings()
    errors = {}
    sources = sorted(parent.glob('result-*.json'))
    for index, source in enumerate(sources):
        result = None
        try:
            result = json.loads(source.read_text())
            progress(10 + int(index * 80 / max(1, len(sources))), f"{'Rendering figures' if operation == 'render' else 'Checking transit source'} · TIC {result['tic']}", operation)
            with timings.stage(operation):
                if operation == 'render':
                    from .reports import build_reports
                    build_reports(directory, result, render=True, vet=False)
                    # Joint figure rendering uses saved fit parameters when supported.
                    from .joint import render_joint_figures
                    render_joint_figures(directory, result)
                else:
                    from .pixels import run_source_checks
                    run_source_checks(directory, result)
            result.pop(f'{operation}_stage_error', None)
        except Exception as exc:
            logging.exception('Discovery %s evidence failed for %s', operation, source.name)
            errors[source.stem.removeprefix('result-')] = str(exc)
            if result is None:
                continue
            result[f'{operation}_stage_error'] = {'status': 'unavailable', 'reason': str(exc)}
            if operation == 'source':
                result['previous_source_checks'] = result.get('source_checks', {})
                result['source_checks'] = {'status': 'unavailable', 'reason': str(exc)}
        result.setdefault('stage_telemetry', {})[operation] = timings.summary()
        from .evidence import snapshot_source
        from importlib.metadata import version
        provenance = {'software': {name: version(name) for name in ('astropy', 'lightkurve', 'leo-vetter', 'matplotlib', 'numpy', 'scipy')},
                      'parent_job': request['parent_job'], 'created_at': time.time()}
        snapshot_source(directory, provenance, 'render-source' if operation == 'render' else 'attribution-source')
        result[f'{operation}_provenance'] = provenance
        atomic_json(directory / source.name, result)
    done = len(sources) - len(errors)
    atomic_json(directory / 'target-errors.json', errors)
    atomic_json(directory / 'outcome.json', {'state': 'complete' if done else 'failed',
                'message': f'{done} of {len(sources)} targets {"rendered" if operation == "render" else "source checked"}', 'errors': errors})


def finish_tce_checks(directory, result):
    """Expensive per-star DV queries follow flux screening; never alter vetting."""
    if result.get('options', {}).get('mask_known'):
        return  # Masking requires the catalog before searching.
    if any(c.get('vetting', {}).get('status') != 'concern' for c in result.get('candidates', [])):
        sectors = [int(p['sector']) for p in result['products']]
        signals, check = tce_signals(result['tic'], sectors)
        result['known']['signals'].extend(signals)
    else:
        check = {'source': 'TCE (selected sectors)', 'status': 'not_requested',
                 'url': 'https://archive.stsci.edu/tess/bulk_downloads/bulk_downloads_tce.html',
                 'reason': 'All signals failed flux screening; per-target DV retrieval was deferred.'}
    result['known']['checks'].append(check)
    from .recheck import refresh_matches
    refresh_matches(result, directory)


def main(directory: Path):
    from .science import search
    from .inputs import prepare_curves
    request = json.loads((directory / "job.json").read_text())
    def progress(percent, message, stage="searching"):
        atomic_json(directory / "progress.json", {"progress": percent, "message": message, "stage": stage, "updated_at": time.time()})
    if request.get('browser_proposal') or request.get('browser_submitted_count'):
        from .contribution_science import finish
        finish(directory, request, progress)
        return
    if request.get('operation') == 'investigate':
        from .investigation_science import run
        run(directory, request, progress)
        return
    if request.get('operation') in {'render', 'source'}:
        evidence_stage(directory, request, progress)
        return
    if request.get('operation') == 'recheck':
        from .recheck import run
        run(directory, request, progress)
        return
    if request.get("operation") == "followup":
        from .background_followup import run
        run(directory, request, progress)
        return
    if request.get("operation") == "pixels":
        from .pixels import pixel_review
        target, rank, sector = request["pixel_request"]
        progress(10, f"Requesting sector {sector} pixels from TESScut")
        try:
            result = json.loads((directory / f"result-{target}.json").read_text())
            review = pixel_review(result, rank, sector)
            atomic_json(directory / f"pixels-{target}-{rank}-{sector}.json", review)
            atomic_json(directory / "outcome.json", {"state": "complete", "message": "Pixel review ready"})
        except ArchiveError as exc:
            atomic_json(directory / "outcome.json", {"state": "complete", "message": "Search complete", "pixel_error": str(exc)})
        return
    errors = {}
    targets = request["targets"]
    metadata = request.get('archive_metadata')
    stars = {}
    if isinstance(metadata, dict):
        stars = {target: star for target in targets
                 if (star := snapshot_star_details(metadata.get(target), target, request['source'])) is not None}
    try:
        missing_stars = [target for target in targets if target not in stars]
        if missing_stars:
            stars.update(star_details(missing_stars))
    except ArchiveError:
        pass
    for index, target in enumerate(targets):
        if (directory / f"result-{target}.json").exists():
            continue  # Resume only unfinished targets after a deployment/restart.
        def update(percent, message, stage="searching"):
            progress(int((index * 100 + percent) / len(targets)), f"TIC {target} · {message}", stage)
        try:
            timings = Timings()
            update(2, "Finding public light curves", "finding")
            with timings.stage('products'):
                selection_sectors = ([int(p['sequence_number']) for p in request.get('products', [])]
                                     if request.get('cache_rebuild_of') and request.get('products') else request['sectors'])
                products = (select_manifest_products(request['products'], target, selection_sectors, request['source'])
                            if request.get('products') else select_products(target, request["sectors"], request["source"]))
                coverage = {'requested_sectors': request['sectors'], 'expanded': False}
                if (request.get('survey') or request.get('combined_search') or request.get('extended_search')) and not request.get('cache_rebuild_of'):
                    try:
                        metadata = request.get('archive_metadata')
                        snapshot = metadata.get(target) if isinstance(metadata, dict) else None
                        available = snapshot_host_products(snapshot, target, request['source'])
                        if available is None:
                            available = host_products(target, request['source'])
                        else:
                            coverage['server_snapshot'] = snapshot
                        products, expansion = (expand_products(products, available, extended=True)
                                               if request.get('extended_search') else expand_products(products, available))
                        coverage.update(expansion)
                    except ArchiveError as exc:
                        coverage['expansion_error'] = str(exc)
            star = stars.get(target, {}) or {"ra": products[0].get("s_ra"), "dec": products[0].get("s_dec")}
            with timings.stage('download'):
                downloaded_paths = prefetch_products(products)
            with timings.stage('prepare'):
                def preparing(offset, product):
                    update(5 + int(15 * offset / len(products)), f"Preparing sector {product['sequence_number']} · {product['provenance_name']}", "downloading")
                curves, unavailable = prepare_curves(downloaded_paths, products, target, request['sectors'], preparing)
                if unavailable:
                    coverage['unavailable_products'] = unavailable
            update(23, "Checking TOIs, community candidates and confirmed planets", "catalogs")
            with timings.stage('catalogs'):
                known = known_signals(target, [int(p['sequence_number']) for p in products] if request['mask_known'] else None)
            update(33, "Preparing light curve")
            from .bls_metal import diagnostics as bls_gpu_diagnostics
            bls_gpu_diagnostics(reset=True)
            with timings.stage('search'):
                result = search(curves, known, {**request, 'star': star, 'reference_sectors': request['sectors']}, update)
            rows = result.pop("csv_data")
            with timings.stage('storage'):
                result['cadence_evidence'] = write_curve(directory, target, result['columns'], rows, {'products': [c['metadata'] for c in curves]})
                for lane, values in result.pop('lane_data', {}).items():
                    if lane not in {'baseline', 'enhanced'}:
                        raise ValueError('Unsupported scientific analysis lane.')
                    saved = write_table(directory / f'curve-{target}-{lane}.npz', values['columns'], values['rows'], {'analysis_lane': lane})
                    result.setdefault('analysis_lanes', {}).setdefault(lane, {})['cadence_evidence'] = saved
            result.update(tic=target, star=star, known=known, products=[c["metadata"] for c in curves], created_at=time.time(), options={k: request[k] for k in ("period_min", "period_max", "trend_days", "mask_known", "source", "sectors")})
            if request.get('extended_search'):
                result['options']['extended_search'] = True
            result['initial_coverage'] = {'archive_selection': coverage, **(result.get('initial_coverage') or {})}
            result['selected_products'] = products
            update(90, "Running LEO-Vetter flux tests", "vetting")
            from .reports import build_reports
            try:
                with timings.stage('vetting'):
                    build_reports(directory, result, render=False)
            except Exception:
                logging.exception("Scientific report generation failed for %s", target)
                result["report_error"] = "Scientific reports could not be completed. The light curve and search evidence are saved."
            with timings.stage('tce_catalogs'):
                finish_tce_checks(directory, result)
            if request.get('survey') and request.get('shared'):
                from .covariance.pipeline import apply as apply_covariance_review
                with timings.stage('covariance_review'):
                    apply_covariance_review(result, curves, request)
            result['followup'] = {'status': 'pending', 'reason': 'Additional-sector and source checks are scheduled separately.'}
            result['telemetry'] = timings.summary()
            result['telemetry']['bls_gpu'] = bls_gpu_diagnostics()
            atomic_json(directory / f"result-{target}.json", result)
        except (ArchiveError, ValueError) as exc:
            errors[target] = str(exc)
        except Exception:
            logging.exception("Discovery target %s failed", target)
            errors[target] = "This target could not be processed. Retry or contact support with the search ID."
        atomic_json(directory / "target-errors.json", errors)
    done = len(list(directory.glob("result-*.json")))
    atomic_json(directory / "outcome.json", {"state": "complete" if done else "failed", "message": f"{done} of {len(targets)} targets screened", "errors": errors})


if __name__ == "__main__":
    # Set by parent before imports, as BLAS reads thread limits at import time.
    if hasattr(os, "nice"):
        os.nice(10)
    if sys.platform == "linux":
        import resource
        from .limits import FILE_BYTES
        resource.setrlimit(resource.RLIMIT_AS, (3 * 1024**3, 3 * 1024**3))
        resource.setrlimit(resource.RLIMIT_CPU, (900, 920))
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_BYTES, FILE_BYTES))
    main(Path(sys.argv[1]))
