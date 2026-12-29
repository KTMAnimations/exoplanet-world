"""Roman evidence figures. This module also runs offline in the evidence ZIP."""

from __future__ import annotations

import io
import threading

import numpy as np
from matplotlib import style
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator

INK, MUTED = "#142F46", "#466078"
TEAL, ORANGE, PURPLE = "#006A74", "#BD4517", "#5645A5"
_LOCK = threading.RLock()
_LABELS = {
    "transit": "Periodic dip",
    "single_dip": "Single dip",
    "microlensing": "Microlensing fit",
    "short_lens": "Short microlensing fit",
}
_STYLE = {
    "font.family": "DejaVu Sans",
    "font.size": 10,
    "text.color": INK,
    "text.parse_math": False,
    "text.usetex": False,
    "axes.labelcolor": INK,
    "axes.titlesize": 12,
    "axes.titleweight": "semibold",
    "axes.titlelocation": "left",
    "axes.titlepad": 9,
    "axes.spines.right": False,
    "axes.spines.top": False,
    "axes.edgecolor": "#A8BAC9",
    "axes.axisbelow": True,
    "axes.grid": True,
    "axes.grid.axis": "y",
    "axes.formatter.useoffset": False,
    "grid.linewidth": 0.65,
    "grid.color": "#DAE4ED",
    "xtick.color": MUTED,
    "ytick.color": MUTED,
    "legend.fontsize": 9,
    "legend.frameon": True,
    "legend.edgecolor": "none",
    "legend.framealpha": 0.92,
    "figure.facecolor": "white",
    "savefig.facecolor": "white",
}


def _label(value, limit=32):
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _empty(ax, message="No usable measurements"):
    ax.set_axis_off()
    ax.text(
        0.5, 0.5, message, transform=ax.transAxes, color=MUTED, ha="center", va="center"
    )


def _offset(t, system):
    start = int(np.floor(np.min(t))) if len(t) else 0
    return t - start, f"Time ({system} − {start} d)"


def _observations(
    ax, x, y, error=None, color=TEAL, *, label=None, faint=False, marker="o"
):
    if error is not None and len(x) <= 180:
        ax.errorbar(
            x, y, yerr=error, fmt="none", color=color, alpha=0.45, lw=0.75, zorder=1
        )
    size = 14 if len(x) < 250 else (6 if len(x) < 2000 else 3)
    alpha = 0.27 if faint else (0.85 if len(x) < 1000 else 0.55)
    ax.scatter(
        x,
        y,
        s=size,
        c=color,
        alpha=alpha,
        marker=marker,
        linewidths=0.8 if marker in ("x", "+") else 0,
        zorder=2,
        label=label,
    )
    ax.margins(x=0.025, y=0.15)


def _fit(ax, x, model, label="Model", color=ORANGE, linestyle="-"):
    """Connect adjacent model samples, never extrapolate over a long gap."""
    valid = np.isfinite(model)
    if not np.any(valid):
        return
    idx = np.argsort(x)
    x, model = x[idx], model[idx]
    gaps = np.diff(x)
    positive = gaps[gaps > 0]
    if len(positive):
        # A nearly commensurate fold can give clusters of coincident phases.
        # Retain the underlying cadence while splitting actual gaps.
        cadence = max(
            np.median(positive), min(np.quantile(positive, 0.75), np.ptp(x) / len(x))
        )
        breaks = np.flatnonzero(gaps > 6 * cadence) + 1
        x, model = np.insert(x, breaks, np.nan), np.insert(model, breaks, np.nan)
    ax.plot(
        x,
        model,
        c=color,
        lw=1.75,
        ls=linestyle,
        marker="." if linestyle == "-" else None,
        ms=3 if len(x) < 150 else 1,
        label=label,
        zorder=4,
    )


