"""Bounded extended manual search; automatic survey admission remains unchanged.

The wider search is requested explicitly and measured separately from the normal
reference/expanded search. Omitting selected observations to fit
a period grid is forbidden here: resource failures are explicit failed cases.
"""
from .science import enhanced_search

VERSION = 'full-history-research-1'


def search(curves, known, options, progress=lambda *_: None):
    result = enhanced_search(curves, known, {**options, 'max_trial_periods': 2000000}, progress)
    result['algorithm'] = VERSION
    result['qualification'] = 'Opt-in extended search; limited injection/control qualification, not a field false-positive probability or planet validation.'
    return result
