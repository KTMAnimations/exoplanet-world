"""One resumable experiment runner used by the CLI and private worker process."""
from __future__ import annotations

from dataclasses import replace
import csv
import io
import json
from pathlib import Path
import resource
import shutil
import time
import zipfile

from astropy.table import Table

from .adapter import EXAMPLE_OBJECT, RubinArchive, RubinError
from .benchmark import SCORE_POLICY, compare_at_false_alarm, control_curve, host_split, injection_truth, score, summarize
from .fixtures import demo_curve, demo_planet, demo_truth
from .models import ExperimentConfig, Target
from .science import fit_shape, normalize, prepare, search
from .storage import atomic_json, digest, file_hash, now, read_json, software


def policy(config):
    return {"search": config.search.model_dump(), "seed": config.seed, "release": config.release,
            "variant_snr_thresholds": config.variant_snr_thresholds,
            "injections_per_host": config.injections_per_host, "max_query_rows": config.max_query_rows, "score_policy": SCORE_POLICY,
            "variants": ["band_median", "band_linear"], "synthetic": config.mode == "demo",
            "targets": [t.model_dump() for t in config.targets]}


def save_curve(path, curve):
    table = Table(rows=curve.rows())
    temporary = path.with_suffix(".tmp.ecsv")
    table.write(temporary, format="ascii.ecsv", overwrite=True)
    temporary.chmod(0o600)
    temporary.replace(path)
    atomic_json(path.with_suffix(".json"), {**curve.metadata, "curve_sha256": file_hash(path)})


def plot(path, curve, result, config):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from .science import phase_distance
    data, flux, error, _ = normalize(curve, config)
    fig, axes = plt.subplots(3, 1, figsize=(10, 9), constrained_layout=True)
    colors = {"u": "#6366f1", "g": "#33995f", "r": "#d54b40", "i": "#ad4f91", "z": "#7053a2", "y": "#977526"}
    for band in sorted(set(data.band)):
        mask = data.band == band
        axes[0].errorbar(data.time[mask], flux[mask], yerr=error[mask], fmt=".", ms=3,
                         alpha=.65, color=colors[band], label=str(band), elinewidth=.4)
    axes[0].set(xlabel="BJD TDB − 2457000", ylabel="Relative flux")
    axes[0].legend(ncol=6, fontsize=8)
    if result["candidates"]:
        candidate = result["candidates"][0]
        phase = phase_distance(data.time, candidate["period"], candidate["epoch"]) * 24
        for band in sorted(set(data.band)):
            mask = data.band == band
            axes[1].errorbar(phase[mask], flux[mask], yerr=error[mask], fmt=".", ms=3,
                             color=colors[band], alpha=.65, elinewidth=.4)
        axes[1].axvspan(-candidate["duration_hours"] / 2, candidate["duration_hours"] / 2, color="gray", alpha=.12)
        axes[1].set(xlabel=f"Hours from transit center · P={candidate['period']:.6f} d", ylabel="Relative flux")
    overview = sorted(result["periodogram"])
    if overview:
        axes[2].plot([x[0] for x in overview], [x[1] for x in overview], ".", color="#298256", ms=2)
    axes[2].set(xlabel="Trial period (days) · strongest sample per frequency bin", ylabel="BLS formal depth S/N")
    fig.suptitle("SYNTHETIC SOFTWARE CHECK" if curve.metadata.get("synthetic") else "Rubin DP2 · unvalidated transit search")
    fig.savefig(path, dpi=120)
    plt.close(fig)
    path.chmod(0o600)


