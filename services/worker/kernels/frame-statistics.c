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
            //skip unchanged maximum counters
            if (__builtin_expect(x >= maximum, 0)) {
                if (x > maximum) {
                    maximum = x;
                    peaks = 0;
                }
                peaks++;
            }
            if (__builtin_expect(x < minimum, 0)) minimum = x;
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

//collect finite threshold crossings in order
int above(const double *values, int length, double threshold, int first,
          int *positions, int used, int capacity) {
    if (used < 0 || used > capacity) return -1;
    for (int i = 0; i < length; i++) {
        double x = values[i];
        if (!__builtin_isfinite(x)) {
            unsigned long long word;
            __builtin_memcpy(&word, values + i, sizeof(word));
            word &= 0x7fffffffffffffffULL;
            //preserve signalling nan warning behavior
            if (word > 0x7ff0000000000000ULL && word < 0x7ff8000000000000ULL) return -1;
        } else if (x > threshold) {
            if (used >= capacity) return -1;
            positions[used++] = first + i;
        }
    }
    return used;
}