def _bin(ax, x, y, error, limits, color=INK, label="Binned", bins=50, marker_size=3.5):
    """Inverse-variance means. Error bars exclude any covariance or noise floor."""
    left, right = limits
    keep = (x >= left) & (x <= right)
    if keep.sum() < bins:
        return
    x, y, e = x[keep], y[keep], error[keep]
    groups = np.minimum(((x - left) * bins / (right - left)).astype(int), bins - 1)
    scale = np.min(e)
    w = (scale / e) ** 2
    total = np.bincount(groups, weights=w)
    use = total > 0

    def mean(values):
        return np.bincount(groups, weights=w * values)[use] / total[use]

    ax.errorbar(
        mean(x),
        mean(y),
        yerr=scale / np.sqrt(total[use]),
        color=color,
        fmt="o",
        ms=marker_size,
        mec="white",
        mew=0.5,
        lw=1,
        label=label,
        zorder=3,
    )


def _bands(data):
    labels, counts = np.unique(data["band"], return_counts=True)
    return labels[np.argsort(-counts, kind="stable")]


def _raw(fig, meta, data):
    keep = data["valid"]
    if not keep.any():
        flagged = np.count_nonzero(data["quality"])
        _empty(
            fig.subplots(),
            f"No usable measurements in {len(keep):,} exposures\n\n"
            f"{flagged:,} quality flags    ·    {len(keep) - flagged:,} other invalid rows",
        )
        return
    bands = _bands({"band": data["band"][keep]})
    axes = fig.subplots(min(3, len(bands)), 1, squeeze=False, sharex=True)[:, 0]
    x, xlabel = _offset(data["time"][keep], meta["time_system"])
    for ax, name in zip(axes, bands):
        mask = data["band"][keep] == name
        _observations(ax, x[mask], data["flux"][keep][mask], data["error"][keep][mask])
        ax.set(
            title=f"{_label(name, 18)}  ·  {mask.sum():,} usable exposures",
            ylabel=f"{meta['flux_kind'].capitalize()} flux",
        )
    axes[-1].set_xlabel(xlabel)
    if len(bands) > 3:
        axes[0].set_title(
            axes[0].get_title(loc="left")
            + f"  ·  Three most sampled of {len(bands)} bands"
        )


def _depths(ax, signal):
    events = [
        e
        for e in signal.get("events", [])
        if e.get("depth") is not None and e.get("cycle") is not None
    ]
    if not events:
        _empty(ax, "No individual depth estimates")
        return
    x = np.array([e["cycle"] for e in events])
    y = np.array([e["depth"] for e in events]) * 1e6
    err = np.array([e.get("depth_err") for e in events], dtype=float) * 1e6
    has_error = np.isfinite(err) & (err >= 0)
    if y.min() < 0 < y.max():
        ax.axhline(0, lw=0.8, color=MUTED, ls=":")
    if signal.get("depth") is not None:
        ax.axhline(signal["depth"] * 1e6, lw=1.5, color=ORANGE, label="Joint depth")
    for parity, color, label in ((0, TEAL, "Even"), (1, PURPLE, "Odd")):
        mask = x % 2 == parity
        if mask.any():
            ok = mask & has_error
            ax.errorbar(
                x[ok], y[ok], yerr=err[ok], fmt="none", color=color, lw=1, capsize=2
            )
            ax.scatter(x[mask], y[mask], c=color, s=22, linewidths=0, label=label)
    ax.set(title="Depth by event", xlabel="Cycle", ylabel="Depth (ppm)")
    ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=7))
    ax.margins(x=0.08, y=0.2)
    ax.legend(ncol=3, handlelength=1, columnspacing=0.8)