class Experiment:
    def __init__(self, directory, cache, plans, *, checkpoint=lambda *_: None, archive=None):
        self.directory, self.cache, self.plans = Path(directory), Path(cache), Path(plans)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.callback, self.archive = checkpoint, archive
        self.started = time.monotonic()
        self.initial_pause = read_json(self.directory / "clock.json", {}).get("paused_seconds", 0)

    def elapsed(self):
        paused = read_json(self.directory / "clock.json", {}).get("paused_seconds", 0) - self.initial_pause
        return time.monotonic() - self.started - max(0, paused)

    def progress(self, stage, detail=None):
        self.callback(stage, detail or {})
        if self.elapsed() > self.config.max_runtime_seconds:
            raise RubinError("Runtime allowance reached. Resume to continue from completed cases")
        atomic_json(self.directory / "progress.json", {"stage": stage, **(detail or {}), "updated_at": now()})

    def plan(self):
        config = self.config
        existing = read_json(self.directory / "plan.json")
        binding = {"policy": policy(config), "software": software()}
        if existing:
            if existing["binding"] != binding or existing["split"] != config.split:
                raise RubinError("This experiment's code or settings changed; create a new experiment")
            return existing
        if config.frozen_plan_sha256:
            frozen = read_json(self.plans / f"{config.frozen_plan_sha256}.json")
            if not frozen or digest(frozen) != config.frozen_plan_sha256 or frozen["binding"] != binding:
                raise RubinError("Frozen plan is missing or does not match the code, roster and search policy")
            plan = {**frozen, "split": config.split, "frozen_plan_sha256": config.frozen_plan_sha256}
            atomic_json(self.directory / "plan.json", plan)
            return plan
        targets = config.targets
        if config.mode == "demo":
            indices, counts = [], {"development": 0, "tuning": 0, "sealed": 0}
            for i in range(1000):
                split = host_split(f"synthetic-{i}", config.seed)
                if counts[split] < 2:
                    indices.append(i)
                    counts[split] += 1
                if all(n == 2 for n in counts.values()):
                    break
            positive = next(i for i in indices if host_split(f"synthetic-{i}", config.seed) == "development")
            targets = [Target(object_id=str(i + 1), host=f"synthetic-{i}", label="confirmed" if i == positive else "unlabelled",
                              **({k: v for k, v in demo_truth().items() if k in Target.model_fields} if i == positive else {}),
                              **({"timing_reference": "Synthetic BJD TDB fixture"} if i == positive else {})) for i in indices]
        elif config.mode == "smoke":
            targets = [Target(object_id=EXAMPLE_OBJECT, host="Official DP2 RR Lyrae example")]
        roster = []
        for index, target in enumerate(targets):
            self.progress("resolving_roster", {"completed": index, "total": len(targets)})
            item = {"target": target.model_dump()}
            try:
                if config.mode == "demo":
                    source = {"object_id": target.object_id, "synthetic": True}
                else:
                    source = self.archive.resolve(target)
                # Every signal and alias of a Rubin object stays in the same split.
                item.update(source=source, host=f"rubin:{source['object_id']}" if config.mode != "demo" else target.host)
            except RubinError as exc:
                item.update(error=str(exc), host=f"unresolved:{target.host}")
            item["split"] = host_split(item["host"], config.seed)
            roster.append(item)
        # Resolve catalogue aliases before defining denominators. A labelled
        # host must never also count as an unlabelled background control.
        labelled_hosts = {r["host"] for r in roster if "source" in r and r["target"]["label"] != "unlabelled"}
        unique, excluded = {}, []
        for item in roster:
            target = item["target"]
            if "source" not in item:
                # Unresolved entries remain explicit failures, not exclusions.
                unique[("unresolved", len(unique))] = item
                continue
            if target["label"] == "unlabelled" and item["host"] in labelled_hosts:
                excluded.append({**item, "reason": "Known labelled host excluded from the unlabelled cohort"})
                continue
            key = (item["host"], target["period"] if target["label"] != "unlabelled" else None)
            previous = unique.get(key)
            if previous is None:
                unique[key] = item
                continue
            if previous["target"]["label"] != target["label"]:
                raise RubinError(f"Conflicting reference labels for {item['host']} at period {target['period']}; reconcile the target roster")
            # Prefer the alias with more timing/shape information, without
            # inspecting photometry. Every excluded alias remains auditable.
            completeness = lambda entry: tuple(entry["target"][field] is not None for field in ("epoch_bjd_tdb", "duration_hours", "depth_ppm"))
            if completeness(item) > completeness(previous):
                unique[key], item = item, previous
            excluded.append({**item, "reason": "Duplicate canonical object and reference period"})
        plan = {"binding": binding, "roster": list(unique.values()), "excluded_roster": excluded, "split": config.split, "created_at": now(),
                "identity_policy": "Unique 2-arcsecond catalogue-position match; inspect proper motion and blending before scientific claims"}
        atomic_json(self.directory / "plan.json", plan)
        return plan

    def mark_opened(self, host):
        path = self.plans.parent / "exposures.json"
        seen = read_json(path, {})
        usages = seen.get(host, [])
        use = {"split": self.config.split, "mode": self.config.mode,
               "frozen_plan_sha256": self.config.frozen_plan_sha256}
        if self.config.split == "sealed" and any(
                u["split"] != "sealed" or u.get("frozen_plan_sha256") != self.config.frozen_plan_sha256 for u in usages):
            raise RubinError("This sealed host was already opened under another policy; it cannot be counted as held out")
        if use not in usages:
            seen[host] = [*usages, use]
            atomic_json(path, seen)

    def run(self, config: ExperimentConfig):
        self.config = config
        atomic_json(self.directory / "config.json", config.model_dump())
        if config.mode != "demo":
            self.archive = self.archive or RubinArchive(self.cache, checkpoint=self.progress)
            self.schema = self.archive.schema()
            atomic_json(self.directory / "schema.json", self.schema)
        plan = self.plan()
        selected = [r for r in plan["roster"] if r["split"] == config.split or config.mode in {"search", "smoke"}]
        # Ad-hoc searches are exploratory and cannot later be called sealed data.
        if config.mode == "search" and config.split == "sealed":
            raise RubinError("Sealed hosts may only be opened by the frozen benchmark")
        records, sources = [], {}
        for item in selected:
            sources.setdefault(item["host"], []).append(item)
        total_cases = sum(len(items) + (config.injections_per_host + 3 if config.mode in {"benchmark", "demo"} else 0)
                          for items in sources.values())
        variants = ["band_median", "band_linear"] if config.mode in {"benchmark", "demo"} else [config.search.detrending]
        completed = 0
        for host, items in sources.items():
            self.progress("retrieving_photometry", {"host": host, "completed": completed, "total": total_cases * len(variants)})
            curve, failure = None, items[0].get("error")
            host_key = digest(host)[:20]
            if not failure:
                self.mark_opened(host)
                try:
                    if config.mode == "demo":
                        curve = demo_planet(host, config.seed) if items[0]["target"]["label"] == "confirmed" else demo_curve(host, config.seed)
                    else:
                        rows, provenance = self.archive.lightcurve(items[0]["source"], self.schema, maxrec=config.max_query_rows)
                        source_path = self.directory / "sources" / f"{provenance['query']['query_sha256']}.ecsv"
                        source_path.parent.mkdir(exist_ok=True, mode=0o700)
                        if not source_path.exists():
                            shutil.copyfile(self.cache / provenance["query"]["query_sha256"] / "rows.ecsv", source_path)
                            source_path.chmod(0o600)
                        curve = prepare(rows, provenance)
                    save_curve(self.directory / f"curve-{host_key}.ecsv", curve)
                except RubinError as exc:
                    failure = str(exc)
            cases = [{"kind": i["target"]["label"], "truth": i["target"], "case": f"reference-{j}"}
                     for j, i in enumerate(items)]
            if config.mode in {"demo", "benchmark"}:
                cases += [{"kind": "injection", "case": f"injection-{j}",
                           "truth": injection_truth(host, j, config.seed, config.search)} for j in range(config.injections_per_host)]
                cases += [{"kind": k, "case": k, "truth": {}} for k in ("gaussian", "inverted", "night_sign_flip")]
            base_results = {}
            for case in cases:
                for variant in variants:
                    config_search = config.search.model_copy(update={"detrending": variant,
                        "snr_threshold": config.variant_snr_thresholds.get(variant, config.search.snr_threshold)})
                    key = digest([host, case["case"], variant])[:24]
                    path = self.directory / "cases" / f"{key}.json"
                    saved = read_json(path)
                    if saved:
                        records.append(saved)
                        completed += 1
                        continue
                    self.progress("running_cases", {"host": host, "case": case["case"], "variant": variant,
                                                     "completed": completed, "total": total_cases * len(variants)})
                    record = {**case, "host": host, "key": key, "variant": variant, "split": config.split,
                              "synthetic": config.mode == "demo", "state": "failed", "score": {}, "error": failure}
                    began = time.monotonic()
                    if curve is not None:
                        try:
                            altered = curve
                            if case["kind"] == "injection":
                                from .science import inject
                                altered = inject(curve, case["truth"])
                            elif case["kind"] in {"gaussian", "inverted", "night_sign_flip"}:
                                altered = control_curve(curve, case["kind"], config.seed, host)
                            # Published labels never enter search(). Multiple known
                            # planets on one host share the same blind search.
                            is_reference = case["case"].startswith("reference")
                            if is_reference and variant in base_results:
                                result = base_results[variant]
                            else:
                                result = search(altered, config_search, checkpoint=lambda stage, detail:
                                                self.progress(stage, {**detail, "host": host, "case": case["case"],
                                                                      "variant": variant, "completed": completed,
                                                                      "total": total_cases * len(variants)}))
                                if is_reference:
                                    if result["candidates"]:
                                        result["candidates"][0]["shape_fit"] = fit_shape(curve, result["candidates"][0], config_search)
                                    base_results[variant] = result
                            usable, _, _, _ = normalize(altered, config_search)
                            record.update(state="complete", error=None, score=score(result, case["truth"], usable, config_search),
                                          candidates=result["candidates"], normalization=result["normalization"],
                                          trials=result["trials"], grid=result["grid"], curve=f"curve-{host_key}.ecsv")
                            if is_reference and case["case"] == "reference-0":
                                figure_name = f"figure-{host_key}-{variant}.png"
                                plot(self.directory / figure_name, curve, result, config_search)
                                record["figure"] = figure_name
                        except RubinError as exc:
                            # Global runtime exhaustion is a resumable interruption,
                            # not an astronomical nondetection for every next case.
                            if self.elapsed() > config.max_runtime_seconds:
                                raise
                            record["error"] = str(exc)
                    record["runtime_seconds"] = time.monotonic() - began
                    atomic_json(path, record)
                    records.append(record)
                    completed += 1
        summary = {variant: summarize([r for r in records if r["variant"] == variant], seed=config.seed) for variant in variants}
        report = {"created_at": now(), "mode": config.mode, "synthetic": config.mode == "demo", "split": config.split,
                  "plan_sha256": digest(plan), "frozen_plan_sha256": config.frozen_plan_sha256,
                  "roster_count": len(plan["roster"]), "selected_hosts": len(sources),
                  "variants": summary, "cases": records, "software": software(),
                  "matched_false_alarm_comparisons": compare_at_false_alarm(records, seed=config.seed) if len(variants) == 2 else [],
                  "status": "complete_with_failures" if any(r["state"] == "failed" for r in records) else "complete",
                  "peak_rss_native_units": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                  "rss_note": "ru_maxrss is KiB on Linux and bytes on macOS; includes earlier work in this process",
                  "limitations": ["Synthetic checks do not measure Rubin accuracy" if config.mode == "demo" else
                                  "No field precision or confirmed planet claim follows from transit screening",
                                  "Visit-image source attribution remains unperformed",
                                  "Catalogue crossmatches require proper-motion and blend review",
                                  "Candidate labels and unlabelled stars are not truth-labelled negatives",
                                  "Gaussian-control false alarms are conditional on a simplified noise model"],
                  "empty_split": not bool(sources)}
        atomic_json(self.directory / "report.json", report)
        self.progress("complete", {"completed": completed, "total": total_cases * len(variants)})
        return report


