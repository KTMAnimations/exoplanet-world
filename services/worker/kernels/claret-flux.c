/*
 * Fused float64 evaluation of PyLightcurve 4.0.4's transit_flux_drop,
 * integral_{plus,minus}_core and integral_r_f_claret, for EXOTIC's
 * precision=3. Copyright (c) 2016-2021 Angelos Tsiaras and collaborators.
 * MIT license included in the browser distribution at licenses/pylightcurve/LICENSE.
 *
 * The caller supplies the upstream Gauss table, scalar powers and the
 * interpreter's own math imports. Preserve evaluation order, including the
 * two separate 30-term sums. No fast-math, contraction or approximation.
 */
extern double acos(double), asin(double), atan(double), cos(double), exp(double), sin(double), tan(double);

#ifdef __wasm_simd128__
/*
 * ====================================================
 * Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved.
 *
 * Developed at SunSoft, a Sun Microsystems, Inc. business.
 * Permission to use, copy, modify, and distribute this
 * software is freely granted, provided that this notice
 * is preserved.
 * ====================================================
 */
//inline the same positive libm branch
typedef double Pair __attribute__((vector_size(16), aligned(1), may_alias));
typedef unsigned long long PairBits __attribute__((vector_size(16)));
static inline Pair high_acos(Pair x) {
    Pair z = (1. - x) * .5;
    Pair p = z * (1.66666666666666657415e-01 + z * (-3.25565818622400915405e-01
               + z * (2.01212532134862925881e-01 + z * (-4.00555345006794114027e-02
               + z * (7.91534994289814532176e-04 + z * 3.47933107596021167570e-05)))));
    Pair q = 1. + z * (-2.40339491173441421878e+00 + z * (2.02094576023350569471e+00
               + z * (-6.88283971605453293030e-01 + z * 7.70381505559019352791e-02)));
    Pair s = __builtin_wasm_sqrt_f64x2(z);
    union { Pair value; PairBits bits; } hi = {s};
    hi.bits &= 0xffffffff00000000ULL;
    Pair f = hi.value;
    Pair c = (z - f * f) / (s + f);
    return 2. * (f + ((p / q) * s + c));
}

int verify_angles(const double *input, int n) {
    if (n < 2 || n > 4096 || n % 2) return 0;
    for (int j = 0; j < n; j += 2) {
        Pair pair = *((const Pair *)(input + j)), calculated = high_acos(pair);
        if (acos(pair[0]) != calculated[0] || acos(pair[1]) != calculated[1]) return 0;
    }
    return 1;
}
#endif

static inline double larger(double a, double b) { return a > b ? a : b; }
static inline double smaller(double a, double b) { return a < b ? a : b; }

static inline double radial(double r, const double *u) {
    double mu44 = 1.0 - r * r;
    double mu24 = __builtin_sqrt(mu44), mu14 = __builtin_sqrt(mu24);
    return -(2.0 * u[0] / 4) * mu44
           - (2.0 * u[1] / 5) * mu44 * mu14
           - (2.0 * u[2] / 6) * mu44 * mu24
           - (2.0 * u[3] / 7) * mu44 * mu24 * mu14
           - (2.0 * u[4] / 8) * mu44 * mu44;
}

static inline double clip_radius(double center, double offset, int plus) {
    double r = plus ? center + offset : center - offset;
    return smaller(1.0, larger(0.0, r));
}

static inline double boundary(double z, double p2, double angle, int plus) {
    double s = z * sin(angle);
    double offset = __builtin_sqrt(larger(p2 - s * s, 0.0));
    return clip_radius(z * cos(angle), offset, plus);
}

typedef struct { double part, half, mid; } Segment;

static inline Segment segment(double ra, double rb, double a, double b, int plus, const double *u) {
    double r1 = smaller(ra, rb), r2 = larger(ra, rb);
    double w1 = smaller(a, b), w2 = larger(a, b);
    double part = radial(0.0, u) * (w1 - w2)
                + radial(r1, u) * (plus ? w2 : -w1)
                + radial(r2, u) * (plus ? -w1 : w2);
    return (Segment){part, (r2 - r1) / 2.0, (r2 + r1) / 2.0};
}