def _transit(fig, meta, data, detail):
    s = meta["signal"]
    time = data["time"]
    y = (data["flux"] - 1) * 100
    error = data["error"] * 100
    model = (data["model"] - 1) * 100
    p, duration = s.get("period_days"), s["duration_hours"]
    dt = time - s["epoch"]
    cycle = np.floor(dt / p + 0.5).astype(int) if p else np.zeros(len(dt), dtype=int)
    hours = (dt - cycle * (p or 0)) * 24
    width = min(duration * 1.6, 12 * p) if p else duration * 1.6
    limits = (-width, width)
    grid = fig.add_gridspec(2, 2)
    band = _label(data["band"][0], 16)

    def close_up(ax, select, title):
        mask = select & (np.abs(hours) <= width)
        ax.set(
            title=title,
            xlabel="Hours from center",
            ylabel="Flux change (%)",
            xlim=limits,
        )
        if not mask.any():
            ax.text(
                0.5, 0.5, "No samples", transform=ax.transAxes, ha="center", color=MUTED
            )
            return
        x, flux, e = hours[mask], y[mask], error[mask]
        _observations(ax, x, flux, e, faint=len(x) >= 50)
        _bin(ax, x, flux, e, limits)
        _fit(ax, x, model[mask])
        ax.legend(ncol=2)

    if p and detail:
        even = fig.add_subplot(grid[0, 0])
        odd = fig.add_subplot(grid[0, 1], sharey=even, sharex=even)
        close_up(even, cycle % 2 == 0, "Even cycles")
        close_up(odd, cycle % 2 == 1, "Odd cycles")
        ax = fig.add_subplot(grid[1, :])
        phase = (hours / (24 * p) + 0.25) % 1.0 - 0.25
        _observations(ax, phase, y, error, faint=len(time) >= 100)
        _bin(ax, phase, y, error, (-0.25, 0.75), bins=100)
        _fit(ax, phase, model)
        secondary = (s.get("vetting") or {}).get("secondary_phase")
        if secondary is not None:
            ax.axvline(
                (secondary + 0.25) % 1 - 0.25,
                ls="--",
                lw=1.4,
                color=PURPLE,
                label="Secondary test",
            )
        ax.set(
            title=f"Full phase  ·  {band}",
            xlabel="Orbital phase",
            xlim=(-0.25, 0.75),
            ylabel="Flux change (%)",
        )
        ax.legend(ncol=3)
        return

    if detail:
        close_up(
            fig.add_subplot(grid[0, :]), np.ones(len(y), bool), f"Event  ·  {band}"
        )
        ax = fig.add_subplot(grid[1, :])
        _residual(ax, hours, data, np.abs(hours) <= width, "Model residuals")
        ax.set(xlabel="Hours from center", xlim=limits)
        return

    full = fig.add_subplot(grid[0, :])
    x, xlabel = _offset(time, meta["time_system"])
    _observations(full, x, y, error)
    _fit(full, x, model)
    full.set(
        title=f"Detrended photometry  ·  {band}",
        ylabel="Flux change (%)",
        xlabel=xlabel,
    )
    if p:
        close_up(fig.add_subplot(grid[1, 0]), np.ones(len(y), bool), "Folded transit")
        _depths(fig.add_subplot(grid[1, 1]), s)
    else:
        close_up(fig.add_subplot(grid[1, :]), np.ones(len(y), bool), "Event")


def _residual(ax, x, data, mask, title, *, legend=True):
    ax.set(title=title, ylabel="Residual (σ)")
    if not np.any(mask & np.isfinite(data["model"])):
        _empty(ax, title + " · No fitted samples")
        return
    ax.axhspan(-1, 1, facecolor="#DEEAF2", zorder=0)
    ax.axhline(0, lw=0.9, color=MUTED)
    alternate = any(
        k in data and np.isfinite(data[k][mask]).any() for k in ("binary", "parallax")
    )
    for key, color, label, marker in (
        ("model", ORANGE if alternate else TEAL, "Single lens", "o"),
        ("binary", PURPLE, "Binary lens", "x"),
        ("parallax", INK, "Parallax", "+"),
    ):
        if key not in data or not np.isfinite(data[key][mask]).any():
            continue
        residual = (data["flux"][mask] - data[key][mask]) / data["error"][mask]
        _observations(
            ax,
            x[mask],
            residual,
            color=color,
            label=label if alternate else None,
            marker=marker,
        )
    if alternate and legend:
        ax.legend(ncol=3)


