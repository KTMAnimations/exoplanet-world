"""Bounded archive preparation independent of a browser's HTTP timeout."""
from concurrent.futures import ThreadPoolExecutor
import threading

from . import archive
from .store import Conflict


class Inputs:
    def __init__(self, cache):
        self.cache = cache
        self.lock = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='moons-inputs')
        self.jobs = {}

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)

    def request(self, product):
        identifier = archive.normalised_key(product)
        waiting = {'state': 'preparing', 'retry_after': 2}
        with self.lock:
            job = self.jobs.get(identifier)
            if job:
                if not job.done():
                    return waiting
                del self.jobs[identifier]
                try:
                    result = job.result()
                except Conflict as error:
                    # This is a disposable cache reservation, not a task lease.
                    raise archive.ArchiveError('Archive transfer interrupted. Retry shortly.') from error
                if result['state'] == 'ready':
                    return result
                return waiting
            for key, future in list(self.jobs.items()):
                if future.done():
                    del self.jobs[key]
            ready = archive.cached_product(self.cache, identifier)
            if ready:
                return ready
            if len(self.jobs) >= 2:
                return waiting
            self.jobs[identifier] = self.executor.submit(archive.prepare_product, self.cache, product)
            return waiting
