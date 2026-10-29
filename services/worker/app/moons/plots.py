"""Regenerable display artifacts. Never replace results or run an optimizer."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading

from . import archive
from .store import identity, canonical, RESULT_BYTES

VERSION = 'moons-display-1'


def recover(cache, specification, result, cycle=None):
    import numpy as np
    from .measurements import load_curve, measurement_curves, windows, transit_duration

    measurement = result['measurement']
    if cycle is not None:
        measurement = {**measurement, 'events': [event for event in measurement['events'] if event['cycle'] == cycle]}
        if not measurement['events']:
            raise KeyError(cycle)
    products = specification['configuration']['products']
    item = next(item for item in products if item['input'] in result['inputs'])
    saved = measurement['input']
    if (saved.get('decoder') not in ('moons-tess-input-1', archive.DECODER_VERSION) or
            item['input'] != identity({'decoder':saved['decoder'],'product':item['product']['product_key']})):
        raise ValueError('This run requires an older light-curve decoder.')
    prepared = archive.prepare_product(cache, item['product'])
    if prepared['state'] != 'ready':
        return None
    with cache.open(prepared['key']) as (source, _, _renew):
        curve = load_curve(source)
    if saved.get('decoder')=='moons-tess-input-1':curve['metadata']['legacy_window']=True
    expected = saved.get('raw_sha256') or saved.get('sha256')
    if not expected or curve['metadata'].get('raw_sha256') != expected:
        raise ValueError('The archived light curve no longer matches this run’s saved checksum.')
    companions = specification['configuration'].get('companions', [])
    review = measurement_curves(curve, measurement, companions=companions)
    events = {event['cycle']: event for event in measurement.get('events', [])}
    for plot in review['events']:
        event = events[plot['cycle']]
        # A different window/mask must not be presented as the original fit.
        if plot['original_points'] != event['points']:
            raise ValueError('The recovered transit window differs from the saved measurement.')
        plot['quality'] = event['state']
        plot['flags'] = event.get('flags', [])
    # Sparse windows still have observed photometry, even when no fit exists.
    planet = measurement.get('planet')
    if not review['events'] and planet:
        for window in windows(curve, planet, transit_duration(planet), companions=companions, target_id=measurement['target']):
            if cycle is not None and window['cycle'] != cycle:
                continue
            if len(review['events']) >= 24:
                break
            keep = ~window['overlap']
            time, flux, error = (window[name][keep] for name in ('time', 'flux', 'error'))
            if not len(time):
                continue
            normal = float(np.median(flux))
            labels = np.minimum(159, ((time-time[0])/max(1e-12, np.ptp(time))*160).astype(int))
            points = []
            for label in np.unique(labels):
                mask = labels == label
                weight = 1/error[mask]**2
                weight /= np.sum(weight)
                points.append([float(np.sum(time[mask]*weight)), float(np.sum(flux[mask]*weight)/normal),
                    None, None, float(np.sqrt(np.sum((error[mask]*weight)**2))/normal), int(np.sum(mask))])
            review['events'].append({'cycle': window['cycle'], 'sector': window['sector'], 'held_out': False,
                'has_fit': False, 'has_moon': False, 'center_btjd': window['center'], 'points': points,
                'original_points': len(time), 'reason': events.get(window['cycle'], {}).get('reason', 'No fitted transit.')})
        review.update(available_events=len(events), sampled_events=len(review['events']) < len(events),
                      scope='Observed flux; transit centres use the run’s planet ephemeris.')
    return {'state': 'ready', 'review_curves': review, 'source_sha256': expected,
            'display_version': VERSION}


class Plots:
    """Two concurrent recoveries, no unbounded job queue; shared cache reservations
    fence duplicate work across requests/processes. Artifacts share the input
    cache's byte limit, TTL, integrity checks and eviction policy.
    """
    def __init__(self, store, cache):
        self.store, self.cache = store, cache
        self.lock = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='moons-plots')
        self.jobs = {}

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)

    def request(self, run, cycle=None):
        task = self.store.task(run)
        result = self.store.result(run)
        if task['state'] != 'complete' or not result:
            raise KeyError(run)
        saved = result.get('review_curves', {})
        available = [event for event in saved.get('events', []) if cycle is None or event['cycle'] == cycle]
        if available:
            return {'state': 'ready', 'review_curves': {**saved, 'events': available}}
        if task['stage'] != 'measure' or not result.get('measurement', {}).get('input'):
            return {'state': 'ready', 'review_curves': {'events': [], 'available_events': 0,
                    'scope': result.get('fit', {}).get('reason', 'This run did not produce a light-curve fit.')}}
        if cycle is not None and not any(event['cycle'] == cycle for event in result['measurement']['events']):
            raise KeyError(cycle)
        # Small sectors fit in one bounded artifact, so next/previous reuses it.
        # Larger runs can recover any event beyond the saved 24-event preview.
        events = result['measurement']['events']
        selected = next((event for event in events if event['cycle'] == cycle), None)
        needs_observations = selected is not None and selected.get('midpoint_btjd') is None and any(event.get('midpoint_btjd') is not None for event in events)
        if len(events) <= 24 and not needs_observations:
            cycle = None
        identifier = identity({'display': VERSION, 'run': run, 'result': identity(result), **({'cycle': cycle} if cycle is not None else {})})
        waiting = {'state': 'preparing', 'retry_after': 2}
        with self.lock:
            job = self.jobs.get(identifier)
            if job:
                if not job.done():
                    return waiting
                del self.jobs[identifier]
                job.result()  # Surface errors to this viewer; a retry is explicit.
            for key, future in list(self.jobs.items()):
                if future.done():
                    del self.jobs[key]
            try:
                with self.cache.open(identifier) as (source, _, _renew):
                    return json.load(source)
            except FileNotFoundError:
                pass
            if len(self.jobs) >= 2:
                return waiting
            reservation = self.cache.reserve(identifier, RESULT_BYTES)
            if reservation['state'] != 'download':
                return waiting
            self.jobs[identifier] = self.executor.submit(self._build, reservation, task['specification'], result, cycle)
            return waiting

    def _build(self, reservation, specification, result, cycle=None):
        try:
            artifact = recover(self.cache, specification, result, cycle)
            if artifact is None:
                self.cache.abandon(reservation)
                return
            self.cache.install(reservation, [canonical(artifact, RESULT_BYTES).encode()])
        except BaseException:
            self.cache.abandon(reservation)
            raise