def _lensing(fig, meta, data, detail):
    s = meta["signal"]
    time = data["time"]
    x, xlabel = _offset(time, meta["time_system"])
    bands = _bands(data)
    first = s.get("primary_band") or bands[0]
    anomalies = sorted(
        (a for a in s.get("anomalies", []) if a.get("epoch") is not None),
        key=lambda a: -abs(a.get("snr") or 0),
    )
    highlight = anomalies[0] if anomalies else {}
    if detail:
        chosen = [first] + [b for b in bands if b != first]
        axes = fig.subplots(
            min(3, len(chosen)) + 1,
            1,
            squeeze=False,
            height_ratios=[1] * min(3, len(chosen)) + [1.45],
        )[:, 0]
        for i, (ax, name) in enumerate(zip(axes[:-1], chosen)):
            suffix = (
                f"  ·  Three of {len(chosen)} bands"
                if i == 0 and len(chosen) > 3
                else ""
            )
            _residual(
                ax,
                x,
                data,
                data["band"] == name,
                _label(name, 16) + suffix,
                legend=i == 0,
            )
            ax.set_xlim(x.min() - np.ptp(x) * 0.025, x.max() + np.ptp(x) * 0.025)
            if ax is axes[-2]:
                ax.set_xlabel(xlabel)
            else:
                ax.tick_params(labelbottom=False)
        center = highlight.get("epoch", s["epoch"])
        offset = (time - center) * 24
        width = 1.5 * (highlight.get("duration_hours") or s["duration_hours"])
        name = highlight.get("band") or first
        title = "Strongest residual feature" if highlight else "Event center"
        select = (data["band"] == name) & (np.abs(offset) <= width)
        _residual(
            axes[-1],
            offset,
            data,
            select,
            f"{title}  ·  {_label(name, 16)}",
            legend=False,
        )
        axes[-1].set(
            xlabel=f"Hours from {center:.7f} {meta['time_system']}",
            xlim=(-width, width),
        )
        return

    ax, residual = fig.subplots(2, 1, sharex=True, height_ratios=[1.8, 1])
    use = data["band"] == first
    ax.set(
        title=f"Event profile  ·  {_label(first, 16)}",
        ylabel=f"{s.get('flux_kind', meta['flux_kind']).capitalize()} flux",
    )
    _observations(ax, x[use], data["flux"][use], data["error"][use])
    _fit(ax, x[use], data["model"][use], "Single lens")
    if "binary" in data:
        _fit(ax, x[use], data["binary"][use], "Binary lens", PURPLE, "--")
    if "parallax" in data:
        _fit(ax, x[use], data["parallax"][use], "Parallax", INK, ":")
    if np.isfinite(data["model"][use]).any():
        ax.legend(ncol=3)
    _residual(residual, x, data, use, "Model residuals")
    residual.set_xlabel(xlabel)
    for a in anomalies[:5]:
        if a.get("band", first) != first or not a.get("duration_hours"):
            continue
        mid = a["epoch"] - np.floor(time.min())
        half = a["duration_hours"] / 48
        for axis in (ax, residual):
            axis.axvspan(mid - half, mid + half, alpha=0.14, color=ORANGE, lw=0)


def _pixels(fig, meta, stamps):
    location = meta["context"].get("localization") or {}
    partial = location.get("stamp_kind") == "variation"
    if partial:
        location = location.get("variation") or {}
    d, e = stamps["difference"], stamps["error"]
    snr = np.divide(
        d, e, out=np.full_like(d, np.nan, dtype=float), where=np.isfinite(e) & (e > 0)
    )
    ny, nx = d.shape
    panels = (
        ("Fainter sample" if partial else "Reference", stamps["reference"]),
        ("Brighter − fainter" if partial else "Event difference", d),
        ("Difference / error", snr),
    )
    axes = fig.subplots(1, 3, sharey=True)
    for j, (ax, (label, stamp)) in enumerate(zip(axes, panels)):
        ax.grid(False)
        ax.set(title=label, xlabel="Δx (pixel)")
        finite = stamp[np.isfinite(stamp)]
        if not len(finite):
            _empty(ax, label + " unavailable")
            continue
        bound = np.max(np.abs(finite)) or 1
        im = ax.imshow(
            stamp,
            origin="lower",
            cmap="RdBu_r" if j else "viridis",
            interpolation="nearest",
            extent=(-nx / 2, nx / 2, -ny / 2, ny / 2),
            vmin=-bound if j else None,
            vmax=bound if j else None,
        )
        fig.colorbar(
            im,
            ax=ax,
            orientation="horizontal",
            shrink=0.94,
            pad=0.14,
            aspect=28,
            label="σ" if j == 2 else "Flux",
        )
        for color, lw in (("black", 3.2), ("white", 1.5)):
            ax.plot(0, 0, marker="+", color=color, ms=14, mew=lw)
        if (
            j
            and location.get("dx_px") is not None
            and location.get("dy_px") is not None
        ):
            for color, lw in (("black", 3), ("#FEE979", 1.5)):
                ax.plot(
                    location["dx_px"],
                    location["dy_px"],
                    marker="o",
                    color=color,
                    mfc="none",
                    ms=17,
                    mew=lw,
                )
        ax.set_xlim(-nx / 2, nx / 2)
        ax.set_ylim(-ny / 2, ny / 2)
        for axis in (ax.xaxis, ax.yaxis):
            axis.set_major_locator(MaxNLocator(integer=True, nbins=5))
    axes[0].set_ylabel("Δy (pixel)")


