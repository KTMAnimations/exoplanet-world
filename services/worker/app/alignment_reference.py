"""reuse astroalign reference detections"""
import warnings
from itertools import combinations
from types import FunctionType

import numpy as np

try:
    from .alignment_sources import prepared_sources
except ImportError:
    from alignment_sources import prepared_sources


def _plain_positions(points):
    return (type(points) is np.ndarray and points.dtype == np.dtype("float64") and points.ndim == 2
            and 3 <= len(points) <= 50 and points.shape[1] == 2 and np.isfinite(points).all()
            and not np.any(points < 0) and not np.any(points > 1e6)
            and not np.any((points != 0) & (points < 1e-10))
            and len({tuple(row) for row in points}) == len(points))


def _triangle_patterns(points):
    """batch the pinned astroalign triangle operations"""
    from scipy.spatial import KDTree
    count = min(5, len(points))
    _, neighbors = KDTree(points).query(points, count)
    triples = neighbors[:, list(combinations(range(count), 3))].reshape(-1, 3)
    vertices = points[triples]
    delta = vertices - vertices[:, [1, 2, 0]]
    #match the upstream dot product
    squares = np.matmul(delta[..., None, :], delta[..., :, None])
    lengths = np.sqrt(squares[:, :, 0, 0])
    order = np.argsort(lengths, axis=1)
    #opposite longest, shortest, then middle
    opposite = (order[:, [2, 0, 1]] + 2) % 3
    arranged = np.take_along_axis(triples, opposite, axis=1)
    sides = np.take_along_axis(lengths, order, axis=1)
    patterns = sides[:, [2, 1]] / sides[:, [1, 0]]
    #retain last occurrences in original order
    _, last = np.unique(patterns[::-1], axis=0, return_index=True)
    keep = len(patterns) - 1 - np.sort(last)[::-1]
    return patterns[keep], arranged[keep]


class _TriangleSupport:
    """rule out trials without enough possible inliers"""
    def __init__(self, matches, model, minimum):
        from skimage.transform import SimilarityTransform

        self.fit = model.fit
        self.errors = model.get_error
        self.minimum = minimum
        self.transform = SimilarityTransform
        self.rejected = np.full(len(matches) - 1, np.inf)
        #include even the held trial
        self.index, target = matches[:, 0, :].T
        self.x, self.y = model.target[target].T
        self.source = np.ones((len(model.source), 3))
        self.source[:, :2] = model.source

    def get_error(self, points, transform):
        #refinements always use all triangles
        if len(points) == len(self.rejected) and type(transform) is self.transform:
            matrix = transform.params
            if (matrix.shape == (3, 3) and matrix.dtype == np.dtype("float64")
                    and matrix[2, 0] == matrix[2, 1] == 0 and matrix[2, 2] == 1):
                try:
                    if np.max(np.abs(matrix)) <= 1e6:
                        #any inlier needs its first vertex
                        x, y = (self.source @ matrix[:2].T).T
                        #allow at least one spare pixel
                        possible = (np.abs(x[self.index] - self.x) < 3.) & (np.abs(y[self.index] - self.y) < 3.)
                        if np.count_nonzero(possible) < self.minimum:
                            return self.rejected
                except (MemoryError, FloatingPointError):
                    pass  #use original residual calculation
        return self.errors(points, transform)


def _bounded_trials(library):
    from skimage import __version__ as version
    original = library._ransac
    #exotic tightens astroalign's default tolerance
    tolerance = library.PIXEL_TOL
    if (library.__version__ != "2.6.2" or np.__version__ != "1.26.4"
            or version not in ("0.23.2", "0.24.0") or tolerance not in (1, 2)
            or not isinstance(original, FunctionType) or original.__module__ != "astroalign"
            or getattr(library._MatchTransform.get_error, "__module__", None) != "astroalign"):
        return original

    def trials(data, model, thresh, min_matches):
        try:
            if (thresh == tolerance and min_matches == 10 and type(model) is library._MatchTransform
                    and type(data) is np.ndarray and data.ndim == 3 and data.shape[1:] == (3, 2)
                    and data.dtype.kind == "i" and 180 <= len(data) <= 16384
                    and _plain_positions(model.source) and _plain_positions(model.target)
                    and np.geterr()["under"] == "ignore" and data.min() >= 0
                    and data[:, :, 0].max() < len(model.source) and data[:, :, 1].max() < len(model.target)):
                model = _TriangleSupport(data, model, min_matches)
        except (MemoryError, FloatingPointError):
            pass  #retain original model on pressure
        return original(data, model, thresh, min_matches)
    return trials


class ReferenceAlignment:
    def __init__(self, image, *, retain_sources=False):
        import astroalign
        self.library = astroalign
        self.retain_sources = retain_sources
        self.source = image
        self._find = None
        #source branch of find transform
        if (getattr(astroalign, '__version__', None) != '2.6.2'
                or type(image) is not np.ndarray or image.ndim != 2 or image.shape[1] <= 2):
            return
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                points = astroalign._find_sources(
                    astroalign._bw(astroalign._data(image)), detection_sigma=5,
                    min_area=5, mask=astroalign._mask(image))[:50]
            if caught or points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
                return
            #find transform copies its input
            points.flags.writeable = False
            self.source = points
            find = astroalign.find_transform
            generate = astroalign._generate_invariants
            #scope cache to this reference
            if not isinstance(find, FunctionType) or find.__globals__.get("_generate_invariants") is not generate:
                return
            if not _plain_positions(points):
                return
            self._pattern_settings = self._settings()
            key = points.tobytes()
            cached = None
            batch = (np.__version__ == "1.26.4" and astroalign.NUM_NEAREST_NEIGHBORS == 5
                     and all(isinstance(fn, FunctionType) and fn.__globals__ is find.__globals__
                             for fn in (generate, astroalign._arrangetriplet, astroalign._invariantfeatures)))

            def patterns(control):
                if batch and _plain_positions(control):
                    try:
                        return _triangle_patterns(control)
                    except (MemoryError, ValueError, FloatingPointError):
                        pass  #retry with upstream scalar implementation
                return generate(control)

            def invariants(control):
                nonlocal cached
                if control.shape != points.shape or control.dtype != points.dtype or control.tobytes() != key:
                    return patterns(control)
                if cached is None:
                    cached = tuple(value.copy() for value in patterns(control))
                #private arrays for matching
                return tuple(value.copy() for value in cached)
            namespace = {**find.__globals__, "_generate_invariants": invariants}
            if batch:
                namespace["_ransac"] = _bounded_trials(astroalign)
            self._find = FunctionType(find.__code__, namespace, find.__name__, find.__defaults__, find.__closure__)
            self._find.__kwdefaults__ = find.__kwdefaults__
            self._original_find = find
            self._original_generate = generate
        except Exception:
            #original call keeps warning policy
            pass

    def _settings(self):
        return tuple(getattr(self.library, name) for name in (
            "NUM_NEAREST_NEIGHBORS", "_arrangetriplet", "_invariantfeatures",
            "_find_sources", "_ransac", "_MatchTransform", "matrix_transform",
            "MIN_MATCHES_FRACTION", "PIXEL_TOL", "_np"))

    def find(self, target):
        if (self._find is not None and self.library.find_transform is self._original_find
                and self.library._generate_invariants is self._original_generate
                and self._settings() == self._pattern_settings):
            return self._find(self.source, prepared_sources(self.library, target, retain=self.retain_sources))
        return self.library.find_transform(self.source, target)
