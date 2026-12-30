//count all values around both ranks
int band(const double *values, int length, double low, double high, int deviation,
         double median, double *stats, double *selected, int capacity) {
    int count = (int)stats[0], below = (int)stats[1], used = (int)stats[2];
    int peaks = (int)stats[3];
    double minimum = stats[4], maximum = stats[5];
    if (used < 0 || used >= capacity) return 0;

    for (int i = 0; i < length; i++) {
        double x = values[i];
        if (!__builtin_isfinite(x)) continue;
        if (deviation) {
            x = __builtin_fabs(x - median);
            if (!__builtin_isfinite(x)) return 0;
        } else {
            if (x > maximum) {
                maximum = x;
                peaks = 0;
            }
            peaks += x == maximum;
            minimum = x < minimum ? x : minimum;
        }
        count++;
        below += x < low;
        //advance only for values inside
        selected[used] = x;
        used += (x >= low) & (x <= high);
        if (used >= capacity) return 0;
    }
    stats[0] = count;
    stats[1] = below;
    stats[2] = used;
    stats[3] = peaks;
    stats[4] = minimum;
    stats[5] = maximum;
    return 1;
}