def _field(fig, chart):
    points = chart["points"]
    left, right = fig.subplots(1, 2)
    full = max(
        1.0,
        max(max(abs(p["east_arcsec"]), abs(p["north_arcsec"])) for p in points) * 1.12,
    )
    nearby = [p for p in points if p["role"] != "neighbor"]
    separation = [np.hypot(p["east_arcsec"], p["north_arcsec"]) for p in nearby]
    zoom = min(
        full / 2,
        max(0.25, min(0.8, 1.35 * min([r for r in separation if r > 0.18], default=0))),
    )
    for ax, size, name in (
        (left, full, "Catalog field"),
        (right, zoom, "Target vicinity"),
    ):
        ax.set_aspect("equal", adjustable="box")
        ax.set(
            title=name, xlabel="East offset (arcsec)", ylabel="North offset (arcsec)"
        )
        ax.set_xlim(size, -size)
        ax.set_ylim(-size, size)
        ax.grid(True, axis="both")
        ax.xaxis.set_major_locator(MaxNLocator(nbins=6))
        ax.yaxis.set_major_locator(MaxNLocator(nbins=6))
        labels = []
        for code, marker, color, area, description in (
            ("neighbor", "o", MUTED, 35, "Neighbor"),
            ("host", "o", TEAL, 160, "Possible host"),
            ("report", "D", ORANGE, 110, "Prior report"),
            ("event", "s", PURPLE, 95, "Difference center"),
            ("variation", "s", PURPLE, 95, "Partial change"),
        ):
            group = [p for p in points if p["role"] == code]
            if not group:
                continue
            selected = [
                p
                for p in group
                if max(abs(p["east_arcsec"]), abs(p["north_arcsec"])) < size
            ]
            if not selected:
                continue
            ax.scatter(
                [p["east_arcsec"] for p in selected],
                [p["north_arcsec"] for p in selected],
                s=area,
                marker=marker,
                facecolors="none" if code != "neighbor" else "#BFCFD7",
                edgecolors=color,
                label=description,
                linewidths=1.9 if code != "neighbor" else 0.9,
                zorder=3,
            )
            if code == "report":
                labels.extend(selected)
        ax.plot(
            0,
            0,
            marker="+",
            ms=15,
            mew=1.8,
            color=INK,
            linestyle="none",
            label="Target",
            zorder=4,
        )
        if ax is right and labels:
            point = min(
                labels, key=lambda p: np.hypot(p["east_arcsec"], p["north_arcsec"])
            )
            x, y = point["east_arcsec"], point["north_arcsec"]
            ax.annotate(
                _label(point["name"], 31),
                (x, y),
                xytext=(0.5, 0.9 if y >= 0 else 0.1),
                textcoords="axes fraction",
                ha="center",
                va="center",
                fontsize=9,
                color=ORANGE,
                weight="semibold",
                bbox=dict(
                    boxstyle="round,pad=0.3",
                    edgecolor="none",
                    facecolor="white",
                    alpha=0.94,
                ),
                arrowprops=dict(arrowstyle="-", color=ORANGE, lw=1.0, shrinkB=7),
            )
    left.legend(loc="best", borderpad=0.65, ncol=2, fontsize=8.6)


