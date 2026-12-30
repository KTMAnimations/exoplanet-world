/*
 * Adapted from SciPy 1.12.0, scipy/optimize/_lsq/{common,trf}.py.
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

//preserve dense step decisions
static inline double product(int n, const double *u, const double *v) {
    double sum = 0.;
    for (int i = 0; i < n; ++i) sum += u[i] * v[i];
    return sum;
}

static inline double weighted(int n, const double *diag, const double *u, const double *v) {
    double sum = 0.;
    for (int i = 0; i < n; ++i) sum += (u[i] * diag[i]) * v[i];
    return sum;
}

typedef struct {
    const double *matrix, *diag, *g;
    int n, m;
} Quadratic;

//preserve each separate numpy reduction
static inline double coefficients(const Quadratic *q, const double *step, const double *base,
                                  double *linear, double *constant) {
    int n = q->n;
    double a = 0., b = 0., c = 0.;
    for (int i = 0; i < q->m; ++i) {
        const double *row = q->matrix + i * n;
        double v = product(n, row, step);
        a += v * v;
        if (base) {
            double u = product(n, row, base);
            b += u * v;
            c += u * u;
        }
    }
    *linear = product(n, q->g, step);
    *constant = 0.;
    if (base) {
        *linear += b;
        *linear += weighted(n, q->diag, base, step);
        *constant = .5 * c + product(n, q->g, base);
        *constant += .5 * weighted(n, q->diag, base, base);
    }
    return .5 * (a + weighted(n, q->diag, step, step));
}

static inline double evaluate(const Quadratic *q, const double *step) {
    double linear, constant;
    double a = coefficients(q, step, 0, &linear, &constant);
    return a + linear;
}

static inline double minimum_at(const Quadratic *q, const double *step, const double *base,
                                double lo, double hi, double *best) {
    double b, c, a = coefficients(q, step, base, &b, &c);
    double t[] = { lo, hi, 0. };
    if (a != 0.) t[2] = -.5 * b / a;
    if (!__builtin_isfinite(t[2])) return __builtin_nan("");
    double val = __builtin_inf();
    for (int k = 0; k < 3; ++k) {
        if (k == 2 && !(a != 0. && lo < t[k] && t[k] < hi)) break;
        double y = t[k] * (a * t[k] + b) + c;
        if (!__builtin_isfinite(y)) return __builtin_nan("");
        if (y < val) {
            val = y;
            *best = t[k];
        }
    }
    return val;
}

//tie order follows numpy minimum
static inline double to_bound(int n, const double *x, const double *step,
                              const double *lo, const double *hi, double *hits) {
    double shortest = __builtin_inf();
    for (int i = 0; i < n; ++i) {
        double distance = __builtin_inf();
        if (step[i] != 0.) {
            double a = (lo[i] - x[i]) / step[i], b = (hi[i] - x[i]) / step[i];
            distance = a > b ? a : b;
        }
        if (hits) hits[i] = distance;
        if (distance <= shortest) shortest = distance;
    }
    return shortest;
}

int choose(double *data, int n, int m, double delta, double delta2, double theta) {
    if ((n != 5 && n != 7) || m < n || m > 8192 || !(delta > 0 && __builtin_isfinite(delta2))
            || !(theta >= .995 && theta <= 1.)) return -1;
    const double *x = data, *diag = x + n, *g = diag + n;
    double *p = data + 3 * n, *ph = p + n;
    const double *d = ph + n, *lo = d + n, *hi = lo + n;
    const Quadratic q = {hi + n, diag, g, n, m};
    int inside = 1;
    for (int i = 0; i < n; ++i) {
        if (!(lo[i] < x[i] && x[i] < hi[i] && __builtin_isfinite(lo[i]) && __builtin_isfinite(hi[i])
                && __builtin_isfinite(p[i]) && __builtin_isfinite(ph[i]) && __builtin_isfinite(g[i])
                && d[i] >= 0. && __builtin_isfinite(d[i]) && diag[i] >= 0. && __builtin_isfinite(diag[i])))
            return -1;
        double z = x[i] + p[i];
        inside &= z >= lo[i] && z <= hi[i];
    }
    if (inside) {
        double value = evaluate(&q, ph);
        if (!__builtin_isfinite(value)) return -1;
        data[0] = -value;
        return 0;
    }

    double hit[7], bound[7], rh[7], r[7];
    double stride = to_bound(n, x, p, lo, hi, hit);
    if (!(stride >= 0. && stride <= 1.)) return -1;
    for (int i = 0; i < n; ++i) {
        rh[i] = hit[i] == stride ? -ph[i] : ph[i];
        r[i] = d[i] * rh[i];
        p[i] *= stride;
        ph[i] *= stride;
        bound[i] = x[i] + p[i];
    }
    double a = product(n, rh, rh), b = product(n, ph, rh), c = product(n, ph, ph) - delta2;
    if (!(a > 0. && c <= 0.)) return -1;
    double rhs = -(b + __builtin_copysign(__builtin_sqrt(b * b - a * c), b));
    if (!(rhs != 0. && __builtin_isfinite(rhs))) return -1;
    double t1 = rhs / a, t2 = c / rhs;
    if (!__builtin_isfinite(t1) || !__builtin_isfinite(t2)) return -1;
    double trust_limit = t1 < t2 ? t2 : t1;
    double nearest = to_bound(n, bound, r, lo, hi, 0);
    double upper = trust_limit < nearest ? trust_limit : nearest;
    double reflected = __builtin_inf();
    if (upper > 0.) {
        double lower = (1. - theta) * stride / upper;
        double end = upper == nearest ? theta * nearest : trust_limit;
        if (lower <= end) {
            double distance = 0.;
            reflected = minimum_at(&q, rh, ph, lower, end, &distance);
            if (!__builtin_isfinite(reflected)) return -1;
            for (int i = 0; i < n; ++i) {
                rh[i] = rh[i] * distance + ph[i];
                r[i] = rh[i] * d[i];
            }
        }
    }
    double ag[7], agh[7];
    for (int i = 0; i < n; ++i) {
        p[i] *= theta;
        ph[i] *= theta;
        agh[i] = -g[i];
        ag[i] = d[i] * agh[i];
    }
    double interior = evaluate(&q, ph);
    double length = norm(n, agh);
    if (!(length > 0. && __builtin_isfinite(length))) return -1;
    trust_limit = delta / length;
    nearest = to_bound(n, x, ag, lo, hi, 0);
    double limit = nearest < trust_limit ? theta * nearest : trust_limit;
    double distance = 0.;
    double gradient = minimum_at(&q, agh, 0, 0., limit, &distance);
    if (!__builtin_isfinite(interior) || !__builtin_isfinite(gradient)) return -1;
    if (interior < reflected && interior < gradient) {
        data[0] = -interior;
        return 1;
    }
    int reflect = reflected < interior && reflected < gradient;
    data[0] = -(reflect ? reflected : gradient);
    for (int i = 0; i < n; ++i) {
        data[1 + i] = reflect ? r[i] : ag[i] * distance;
        data[1 + n + i] = reflect ? rh[i] : agh[i] * distance;
        if (!__builtin_isfinite(data[1 + i]) || !__builtin_isfinite(data[1 + n + i])) return -1;
    }
    return reflect ? 2 : 3;
}