def freeze(directory, plans):
    directory, plans = Path(directory), Path(plans)
    plan, report = read_json(directory / "plan.json"), read_json(directory / "report.json")
    if not plan or not report or report["split"] == "sealed" or report["mode"] not in {"demo", "benchmark"}:
        raise RubinError("Complete a development or tuning benchmark before freezing its policy")
    if report["empty_split"]:
        raise RubinError("Cannot freeze an experiment with no evaluated hosts")
    if plan["binding"]["software"] != software():
        raise RubinError("Software changed since this benchmark; run it again before freezing")
    seen = read_json(plans.parent / "exposures.json", {})
    if any(seen.get(item["host"]) for item in plan["roster"] if item["split"] == "sealed"):
        raise RubinError("A sealed host was already opened in this workspace; this roster cannot form a new sealed test")
    frozen = {"binding": plan["binding"], "roster": plan["roster"], "frozen_at": now(),
              "development_report_sha256": file_hash(directory / "report.json"),
              "identity_policy": plan.get("identity_policy"), "software": software()}
    key = digest(frozen)
    atomic_json(plans / f"{key}.json", frozen)
    atomic_json(directory / "freeze.json", {"sha256": key, "frozen_at": frozen["frozen_at"]})
    return key


def export(directory, *, output=None):
    """Export only allowlisted scientific files, never tokens, env or UWS URLs."""
    directory = Path(directory)
    buffer = output if output is not None else io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in ("config.json", "plan.json", "report.json", "freeze.json", "schema.json"):
            path = directory / name
            if path.is_file():
                archive.write(path, name)
        for pattern in ("curve-*.ecsv", "curve-*.json", "figure-*.png", "cases/*.json", "sources/*.ecsv"):
            for path in sorted(directory.glob(pattern)):
                if path.is_file() and not path.is_symlink():
                    archive.write(path, path.relative_to(directory))
        report = read_json(directory / "report.json", {})
        rows = report.get("cases", [])
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["host", "case", "kind", "variant", "split", "state", "recovered", "alias_recovered", "coverage_eligible", "error"])
        for row in rows:
            score_data = row.get("score", {})
            writer.writerow([row.get(k, "") for k in ("host", "case", "kind", "variant", "split", "state")] +
                            [score_data.get("recovered"), score_data.get("alias_recovered"),
                             (score_data.get("truth_coverage") or {}).get("eligible"), row.get("error")])
        archive.writestr("cases.csv", stream.getvalue())
    if output is None:
        return buffer.getvalue()
    buffer.seek(0)