def _history(fig, spec, data):
    """Plot only accepted historical Ks measurements on their original clock."""
    folds = []
    if "measured_phase" in data:
        hours = spec["measured_period_days"] * 24
        folds.append(("measured_phase", f"Strongest historical peak  ·  {hours:.6g} h"))
    if "binary_phase" in data:
        comparison = spec["comparison"]
        name = _label(comparison.get("name") or "Catalog binary", 25)
        folds.append(
            ("binary_phase", f"{name}  ·  {comparison['period_days'] * 24:.7g} h")
        )
    grid = fig.add_gridspec(2 if folds else 1, len(folds) or 1)
    top = fig.add_subplot(grid[0, :])
    n, groups = len(data["mag"]), len(data["grouped_mag"])

    def samples(ax, key):
        ax.scatter(
            data[key],
            data["mag"],
            s=12,
            color=TEAL,
            linewidths=0,
            alpha=0.46,
            label=f"Accepted epochs ({n:,})",
            zorder=2,
        )
        ax.errorbar(
            data["grouped_" + key],
            data["grouped_mag"],
            yerr=data["grouped_error_mag"],
            color=PURPLE,
            fmt="o",
            ms=3.3,
            alpha=0.75,
            lw=0.8,
            label=f"Night groups ({groups:,})",
            zorder=3,
        )
        ax.set_ylabel("Ks magnitude")
        ax.margins(x=0.025, y=0.12)

    samples(top, "time_mjd")
    top.set_title("VIRAC2 observations")
    top.set_xlabel("Observation date (MJD as published)")
    top.invert_yaxis()
    top.legend(ncol=2)
    for i, (key, title) in enumerate(folds):
        ax = fig.add_subplot(grid[1, i], sharey=top)
        samples(ax, key)
        if groups >= 36:
            _bin(
                ax,
                data["grouped_" + key],
                data["grouped_mag"],
                data["grouped_error_mag"],
                (0, 1),
                color=ORANGE,
                label="Binned groups",
                bins=12,
                marker_size=5.5,
            )
        ax.set_title(title)
        axis = (
            "Historical phase"
            if key == "measured_phase"
            else "Phase at published binary period"
        )
        ax.set(xlabel=axis, xlim=(-0.015, 1.015))
        ax.set_xticks(np.linspace(0, 1, 6))


