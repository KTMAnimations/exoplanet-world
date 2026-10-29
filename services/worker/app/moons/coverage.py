"""Sampling evidence, including expected transits that had no usable data."""
import math
import numpy as np


def sampling(curve, planet=None, events=()):
    observed = curve.get('observed_time', curve['time'])
    time = curve['time']
    metadata = curve['metadata']
    if not len(observed):
        return {'state': 'no-observations', 'bins': [], 'expected': []}
    start, end = float(observed[0]), float(observed[-1])
    edges = np.linspace(start, end+1e-10, min(384, max(1, len(observed)//10))+1)
    total = np.histogram(observed, edges)[0]
    retained = np.histogram(time, edges)[0]
    bins = [[float(left), float(right), int(all_), int(good)]
            for left, right, all_, good in zip(edges[:-1], edges[1:], total, retained)]
    expected = []
    if planet and planet.get('period', 0) > 0:
        from .measurements import transit_duration
        try:
            duration = transit_duration(planet)
        except ValueError:
            duration = float(np.median([e.get('duration_hours', 1.) for e in events]))/24 if events else 1/24
        first = math.ceil((start-planet['epoch'])/planet['period'])
        last = math.floor((end-planet['epoch'])/planet['period'])
        if last-first > 10000:
            raise ValueError('Expected transit inventory exceeds the per-batch limit.')
        by_cycle = {event['cycle']: event for event in events}
        for cycle in range(first, last+1):
            center = planet['epoch']+cycle*planet['period']
            limits = [center-duration/2, center+duration/2]
            all_ = int(np.diff(np.searchsorted(observed, limits))[0])
            good = int(np.diff(np.searchsorted(time, limits))[0])
            event = by_cycle.get(cycle)
            state = event['state'] if event else 'no-observations' if not all_ else 'quality-excluded' if not good else 'not-fitted'
            expected.append({'cycle': cycle, 'time_btjd': float(center), 'state': state,
                             'observed_points': all_, 'usable_points': good})
    return {'state': 'inventoried', 'mission': metadata.get('mission') or 'TESS',
            'sector': int(metadata['sector']), 'quarter': metadata.get('quarter'),
            'start_btjd': start, 'end_btjd': end, 'bins': bins, 'expected': expected,
            'observed_points': len(observed), 'usable_points': len(time),
            'rejected_points': len(observed)-len(time), 'quality_rule': metadata.get('quality'),
            'scope': 'Timestamped archive samples and retained samples. Empty bins are gaps; expected markers are predictions, not measurements.'}
