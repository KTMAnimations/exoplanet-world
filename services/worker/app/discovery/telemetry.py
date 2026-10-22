"""Stage-level timing and resource counters stored with each scientific result."""
from contextlib import contextmanager
import resource
import sys
import time


class Timings:
    def __init__(self):
        self.stages = {}

    @contextmanager
    def stage(self, name):
        wall, cpu = time.perf_counter(), time.process_time()
        try:
            yield
        finally:
            row = self.stages.setdefault(name, {'wall_seconds': 0., 'cpu_seconds': 0., 'calls': 0})
            row['wall_seconds'] += time.perf_counter() - wall
            row['cpu_seconds'] += time.process_time() - cpu
            row['calls'] += 1

    def summary(self):
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return {'stages': self.stages, 'process_peak_rss_bytes': int(peak if sys.platform == 'darwin' else peak * 1024)}
