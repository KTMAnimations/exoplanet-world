"""Browser-only orchestration around the original Discovery search functions."""
import json
import time


def search_assignment(path, emit):
    import numpy as np
    from app.discovery import science
    # The binary arrays were prepared by the server from public TESS products.
    # No server catalogue credentials or private observations are sent here.
    with np.load(path, allow_pickle=False) as saved:
        metadata = json.loads(str(saved['metadata'].item()))
        curves = [{**{name: saved[f'{index}_{name}'].copy() for name in ('time','flux','raw','error','sector')},
                   'metadata': details} for index, details in enumerate(metadata['curves'])]
    traces = []
    original = science._peak
    def tracked(*args, **kwargs):
        peak, samples = original(*args, **kwargs)
        traces.append(peak)
        return peak, samples
    def progress(percent, message):
        emit(json.dumps({'progress': percent, 'message': message}))
    started = time.monotonic()
    science._peak = tracked
    try:
        # The server always performs the independent reference search. It has
        # no influence on the expanded lane's grid, trend or masking, and its
        # client-side results are never submitted. Compute that original lane
        # directly rather than repeating the server's reference work.
        options = {**metadata['options'], 'max_signals': min(3, int(metadata['options'].get('max_signals', 3)))}
        selected, _coverage = science.bounded_combined_curves(curves, options)
        result = science.enhanced_search(selected, metadata['known'], options, progress)
    except Exception:
        # Unsupported supplemental coverage and numerical failures need an
        # authoritative native fallback, never an endlessly reassigned task.
        traces.clear()
        result = {'algorithm': science.VERSION, 'cadences': sum(len(curve['time']) for curve in curves), 'native_required': True}
    finally:
        science._peak = original
    return json.dumps({'trace': traces, 'algorithm': result['algorithm'], 'cadences': result['cadences'],
                       'native_required': result.get('native_required', False),
                       'seconds': time.monotonic()-started}, allow_nan=False)
