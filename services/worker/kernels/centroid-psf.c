//same ordered gaussian and scipy differences
extern double exp(double), cos(double), sin(double), power(double, double);

typedef struct {
    double x, y, a, vx, vy, c, s, bg;
} Profile;

static inline Profile profile(const double *p) {
    return (Profile){p[0], p[1], p[2], 2. * power(p[3], 2.), 2. * power(p[4], 2.), cos(p[5]), sin(p[5]), p[6]};
}

static inline double gaussian(double r, double v) { return exp(-(r * r) / v); }

static inline double residual(Profile p, double x, double y, double value) {
    double u = x - p.x, v = y - p.y;
    double gx = gaussian(u * p.c - v * p.s, p.vx);
    double gy = gaussian(u * p.s + v * p.c, p.vy);
    return value - (p.a * gx * gy + p.bg);
}

int jacobian(const double *p, int n, double *out) {
    if (n < 2 || n > 961) return 0;
    const double *h = p + 7, *one = h + 7, *x = one + 7, *y = x + n, *data = y + n, *f0 = data + n;
    Profile base = profile(p), first[7], second[7];
    double dx[7];
    for (int j = 0; j < 7; ++j) {
        double p1[7], p2[7];
        for (int k = 0; k < 7; ++k) {
            double delta = k == j ? h[j] : 0.;
            p1[k] = one[j] ? p[k] + delta : p[k] - delta;
            p2[k] = one[j] ? p[k] + 2. * delta : p[k] + delta;
            if (!(p1[k] >= -1.e12 && p1[k] <= 1.e12 && p2[k] >= -1.e12 && p2[k] <= 1.e12)) return 0;
        }
        if (p1[3] < .25 || p1[4] < .25 || p2[3] < .25 || p2[4] < .25) return 0;
        first[j] = profile(p1);
        second[j] = profile(p2);
        dx[j] = p2[j] - (one[j] ? p[j] : p1[j]);
        if (dx[j] == 0.) return 0;
    }
    for (int i = 0; i < n; ++i) {
        double u = x[i] - base.x, v = y[i] - base.y;
        double rx = u * base.c - v * base.s, ry = u * base.s + v * base.c;
        double gx = gaussian(rx, base.vx), gy = gaussian(ry, base.vy);
        for (int j = 0; j < 7; ++j) {
            double f1, f2;
            if (j == 0 || j == 1 || j == 5) {
                f1 = residual(first[j], x[i], y[i], data[i]);
                f2 = residual(second[j], x[i], y[i], data[i]);
            } else {
                //reuse only unperturbed exponential factors
                double gx1 = j == 3 ? gaussian(rx, first[j].vx) : gx;
                double gx2 = j == 3 ? gaussian(rx, second[j].vx) : gx;
                double gy1 = j == 4 ? gaussian(ry, first[j].vy) : gy;
                double gy2 = j == 4 ? gaussian(ry, second[j].vy) : gy;
                f1 = data[i] - (first[j].a * gx1 * gy1 + first[j].bg);
                f2 = data[i] - (second[j].a * gx2 * gy2 + second[j].bg);
            }
            double df = one[j] ? -3. * f0[i] + 4. * f1 - f2 : f2 - f1;
            double value = df / dx[j];
            if (!__builtin_isfinite(value)) return 0;
            out[j * n + i] = value;
        }
    }
    return 1;
}
