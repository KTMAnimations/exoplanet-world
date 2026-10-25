"""Exact GLS interval scores from a qualified celerite factorization.

This research implementation reads version-dependent celerite buffers. Qualify
it against public ``apply_inverse`` calls for every fitted covariance before
using its scores. It is not imported by the application or local helper.

Let A = C**-1. Its off-diagonal terms admit a state recurrence with transition
F, input g and output v. A constant-one interval composes as (T, g, v, w):

    h_next = T h + g; energy = w + 2 h.T v

For consecutive ranges a, b, compose T = Tb Ta, g = Tb ga + gb,
v = va + Ta.T vb, w = wa + wb + 2 ga.T vb. Zero-input ranges propagate
only T. An ordered segment tree therefore evaluates periodic unions including
all cross-event terms, using linear rather than quadratic storage in cadences.
The fitted constant nuisance is projected out of both data and templates.
"""

import time

import numpy as np
from numba import njit


@njit(cache=True)
def generators(t, c, u, w, d):
    n, rank = u.shape
    transitions = np.empty((n, rank, rank))
    inputs = np.empty((n, rank))
    outputs = np.empty((n, rank))
    diagonal = np.empty(n)
    information = np.zeros((rank, rank))
    identity = np.eye(rank)
    for i in range(n - 1, -1, -1):
        propagation = np.exp(-c * (t[i + 1] - t[i])) if i + 1 < n else np.ones(rank)
        scaled = propagation[:, None] * information * propagation[None, :]
        b = scaled @ w[i]
        di = 1 / d[i] + w[i] @ b
        diagonal[i] = di
        outputs[i] = b - u[i] * di
        information = (
            scaled - np.outer(u[i], b) - np.outer(b, u[i]) + di * np.outer(u[i], u[i])
        )
        transitions[i] = propagation[:, None] * (identity - np.outer(w[i], u[i]))
        inputs[i] = propagation * w[i]
    return transitions, inputs, outputs, diagonal


@njit(cache=True)
def build_tree(transitions, inputs, outputs, diagonal):
    n, rank = inputs.shape
    base = 1
    while base < n:
        base *= 2
    ts = np.zeros((2 * base, rank, rank))
    gs = np.zeros((2 * base, rank))
    vs = np.zeros((2 * base, rank))
    ws = np.zeros(2 * base)
    for i in range(base):
        if i < n:
            ts[base + i] = transitions[i]
            gs[base + i] = inputs[i]
            vs[base + i] = outputs[i]
            ws[base + i] = diagonal[i]
        else:
            ts[base + i] = np.eye(rank)
    for i in range(base - 1, 0, -1):
        left, right = 2 * i, 2 * i + 1
        ts[i] = ts[right] @ ts[left]
        gs[i] = ts[right] @ gs[left] + gs[right]
        vs[i] = vs[left] + ts[left].T @ vs[right]
        ws[i] = ws[left] + ws[right] + 2 * (gs[left] @ vs[right])
    return base, ts, gs, vs, ws


@njit(cache=True)
def apply_range(a, b, base, ts, gs, vs, ws, state, one):
    left = np.empty(64, np.int64)
    right = np.empty(64, np.int64)
    nl = nr = 0
    a, b = a + base, b + base
    while a < b:
        if a % 2:
            left[nl] = a
            nl += 1
            a += 1
        if b % 2:
            b -= 1
            right[nr] = b
            nr += 1
        a, b = a // 2, b // 2
    energy = 0.0
    for which in range(2):
        size = nl if which == 0 else nr
        for k in range(size):
            node = left[k] if which == 0 else right[nr - 1 - k]
            if one:
                energy += ws[node] + 2 * (state @ vs[node])
                state = ts[node] @ state + gs[node]
            else:
                state = ts[node] @ state
    return state, energy


@njit(cache=True)
def interval_energy(lo, hi, base, ts, gs, vs, ws):
    result = np.empty(len(lo))
    rank = gs.shape[1]
    for k in range(len(lo)):
        _, result[k] = apply_range(
            lo[k], hi[k], base, ts, gs, vs, ws, np.zeros(rank), True
        )
    return result


@njit(cache=True)
def union_energy(lows, highs, offsets, base, ts, gs, vs, ws):
    result = np.empty(len(offsets) - 1)
    rank = gs.shape[1]
    for k in range(len(result)):
        state = np.zeros(rank)
        energy, last = 0.0, 0
        for ix in range(offsets[k], offsets[k + 1]):
            lo, hi = lows[ix], highs[ix]
            if lo > last:
                state, _ = apply_range(last, lo, base, ts, gs, vs, ws, state, False)
            state, contribution = apply_range(lo, hi, base, ts, gs, vs, ws, state, True)
            energy += contribution
            last = hi
        result[k] = energy
    return result