#ifdef __wasm_simd128__
static inline int integrand(Pair r, double z, double p2, const double *u, Pair *value, int paired) {
    Pair rsq = r * r, mu44 = 1.0 - rsq;
    Pair mu24 = __builtin_wasm_sqrt_f64x2(mu44), mu14 = __builtin_wasm_sqrt_f64x2(mu24);
    Pair brightness = u[0] + u[1] * mu14 + u[2] * mu24 + u[3] * mu24 * mu14 + u[4] * mu44;
    Pair angle = (-p2 + z * z + rsq) / (2.0 * z * r);
    if (angle[0] >= .5 && angle[0] < 1. && angle[1] >= .5 && angle[1] < 1.) {
        angle = high_acos(angle);
    } else {
        //keep each scalar fallback branch unchanged
        if (paired) return 0;
        for (int lane = 0; lane < 2; ++lane) {
            if (!__builtin_isfinite(angle[lane]) || angle[lane] < -1.0) return 0;
            angle[lane] = acos(smaller(angle[lane], 1.0));
        }
    }
    *value = brightness * r * angle;
    return 1;
}

//each lane retains its summation order
static inline int paired_cores(double z, double p2, double phi, double theta, const double *u,
                               const double *table, double *upper, double *lower) {
    double sine = z * sin(theta), center = z * cos(theta);
    double offset = __builtin_sqrt(larger(p2 - sine * sine, 0.0));
    double width = __builtin_sqrt(larger(p2, 0.0));
    double start = phi == 0.0 ? clip_radius(z, width, 1) : boundary(z, p2, phi, 1);
    Segment plus = segment(start, clip_radius(center, offset, 1), phi, theta, 1, u);
    Segment minus = segment(clip_radius(z, width, 0), clip_radius(center, offset, 0), 0., theta, 0, u);
    Pair mid = {plus.mid, minus.mid}, half = {plus.half, minus.half};
    Pair sum = {0., 0.};
#pragma clang loop unroll_count(2)
    for (int j = 0; j < 30; ++j) {
        Pair value;
        if (!integrand(half * table[30 + j] + mid, z, p2, u, &value, 1)) return 0;
        sum += table[j] * value;
    }
    *upper = plus.part + plus.half * sum[0];
    *lower = minus.part - minus.half * sum[1];
    return 1;
}
#endif

static inline double core(double z, double p2, double a, double b, int plus,
                          const double *u, const double *table) {
    double ra = boundary(z, p2, a, plus), rb = boundary(z, p2, b, plus);
    Segment interval = segment(ra, rb, a, b, plus, u);
    double half = interval.half, mid = interval.mid, sum = 0.;
#ifdef __wasm_simd128__
#pragma clang loop unroll_count(2)
    for (int j = 0; j < 30; j += 2) {
        Pair r = half * *((const Pair *)(table + 30 + j)) + mid, value;
        if (!integrand(r, z, p2, u, &value, 0)) return __builtin_nan("");
        Pair term = *((const Pair *)(table + j)) * value;
        sum += term[0];
        sum += term[1];
    }
#else
    for (int j = 0; j < 30; ++j) {
        double r = half * table[30 + j] + mid;
        double rsq = r * r, mu44 = 1.0 - rsq;
        double mu24 = __builtin_sqrt(mu44), mu14 = __builtin_sqrt(mu24);
        double brightness = u[0] + u[1] * mu14 + u[2] * mu24 + u[3] * mu24 * mu14 + u[4] * mu44;
        double angle = (-p2 + z * z + rsq) / (2.0 * z * r);
        if (!__builtin_isfinite(angle) || angle < -1.0) return __builtin_nan("");
        sum += table[j] * (brightness * r * acos(smaller(angle, 1.0)));
    }
#endif
    return plus ? interval.part + half * sum : interval.part - half * sum;
}