def _ogle(fig, meta):
    """Compare a *possible* blend with the observed Roman flux at native epochs."""
    record = meta["context"]["ogle"]
    rows = sorted(record["samples"], key=lambda r: r["time"])
    time, flux, error, pred, catalog = (
        np.asarray([r.get(k) for r in rows], dtype=float)
        for k in ("time", "observed", "error", "predicted", "catalog_prediction")
    )
    method = record.get("selected_model")
    chosen = next(
        (r for r in record.get("models") or [] if r.get("method") == method), {}
    )
    timing = {
        "catalog": "Saved VizieR ephemeris",
        "linear": "Linear drift",
        "recent_linear": "Recent linear drift",
        "quadratic": "Quadratic drift",
    }.get(method, "Optical timing")

    def finite(x):
        return isinstance(x, (float, int)) and np.isfinite(x)

    seasons = [
        r
        for r in record.get("seasons") or []
        if finite(r.get("year")) and finite(r.get("offset_minutes"))
    ]
    scores = [
        (label, value)
        for label, value in (
            ("I-band template", chosen.get("omitted_visit_rms_fraction")),
            ("Constant flux", record.get("constant_omitted_rms_fraction")),
            ("Linear trend", record.get("linear_omitted_rms_fraction")),
            ("Quadratic trend", record.get("quadratic_omitted_rms_fraction")),
        )
        if finite(value) and value >= 0
    ]
    # Simple Roman trends are distinct from the optical timing models.
    diagnostics = bool(seasons) + (len(scores) >= 2)
    ratios = [2.1, 1.05, 1.75] if diagnostics else [2.0, 1.0]
    grid = fig.add_gridspec(len(ratios), max(1, diagnostics), height_ratios=ratios)
    main = fig.add_subplot(grid[0, :])
    residual = fig.add_subplot(grid[1, :], sharex=main)
    if np.ptp(time) <= 2:
        x = (time - time[0]) * 24
        xlabel = f"Hours from first sample (BJD_TDB {time[0]:.7f})"
    else:
        x, xlabel = _offset(time, "BJD_TDB")
    name = _label(meta["source"]["source_id"], 22)
    band = _label(record.get("band") or "photometry", 12)
    counts = f"{len(rows):,} samples"
    if record.get("visits"):
        counts += f" in {record['visits']} visits"
    main.set(title=f"Roman {band}  ·  {name}  ·  {counts}", ylabel="Flux / median")
    main.tick_params(labelbottom=False)
    main.errorbar(
        x,
        flux,
        yerr=error,
        color=TEAL,
        fmt="o",
        ms=4.7,
        lw=1,
        mec="white",
        mew=0.5,
        zorder=5,
        label="Roman",
    )
    _fit(main, x, pred, timing)
    if method != "catalog" and np.isfinite(catalog).any():
        _fit(main, x, catalog, "Saved VizieR ephemeris", PURPLE, "--")
        main.scatter(
            x,
            catalog,
            s=14,
            marker="s",
            facecolors="none",
            edgecolors=PURPLE,
            lw=0.8,
            zorder=4,
        )
    main.legend(ncol=3, handlelength=2.2)
    main.margins(x=0.035, y=0.21)
    residual.axhline(0, color=MUTED, lw=1, ls="--")
    residual.errorbar(
        x, (flux - pred) * 100, yerr=error * 100, fmt="o", ms=3.8, lw=0.9, color=TEAL
    )
    residual.set(ylabel="Residual (%)", xlabel=xlabel)
    if seasons:
        ax = fig.add_subplot(grid[2, 0])
        ax.axhline(0, color=MUTED, lw=1, ls="--")
        ax.scatter(
            [r["year"] for r in seasons],
            [r["offset_minutes"] for r in seasons],
            color=PURPLE,
            s=32,
            lw=0,
            zorder=3,
        )
        ax.set(
            title="OGLE-IV primary timing",
            ylabel="Offset from VizieR (min)",
            xlabel="Optical season",
        )
        ax.xaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
        if len(seasons) == 1:
            ax.set_xticks([seasons[0]["year"]])
        ax.margins(x=0.055, y=0.12)
    if len(scores) >= 2:
        ax = fig.add_subplot(grid[2, -1])
        ax.grid(False)
        ax.grid(axis="x")
        values = [100 * v for _, v in scores]
        bars = ax.barh(
            [label for label, _ in scores],
            values,
            height=0.57,
            color=[
                ORANGE if name == "I-band template" else MUTED for name, _ in scores
            ],
        )
        ax.bar_label(
            bars, labels=[f"{value:.3g}" for value in values], padding=4, fontsize=9
        )
        ax.invert_yaxis()
        ax.set(
            xlim=(0, 1.25 * (max(values) or 1)),
            title="One Roman visit omitted at a time",
            xlabel="RMS error (% of median flux)",
        )