class SemiseparableGLS:
    """Constant-projected scores for sorted, non-overlapping cadence intervals."""

    def __init__(self, gp, y, t, *, max_tree_bytes=128 * 1024**2):
        t, y = np.asarray(t, dtype=float), np.asarray(y, dtype=float)
        self.gp, self.n = gp, len(y)
        if t.shape != y.shape or y.ndim != 1 or not len(t):
            raise ValueError("Require equally sized nonempty time and flux vectors")
        if (
            not np.isfinite(t).all()
            or not np.isfinite(y).all()
            or np.any(np.diff(t) < 0)
        ):
            raise ValueError("Require finite, sorted photons")
        try:
            c, u, w, d = gp._c, gp._U, gp._W, gp._d
        except AttributeError as error:
            raise ValueError("Unsupported celerite factorization buffers") from error
        if (
            u.ndim != 2
            or u.shape[0] != self.n
            or w.shape != u.shape
            or c.shape != (u.shape[1],)
            or d.shape != (self.n,)
            or not all(np.isfinite(v).all() for v in (c, u, w, d))
            or np.any(d <= 0)
            or not np.array_equal(t, gp._t)
        ):
            raise ValueError("Inconsistent or non-finite celerite factorization")
        rank = u.shape[1]
        base = 1 << (self.n - 1).bit_length()
        estimate = 2 * base * (rank**2 + 2 * rank + 1) * 8
        if estimate > max_tree_bytes:
            raise ValueError("Experimental precision tree exceeds its memory budget")
        self.a1 = gp.apply_inverse(np.ones(self.n))
        ay = gp.apply_inverse(y)
        self.a11 = float(self.a1.sum())
        if not np.isfinite(self.a11) or self.a11 <= 0:
            raise ValueError("Constant nuisance has invalid information")
        residual = ay - self.a1 * ay.sum() / self.a11
        self.numerator = np.r_[0.0, np.cumsum(residual)]
        self.mean = np.r_[0.0, np.cumsum(self.a1)]
        start = time.process_time()
        self.tree = build_tree(*generators(t, c, u, w, d))
        self.preparation = {
            "generator_tree_cpu_including_first_jit": time.process_time() - start,
            "tree_bytes": sum(v.nbytes for v in self.tree[1:]),
            "factor_rank": rank,
            "algorithm": "Exact global inverse recurrence and ordered segment tree",
        }

    def _intervals(self, lo, hi):
        lo, hi = np.asarray(lo, dtype=np.int64), np.asarray(hi, dtype=np.int64)
        if (
            lo.ndim != 1
            or hi.shape != lo.shape
            or np.any(lo < 0)
            or np.any(hi > self.n)
            or np.any(hi < lo)
        ):
            raise ValueError("Invalid cadence intervals")
        return lo, hi

    def events(self, lo, hi):
        lo, hi = self._intervals(lo, hi)
        numerator = -(self.numerator[hi] - self.numerator[lo])
        constant = self.mean[hi] - self.mean[lo]
        denominator = interval_energy(lo, hi, *self.tree) - constant**2 / self.a11
        return numerator, denominator

    def unions(self, items, block=None):
        lows, highs, offsets, numerators, constants = [], [], [0], [], []
        for lo, hi in items:
            lo, hi = self._intervals(lo, hi)
            if len(lo) > 1 and np.any(lo[1:] < hi[:-1]):
                raise ValueError("Event intervals overlap or are unsorted")
            lows.extend(lo)
            highs.extend(hi)
            offsets.append(len(lows))
            numerators.append(-float(np.sum(self.numerator[hi] - self.numerator[lo])))
            constants.append(float(np.sum(self.mean[hi] - self.mean[lo])))
        denominator = (
            union_energy(
                np.asarray(lows, dtype=np.int64),
                np.asarray(highs, dtype=np.int64),
                np.asarray(offsets, dtype=np.int64),
                *self.tree,
            )
            - np.asarray(constants) ** 2 / self.a11
        )
        return [
            {
                "numerator": q,
                "denominator": float(d),
                "depth": float(q / d) if d > 0 else None,
                "snr": float(q / np.sqrt(d)) if d > 0 else None,
            }
            for q, d in zip(numerators, denominator)
        ]

    def union(self, lo, hi):
        return self.unions([(lo, hi)])[0]


def direct(gp, y, lo, hi):
    """Independent reference using only public native covariance solves."""
    template = np.zeros(len(y))
    for a, b in zip(lo, hi):
        template[a:b] = 1.0
    ab = gp.apply_inverse(template)
    a1 = gp.apply_inverse(np.ones(len(y)))
    ay = gp.apply_inverse(y)
    denominator = float(template @ ab - (template @ a1) ** 2 / a1.sum())
    numerator = -float(template @ ay - (template @ a1) * ay.sum() / a1.sum())
    return numerator, denominator