// Reuse the input buffer in this private instance. Any unsupported geometry
// or invalid arithmetic makes the caller evaluate the original entire model.
int claret(double *distance, int n, const double *table, double p, double p2,
           double a1, double a2, double a3, double a4) {
    const double pi = 3.141592653589793;
    const double u[] = {1.0 - a1 - a2 - a3 - a4, a1, a2, a3, a4};
    const double area = radial(1.0, u) - radial(0.0, u);
    const double scale = 2.0 / (area * (2.0 * pi));
    if (!(p > 0 && p < 0.5) || !__builtin_isfinite(scale)) return 0;
    int plus_count = 0, minus_count = 0;
    for (int i = 0; i < n; ++i) {
        double z = distance[i];
        if (!__builtin_isfinite(z) || z < 0) return 0;
        z = larger(z, 1e-10);
        double sum = z + p, diff2 = z * z - p2;
        // For 0 < p < 1/2 only cases 1 through 7 are possible.
        int plus = sum <= 1 || diff2 < 1;
        int minus = z > p && (sum <= 1 || diff2 <= 1 || p - z > -1);
        int star = sum > 1 && minus;
        if (!plus && !minus) {
            distance[i] = 1;
            continue;
        }
        plus_count += plus;
        minus_count += minus;
        double phi = star ? acos(larger(-1.0, smaller(1.0,
                                      (1.0 - p2 + z * z) / (2.0 * z)))) : 0.0;
        double theta = z < p ? pi : z == p ? pi / 2.0 : !plus && diff2 > 1 ? phi : asin(p / z);
        double upper, lower;
#ifdef __wasm_simd128__
        if (!plus || !minus || !paired_cores(z, p2, phi, theta, u, table, &upper, &lower))
#endif
        {
            upper = plus ? core(z, p2, phi, theta, 1, u, table) : 0.0;
            lower = minus ? core(z, p2, 0.0, theta, 0, u, table) : 0.0;
        }
        double flux = 1.0 - scale * (upper + area * phi - lower);
        if (!__builtin_isfinite(flux)) return 0;
        distance[i] = flux;
    }
    // NumPy reduces a single contiguous column in a different order.
    return plus_count != 1 && minus_count != 1;
}

typedef struct {
    double *projected;
    double radius, next_radius, sine[2], cosine[2];
} Alternatives;

//one orbit serves four perturbations
static inline void project_others(const Alternatives *alt, int n, int i, double x, double y, double distance,
                                  double radius, double b) {
    alt->projected[i] = x < 0 ? 1.0 + 5.0 * alt->next_radius : distance;
    for (int k = 0; k < 2; ++k) {
        double inclined = (radius * b) * alt->sine[k], z = radius * (-b * alt->cosine[k]);
        alt->projected[(k + 1) * n + i] = inclined < 0 ? 1.0 + 5.0 * alt->radius : __builtin_sqrt(y * y + z * z);
    }
}

//match the pinned orbital calculation
static int project(double *t, int n, double *anomaly, double p, double period, double ars,
                   double ecc, double ecc2, double inc, double omega, double mid,
                   const Alternatives *alt) {
    const double pi = 3.141592653589793;
    inc = inc * pi / 180.0;
    omega = omega * pi / 180.0;
    double si = sin(inc), ci = cos(inc);
    if (ecc == 0.0) {
        for (int i = 0; i < n; ++i) {
            double v = 2.0 * pi * (t[i] - mid) / period;
            double b = ars * cos(v), y = ars * sin(v), z = -b * ci;
            t[i] = b * si < 0 ? 1.0 + 5.0 * p : __builtin_sqrt(y * y + z * z);
            if (alt) project_others(alt, n, i, b * si, y, t[i], 1., b);
        }
        return 1;
    }
    double a = (omega < pi / 2 ? pi / 2 : 5.0 * pi / 2) - omega;
    double b = 2.0 * atan(__builtin_sqrt((1.0 - ecc) / (1.0 + ecc)) * tan(a / 2));
    if (b < 0) b += 2.0 * pi;
    mid -= period / 2.0 / pi * (b - ecc * sin(b));
    for (int i = 0; i < n; ++i) {
        double d = t[i] - mid, turns = d / period;
        if (!(__builtin_fabs(turns) < 2147483648.0)) return 0;
        anomaly[i] = t[i] = (d - __builtin_trunc(turns) * period) * 2.0 * pi / period;
    }
    //convergence checked across the entire array
    for (int k = 0; ; ++k) {
        if (k == 10000) return 0;
        int done = 1;
        for (int i = 0; i < n; ++i) {
            double u = anomaly[i];
            anomaly[i] = u - (u - ecc * sin(u) - t[i]) / (1.0 - ecc * cos(u));
            done &= __builtin_fabs(anomaly[i] - u) < 1.e-7;
        }
        if (done) break;
    }
    double scale = __builtin_sqrt((1.0 + ecc) / (1.0 - ecc));
    for (int i = 0; i < n; ++i) {
        double v = 2.0 * atan(scale * tan(anomaly[i] / 2.0));
        double r = ars * (1.0 - ecc2) / (1.0 + ecc * cos(v));
        double a = cos(v + omega), b = sin(v + omega);
        double x = r * b * si, y = r * (-a + b * 0.0 * ci), z = r * (-a * 0.0 - b * ci);
        t[i] = x < 0 ? 1.0 + 5.0 * p : __builtin_sqrt(y * y + z * z);
        if (alt) project_others(alt, n, i, x, y, t[i], r, b);
    }
    return 1;
}