def render(
    meta, curve, analysis, kind="overview", stamps=None, *, history=None, dpi=124
):
    """Render a figure from published arrays without re-running a search."""
    s = meta.get("signal") or {}
    family = s.get("kind")
    pixels = kind == "pixels"
    title = "Pixel localization" if pixels else _LABELS.get(family, "Input photometry")
    if (
        not pixels
        and (s.get("vetting") or {}).get("status") == "unresolved_variability"
    ):
        title = "Unresolved brightness variation"
    source = _label(meta["source"]["source_id"], 38)
    status = meta["data_kind"].upper()
    if family:
        status += "  /  UNVALIDATED"
    if kind == "ogle":
        record = meta["context"]["ogle"]
        title = "OGLE-IV I-band template"
        source = _label(record.get("name") or "Optical comparison", 32)
        status = meta["data_kind"].upper() + "  /  POSSIBLE BLEND"
        note = "Timing chosen using OGLE alone. Flux offset and scale fitted to Roman.   ·   OGLE / Soszyński et al. (2016), Acta Astron. 66, 405"
    elif kind == "field":
        title = "Source positions"
        epoch = meta["sky_map"].get("comparison_jyear")
        year = (
            f"J{epoch:.3f}" if isinstance(epoch, (float, int)) else "Epoch unspecified"
        )
        note = f"{year}   ·   Motion applied where known. Symbols are not to scale. Reports may refer to the same source."
    elif kind == "history":
        spec = meta["history_plot"]
        title = "Historical Ks photometry"
        source = "VIRAC2 " + _label(spec["source_id"], 26)
        status = "COUNTERPART UNVERIFIED"
        if meta["data_kind"] == "synthetic":
            status = "SYNTHETIC  /  " + status
        if "binary_phase" in history or "measured_phase" in history:
            note = f"Phase zero = first accepted MJD {spec['origin_mjd']:.6f}. No phase transfer between surveys."
            if len(history["grouped_mag"]) >= 36:
                note += " Orange points show binned night groups."
        else:
            note = "Published VIRAC2 dates and magnitudes. No period selected."
    elif pixels:
        loc = meta["context"].get("localization") or {}
        bright = loc.get("brightening", family in ("microlensing", "short_lens"))
        note = f"Positive difference = {'brightening' if bright else 'dimming'}   ·   Cross = target"
        if loc.get("stamp_kind") == "variation":
            title = "Partial brightness change"
            note = "Model-selected brightness groups. No baseline measured.   ·   Cross = target"
            loc = loc.get("variation") or {}
        if loc.get("dx_px") is not None:
            note += "   ·   Ring = measured center"
    elif not analysis:
        note = (
            meta.get("model_note")
            or "Input flux in native units. Quality-flagged and invalid rows are excluded."
        )
    elif family in ("transit", "single_dip"):
        note = "Exposure samples and model. Bins use inverse-variance weights. Depth is positive for dimming."
        if not s.get("period_days") and kind == "events":
            note = "Residual = (data − model) / detrended error. Shading around zero spans ±1σ."
    else:
        note = "Residual = (data − model) / effective error. Shading around zero spans ±1σ."
        if s.get("anomalies") and kind == "overview":
            note += " Orange regions mark residual features."
    height = (
        5.9
        if pixels
        else (
            9.3
            if analysis and kind == "residuals" and len(_bands(analysis)) >= 3
            else 7.1
        )
    )
    if kind == "ogle":
        height = 8.85
    # A long-lived worker may have rendered other plots under a global theme.
    # Start from Matplotlib defaults, just as a clean evidence replay does.
    with _LOCK, style.context(_STYLE, after_reset=True):
        fig = Figure(figsize=(12, height), dpi=dpi, layout="constrained")
        try:
            FigureCanvasAgg(fig)
            fig.get_layout_engine().set(
                rect=(0.015, 0.075, 0.97, 0.803), w_pad=0.10, h_pad=0.11
            )
            heading = fig.text(
                0.028,
                0.949,
                f"{title}   ·   {source}",
                fontsize=14,
                weight="semibold",
                va="center",
            )
            badge = fig.text(
                0.972,
                0.949,
                status,
                ha="right",
                va="center",
                color=ORANGE,
                fontsize=10,
                weight="bold",
            )
            renderer = fig.canvas.get_renderer()
            boundary = badge.get_window_extent(renderer).x0 - 0.03 * fig.bbox.width
            while heading.get_window_extent(renderer).x1 > boundary and len(source) > 6:
                source = _label(source, len(source) - 3)
                heading.set_text(f"{title}   ·   {source}")
            fig.text(
                0.028, 0.033, _label(note, 138), fontsize=9.5, color=MUTED, va="center"
            )
            if kind == "ogle":
                _ogle(fig, meta)
            elif kind == "field":
                _field(fig, meta["sky_map"])
            elif kind == "history":
                _history(fig, spec, history)
            elif pixels:
                _pixels(fig, meta, stamps)
            elif not analysis and kind != "overview":
                _empty(fig.subplots(), "No model samples to display")
            elif not analysis:
                _raw(fig, meta, curve)
            elif family in ("transit", "single_dip"):
                _transit(fig, meta, analysis, kind == "events")
            else:
                _lensing(fig, meta, analysis, kind == "residuals")
            out = io.BytesIO()
            fig.canvas.print_png(out, metadata={"Software": "Roman evidence"})
            return out.getvalue()
        finally:
            fig.clear()
