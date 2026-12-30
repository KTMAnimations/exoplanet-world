//exact modes for nested square apertures
typedef union {
    double number;
    unsigned long long bits;
} Pixel;

static inline unsigned bucket(Pixel value) {
    unsigned h = value.bits ^ (value.bits >> 32);
    h ^= h >> 16;
    h *= 2654435761u;
    return h ^ (h >> 13);
}

//scratch follows the output rows
int prefixes(const double *values, int n, int capacity, double *out) {
    if (n < 1 || n > 257 * 257 || capacity < 0 || capacity > 128) return 0;
    const int *ring = (const int *)(values + n);
    int slots = 1;
    while (slots < n * 2) slots *= 2;
    int head[129], *next = (int *)(out + 3 * (capacity + 1));
    int *keys = next + n, *counts = keys + slots;
    for (int i = 0; i < slots; ++i) counts[i] = 0;
    for (int i = 0; i <= capacity; ++i) head[i] = -1;
    for (int i = 0; i < n; ++i) {
        int r = ring[i];
        if (r < 0 || r > capacity) return 0;
        next[i] = head[r];
        head[r] = i;
    }
    int highest = 0, best = -1, below = 0;
    double maximum = -0x1p30, threshold = 0.;
    for (int box = 0; box <= capacity; ++box) {
        int previous = best;
        for (int i = head[box]; i >= 0; i = next[i]) {
            Pixel p = {values[i]};
            if (!(__builtin_fabs(p.number) <= 0x1p30) || p.bits == 0x8000000000000000ULL) return 0;
            unsigned slot = bucket(p) & (slots - 1);
            int probes = 0;
            while (counts[slot] && values[keys[slot]] != p.number) {
                if (++probes > 128) return 0;
                slot = (slot + 1) & (slots - 1);
            }
            if (!counts[slot]) keys[slot] = i;
            int count = ++counts[slot];
            //lowest value wins equal counts
            if (count > highest || (count == highest && p.number < values[best])) {
                highest = count;
                best = keys[slot];
            }
            if (p.number > maximum) maximum = p.number;
            below += p.number < threshold;
        }
        if (best < 0) {
            out[0] = out[1] = out[2] = __builtin_nan("");
        } else {
            //only recount when the mode changes
            if (previous != best) {
                threshold = values[best] + 0x1p-18;
                below = 0;
                for (int i = 0; i < n; ++i)
                    below += (ring[i] <= box) & (values[i] < threshold);
            }
            out[0] = values[best];
            out[1] = maximum;
            out[2] = below;
        }
        out += 3;
    }
    return 1;
}