int transit(double *t, int n, const double *table, double p, double p2,
            double u0, double u1, double u2, double u3, double period, double ars,
            double ecc, double ecc2, double inc, double omega, double mid) {
    return project(t, n, t + n, p, period, ars, ecc, ecc2, inc, omega, mid, 0)
        && claret(t, n, table, p, p2, u0, u1, u2, u3);
}

//preserve three point finite differences
int jacobian(const double *packed, int n, const double *table, double *out) {
    const double *x = packed + 9, *h = x + 5, *side = h + 5, *squares = side + 5;
    const double *f0 = squares + 3, *time = f0 + n, *data = time + n;
    const double *error = data + n, *airmass = error + n, *base = airmass + n;
    double *temp = out + 5 * n, *exponential = out + 7 * n;
    //airmass exponent stays fixed through amplitude
    for (int i = 0; i < n; ++i) {
        double arg = x[4] * airmass[i];
        if (!(__builtin_fabs(arg) < 700.0)) return 0;
        exponential[i] = exp(arg);
    }
#ifdef __wasm_simd128__
    //reuse pending jacobian rows as scratch
    Alternatives alt = { .projected = out + 2 * n, .radius = x[0],
                         .next_radius = x[0] + (side[0] ? 2. : 1.) * h[0] };
    for (int j = 0; j < 2; ++j) {
        double inc = side[2] ? x[2] + (j + 1) * h[2] : j ? x[2] + h[2] : x[2] - h[2];
        double angle = inc * 3.141592653589793 / 180.;
        alt.sine[j] = sin(angle);
        alt.cosine[j] = cos(angle);
    }
#endif
    for (int k = 0; k < 5; ++k) {
        double delta = 0;
        for (int j = 0; j < 2; ++j) {
            double p[5];
            for (int r = 0; r < 5; ++r) {
                double step = r == k ? h[k] : 0.0;
                p[r] = side[k] ? x[r] + (j + 1) * step : j ? x[r] + step : x[r] - step;
            }
            if (!j) delta = side[k] ? x[k] : p[k];
            else delta = p[k] - delta;
#ifdef __wasm_simd128__
            const double *light = base;
            if (k < 3) {
                if (!(p[0] > 1e-8 && p[0] < 0.5)) return 0;
                double *curve = temp;
                if (k == 1 || (!k && !j)) {
                    for (int i = 0; i < n; ++i) temp[i] = time[i];
                    if (!project(temp, n, temp + n, p[0], packed[4], packed[5], packed[6], packed[7],
                                 p[2], packed[8], p[1], k ? 0 : &alt)) return 0;
                } else {
                    curve = alt.projected + (k ? j + 1 : 0) * n;
                }
                if (!claret(curve, n, table, p[0], squares[k ? 2 : j],
                            packed[0], packed[1], packed[2], packed[3])) return 0;
                light = curve;
            }
#else
            if (k < 3) {
                if (!(p[0] > 1e-8 && p[0] < 0.5)) return 0;
                for (int i = 0; i < n; ++i) temp[i] = time[i];
                if (!transit(temp, n, table, p[0], squares[k ? 2 : j],
                             packed[0], packed[1], packed[2], packed[3], packed[4],
                             packed[5], packed[6], packed[7], p[2], packed[8], p[1])) return 0;
            }
            //airmass changes leave transit unchanged
            const double *light = k < 3 ? temp : base;
#endif
            for (int i = 0; i < n; ++i) {
                double factor = exponential[i];
                if (k == 4) {
                    double arg = p[4] * airmass[i];
                    if (!(__builtin_fabs(arg) < 700.0)) return 0;
                    factor = exp(arg);
                }
                double model = light[i] * (p[3] * factor);
                double residual = (data[i] - model) / error[i];
                double f = residual * residual;
                int index = k * n + i;
                if (!j) out[index] = f;
                else {
                    double df = side[k] ? -3.0 * f0[i] + 4.0 * out[index] - f : f - out[index];
                    out[index] = df / delta;
                    if (!__builtin_isfinite(out[index])) return 0;
                }
            }
        }
    }
    return 1;
}
