"""Reuse verified native RAVEN model objects within one serial inference process.

Candidate features and predictions remain independent, with the original batch
size and precision. Only model deserialization/initialization is reused.
"""
from pathlib import Path
import inspect

from discovery_raven_inputs import sha

TRAINING_UTILS_SHA256 = 'ef7bfac26b21a55a9183678d3791156219de53ee3f5bf786a35c439a1afb2cc9'


class ModelCache:
    def __init__(self, module, source, assets):
        self.module = module
        self.source = Path(source).resolve()
        self.assets = assets
        self.originals = {name: getattr(module, name) for name in ('load_trained_GP', 'load_trained_XGB')}
        for loader in self.originals.values():
            path = Path(inspect.getsourcefile(loader)).resolve()
            if (path != self.source / 'TrainingSet/utils.py' or sha(path) != TRAINING_UTILS_SHA256):
                raise ValueError('Unrecognized RAVEN model loader')
        self.cache = {}
        self.loads = 0
        self.hits = 0

    def _loader(self, name):
        original = self.originals[name]

        def load(path):
            path = Path(path).resolve()
            if not path.is_relative_to(self.source / 'TrainingSet/Output'):
                raise ValueError('Model outside verified release')
            relative = path.relative_to(self.source).as_posix()
            expected = self.assets.get(relative)
            if expected is None or sha(path) != expected:
                raise ValueError('Model differs from verified release')
            key = (name, relative, expected)
            if key not in self.cache:
                self.cache[key] = original(path)
                self.loads += 1
            else:
                self.hits += 1
            return self.cache[key]

        return load

    def __enter__(self):
        for name in self.originals:
            setattr(self.module, name, self._loader(name))
        return self

    def __exit__(self, *exc):
        for name, original in self.originals.items():
            setattr(self.module, name, original)
        self.cache.clear()

    def summary(self):
        return {'loader_source_sha256': TRAINING_UTILS_SHA256, 'model_loads': self.loads,
                'cache_hits': self.hits, 'scope': 'Serial model reuse; original batch size and precision'}
