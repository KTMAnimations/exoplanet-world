"""Blind local timing fits for search proposals, preserving original hypotheses.

No catalog references choose fits, seeds, masks or bounds in this module.
These conditional fits do not establish planet validation.
"""
import time


def fit_profile(data, candidates, selected_rank=None):
    """Same photometry, masks, bins, exposure model and bounds as v1 refinement."""
    import numpy as np
    from app.discovery.science import bin_series, candidate_mask
    from app.discovery.joint import fit_peak
    fits = []
    for c in candidates:
        if selected_rank is not None and c['rank'] != selected_rank:
            continue
        if c.get('snr') is None or c['snr'] < 4 or c['transits'] < 2:
            continue
        clean = (data[:, 6] > 0) & ~candidate_mask(data[:, 0], candidates, exclude_rank=c['rank'])
        rows, exposures = [], {}
        for sector in np.unique(data[:, 5]):
            m = clean & (data[:, 5] == sector)
            if m.sum() < 50:
                continue
            t, f, e = bin_series(data[m, 0], data[m, 3], data[m, 4])
            rows.append((t, f, e, np.full(len(t), sector)))
            times = data[data[:, 5] == sector, 0]
            exposures[int(sector)] = max(5 / 1440, float(np.median(np.diff(times))))
        if not rows:
            continue
        t, f, e, s = [np.concatenate([r[i] for r in rows]) for i in range(4)]
        order = np.argsort(t)
        t, f, e, s = [a[order] for a in (t, f, e, s)]
        p, d = c['period_days'], c['duration_hours'] / 24
        half = d / max(1, np.ptp(t) / p)
        peak = {'period': p, 'duration': d, 'transit_time': c['epoch_btjd'],
                'depth': max(1e-7, c['depth_ppm'] / 1e6), 'edge': False,
                'period_min': p - half, 'period_max': p + half}
        started = time.monotonic()
        try:
            fit = fit_peak(t, f, e, s, peak, exposures)
        except Exception as error:
            fit = {'error': type(error).__name__ + ': ' + str(error)}
        fits.append({'original_rank': c['rank'], 'original_period': p,
                     'fit': fit, 'seconds': time.monotonic() - started})
    return fits
