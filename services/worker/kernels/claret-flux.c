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
extern double acos(double), asin(double), cos(double), sin(double);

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

static inline double boundary(double z, double p2, double angle, int plus) {
    double s = z * sin(angle);
    double offset = __builtin_sqrt(larger(p2 - s * s, 0.0));
    double center = z * cos(angle);
    double r = plus ? center + offset : center - offset;
    return smaller(1.0, larger(0.0, r));
}

static inline double core(double z, double p2, double a, double b, int plus,
                          const double *u, const double *table) {
    double ra = boundary(z, p2, a, plus), rb = boundary(z, p2, b, plus);
    double r1 = smaller(ra, rb), r2 = larger(ra, rb);
    double w1 = smaller(a, b), w2 = larger(a, b);
    double part = radial(0.0, u) * (w1 - w2)
                + radial(r1, u) * (plus ? w2 : -w1)
                + radial(r2, u) * (plus ? -w1 : w2);
    double half = (r2 - r1) / 2.0, mid = (r2 + r1) / 2.0;
    double sum = 0;
    for (int j = 0; j < 30; ++j) {
        double r = half * table[30 + j] + mid;
        double rsq = r * r, mu44 = 1.0 - rsq;
        double mu24 = __builtin_sqrt(mu44), mu14 = __builtin_sqrt(mu24);
        double brightness = u[0] + u[1] * mu14 + u[2] * mu24 + u[3] * mu24 * mu14 + u[4] * mu44;
        double angle = (-p2 + z * z + rsq) / (2.0 * z * r);
        if (!__builtin_isfinite(angle) || angle < -1.0) return __builtin_nan("");
        sum += table[j] * (brightness * r * acos(smaller(angle, 1.0)));
    }
    return plus ? part + half * sum : part - half * sum;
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
        double upper = plus ? core(z, p2, phi, theta, 1, u, table) : 0.0;
        double lower = minus ? core(z, p2, 0.0, theta, 0, u, table) : 0.0;
        double flux = 1.0 - scale * (upper + area * phi - lower);
        if (!__builtin_isfinite(flux)) return 0;
        distance[i] = flux;
    }
    // NumPy reduces a single contiguous column in a different order.
    return plus_count != 1 && minus_count != 1;
}
