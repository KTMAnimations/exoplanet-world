/*
 * Adapted from SciPy 1.12.0, scipy/optimize/_lsq/common.py.
 * Copyright (c) 2001-2002 Enthought, Inc. 2003-2024, SciPy Developers.
 * All rights reserved. BSD license included in THIRD_PARTY_NOTICES.md.
 */
extern double power(double, double);

//match the pinned contiguous dot order
static inline double norm(int n, const double *values) {
    double square = 0.;
    for (int k = 0; k < n; ++k) square += values[k] * values[k];
    return __builtin_sqrt(square);
}

static inline int phi(int n, double alpha, const double *s2, const double *suf, double delta,
                      double *value, double *gradient) {
    double terms[7], sum = 0.;
    for (int k = 0; k < n; ++k) {
        double den = s2[k] + alpha;
        double cubed = power(den, 3.);
        if (!(cubed > 0 && __builtin_isfinite(cubed))) return 0;
        terms[k] = suf[k] / den;
        sum += (suf[k] * suf[k]) / cubed;
    }
    double length = norm(n, terms);
    if (!(length > 0 && __builtin_isfinite(length))) return 0;
    *value = length - delta;
    *gradient = -sum / length;
    return *gradient < 0 && __builtin_isfinite(*gradient);
}

static inline void multiply(int n, const double *V, const double *weights, double *out) {
    for (int k = 0; k < n; ++k) {
        double total = 0.;
        for (int j = 0; j < n; ++j) total += V[k * n + j] * weights[j];
        out[k] = -total;
    }
}

static inline double maximum(double a, double b) { return b > a ? b : a; }

//negative status delegates to scipy
int trust(double *data, int n, int m, double delta, double alpha) {
    if ((n != 5 && n != 7) || m < n || !(delta > 0 && __builtin_isfinite(delta))
            || !(alpha >= 0 && __builtin_isfinite(alpha))) return -1;
    const double *uf = data, *s = uf + n, *V = s + n;
    double s2[7], suf[7], weights[7], out[7];
    for (int k = 0; k < n; ++k) {
        if (!(s[k] >= 0) || (k > 0 && s[k] > s[k - 1])) return -1;
        s2[k] = s[k] * s[k];
        suf[k] = s[k] * uf[k];
        if (!__builtin_isfinite(s2[k]) || !__builtin_isfinite(suf[k])) return -1;
    }

    double scaled = 0x1p-52 * m * s[0];
    int rank = s[n - 1] > scaled;
    if (rank) {
        for (int k = 0; k < n; ++k) weights[k] = uf[k] / s[k];
        multiply(n, V, weights, out);
        double length = norm(n, out);
        if (!__builtin_isfinite(length)) return -1;
        if (length <= delta) {
            data[0] = 0.;
            for (int k = 0; k < n; ++k) data[k + 1] = out[k];
            return 0;
        }
    }
    //iterate the same secular equation
    double lower = 0., upper = norm(n, suf) / delta;
    if (!__builtin_isfinite(upper)) return -1;
    double value, gradient;
    if (rank) {
        if (!phi(n, 0., s2, suf, delta, &value, &gradient)) return -1;
        lower = -value / gradient;
        if (!__builtin_isfinite(lower)) return -1;
    } else if (alpha == 0.) {
        alpha = maximum(.001 * upper, power(lower * upper, .5));
    }
    int count = 0;
    while (count < 10) {
        if (alpha < lower || alpha > upper) {
            double product = lower * upper;
            if (!(product >= 0 && __builtin_isfinite(product))) return -1;
            alpha = maximum(.001 * upper, power(product, .5));
        }
        if (!phi(n, alpha, s2, suf, delta, &value, &gradient)) return -1;
        if (value < 0.) upper = alpha;
        double ratio = value / gradient;
        if (!__builtin_isfinite(ratio)) return -1;
        lower = maximum(lower, alpha - ratio);
        alpha -= (value + delta) * ratio / delta;
        if (!__builtin_isfinite(alpha) || !__builtin_isfinite(lower)) return -1;
        count++;
        if (__builtin_fabs(value) < .01 * delta) break;
    }
    for (int k = 0; k < n; ++k) weights[k] = suf[k] / (s2[k] + alpha);
    multiply(n, V, weights, out);
    double length = norm(n, out);
    if (!(length > 0 && __builtin_isfinite(length))) return -1;
    double factor = delta / length;
    data[0] = alpha;
    for (int k = 0; k < n; ++k) {
        data[k + 1] = out[k] * factor;
        if (!__builtin_isfinite(data[k + 1])) return -1;
    }
    return count;
}
