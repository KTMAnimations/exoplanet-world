"""One bounded, restartable search process; never imported into the EXOTIC runner."""
from __future__ import annotations

import csv
import json
import logging
import os
from pathlib import Path
import sys
import time

from .archive import ArchiveError, atomic_json, download_product, known_signals, select_products, star_details


def main(directory: Path):
    from .science import load_curve, search
    request = json.loads((directory / "job.json").read_text())
    def progress(percent, message, stage="searching"):
        atomic_json(directory / "progress.json", {"progress": percent, "message": message, "stage": stage, "updated_at": time.time()})
    if request.get('operation') == 'investigate':
        from .investigation_science import run
        run(directory, request, progress)
        return
    if request.get('operation') == 'recheck':
        from .recheck import run
        run(directory, request, progress)
        return
    if request.get("operation") == "followup":
        from .background_followup import run
        run(directory, request, progress)
        return
    if request.get("operation") == "pixels":
        from .pixels import pixel_review
        target, rank, sector = request["pixel_request"]
        progress(10, f"Requesting sector {sector} pixels from TESScut")
        try:
            result = json.loads((directory / f"result-{target}.json").read_text())
            review = pixel_review(result, rank, sector)
            atomic_json(directory / f"pixels-{target}-{rank}-{sector}.json", review)
            atomic_json(directory / "outcome.json", {"state": "complete", "message": "Pixel review ready"})
        except ArchiveError as exc:
            atomic_json(directory / "outcome.json", {"state": "complete", "message": "Search complete", "pixel_error": str(exc)})
        return
    errors = {}
    targets = request["targets"]
    for index, target in enumerate(targets):
        if (directory / f"result-{target}.json").exists():
            continue  # Resume only unfinished targets after a deployment/restart.
        def update(percent, message, stage="searching"):
            progress(int((index * 100 + percent) / len(targets)), f"TIC {target} · {message}", stage)
        try:
            update(2, "Finding public light curves", "finding")
            products = select_products(target, request["sectors"], request["source"])
            try:
                star = star_details([target]).get(target, {})
            except ArchiveError:
                star = {"ra": products[0].get("s_ra"), "dec": products[0].get("s_dec")}
            curves = []
            for offset, product in enumerate(products):
                update(5 + int(15 * offset / len(products)), f"Downloading sector {product['sequence_number']} · {product['provenance_name']}", "downloading")
                for attempt in range(2):
                    downloaded = download_product(product)
                    try:
                        curves.append(load_curve(downloaded, product, target))
                        break
                    except (OSError, ArchiveError):
                        downloaded.unlink(missing_ok=True)
                        if attempt:
                            raise
                        update(5 + int(15 * offset / len(products)), "Refreshing an unusable cached light curve", "downloading")
            update(23, "Checking TOIs, community candidates and confirmed planets", "catalogs")
            known = known_signals(target, request["sectors"])
            update(33, "Preparing light curve")
            result = search(curves, known, request, update)
            rows = result.pop("csv_data")
            csv_path = directory / f"curve-{target}.csv"
            with csv_path.with_suffix(".tmp").open("w") as stream:
                writer = csv.writer(stream)
                writer.writerow(result["columns"])
                writer.writerows(rows)
            os.replace(csv_path.with_suffix(".tmp"), csv_path)
            result.update(tic=target, star=star, known=known, products=[c["metadata"] for c in curves], created_at=time.time(), options={k: request[k] for k in ("period_min", "period_max", "trend_days", "mask_known", "source", "sectors")})
            update(90, "Generating Lightkurve figures and running LEO-Vetter flux tests", "vetting")
            from .reports import build_reports
            try:
                build_reports(directory, result)
            except Exception:
                logging.exception("Scientific report generation failed for %s", target)
                result["report_error"] = "Scientific reports could not be completed. The light curve and search evidence are saved."
            update(96, "Checking other observed sectors at the recorded transit times", "followup")
            from .followup import check_other_sectors
            try:
                check_other_sectors(directory, result)
                from .joint import add_joint_report
                update(98, 'Combining observations and checking period alternatives', 'followup')
                add_joint_report(directory, result)
            except Exception:
                logging.exception("Independent-sector measurements failed for %s", target)
                result["followup"] = {"status": "unavailable", "reason": "Additional-sector measurement could not finish"}
            atomic_json(directory / f"result-{target}.json", result)
        except (ArchiveError, ValueError) as exc:
            errors[target] = str(exc)
        except Exception:
            logging.exception("Discovery target %s failed", target)
            errors[target] = "This target could not be processed. Retry or contact support with the search ID."
        atomic_json(directory / "target-errors.json", errors)
    done = len(list(directory.glob("result-*.json")))
    atomic_json(directory / "outcome.json", {"state": "complete" if done else "failed", "message": f"{done} of {len(targets)} targets screened", "errors": errors})


if __name__ == "__main__":
    # Set by parent before imports, as BLAS reads thread limits at import time.
    if hasattr(os, "nice"):
        os.nice(10)
    if sys.platform == "linux":
        import resource
        from .limits import FILE_BYTES
        resource.setrlimit(resource.RLIMIT_AS, (3 * 1024**3, 3 * 1024**3))
        resource.setrlimit(resource.RLIMIT_CPU, (900, 920))
        resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_BYTES, FILE_BYTES))
    main(Path(sys.argv[1]))
