"""Cull clear failures, preserving the strongest fallback for user review."""
import math
import statistics


def screen_candidates(stars, measurements):
    points = measurements["points"]
    aligned = [point for point in points if not any(
        star.get("error", "").startswith("Field tracking unavailable:") for star in point["stars"])]
    # Poor field alignment is inconclusive evidence about individual stars.
    if len(aligned) < 5 or len(aligned) < .8 * len(points):
        return list(stars), [], ["Across-frame screening was inconclusive. Candidates were retained; tracking failure is not evidence that a star is bad."]
    accepted, rejected = [], []
    for index, candidate in enumerate(stars):
        samples = [point["stars"][index] for point in aligned]
        unavailable = sum("error" in sample for sample in samples)
        saturated = sum(sample.get("saturated") is True for sample in samples)
        reason = None
        if unavailable > len(samples) / 2:
            reason = f"Unmeasurable in {unavailable}/{len(samples)} tracked frames"
        elif saturated > len(samples) / 2:
            reason = f"Saturated in {saturated}/{len(samples)} tracked frames"
        elif unavailable + saturated > len(samples) / 2:
            reason = f"Unmeasurable or saturated in {unavailable + saturated}/{len(samples)} tracked frames"
        if reason:
            rejected.append({"label": candidate["label"], "pixel": candidate["pixel"], "reason": reason})
        else:
            accepted.append(candidate)
    if accepted or not stars:
        return accepted, rejected, []
    # Prefer unsaturated measured coverage, then signal, when every candidate
    # fails. Retention is explicit and does not turn a failure into a good star.
    def rank(index):
        samples = [point["stars"][index] for point in aligned]
        usable = [sample for sample in samples if "error" not in sample and sample.get("saturated") is not True
                  and isinstance(sample.get("flux"), (int, float)) and math.isfinite(sample["flux"]) and sample["flux"] > 0]
        snrs = [sample["snr"] for sample in usable if isinstance(sample.get("snr"), (int, float)) and math.isfinite(sample["snr"])]
        return len(usable), statistics.median(snrs) if snrs else stars[index].get("snr", 0)
    best = max(range(len(stars)), key=rank)
    fallback = {**stars[best], "reasons": [*stars[best].get("reasons", []), "Best available fallback; across-frame checks failed"]}
    reason = next(item["reason"] for item in rejected if item["pixel"] == fallback["pixel"])
    return [fallback], [item for item in rejected if item["pixel"] != fallback["pixel"]], [
        f"No candidate passed across-frame checks. Kept {fallback['label']} as the best available fallback ({reason}). Review it before running; a retained fallback is not a quality endorsement."]
