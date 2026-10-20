"""Keep comparison quality advisory; guard only confirmed start-frame geometry."""


def screen_candidates(stars, measurements):
    points = measurements["points"]
    # EXOTIC initializes on the earliest retained frame, even when the user
    # selected stars on a later one. Prefer candidates present on that frame
    # before ranking coverage; an off-frame fallback cannot initialize a run.
    outside = [i for i, sample in enumerate(points[0]["stars"]) if sample.get("outside_frame") is True] if points else []
    if outside and len(outside) < len(stars):
        indices = [i for i in range(len(stars)) if i not in outside]
        projected = {"points": [{**point, "stars": [point["stars"][i] for i in indices]} for point in points]}
        retained, removed, warnings = _screen_candidates([stars[i] for i in indices], projected)
        return retained, [{"label": stars[i]["label"], "pixel": stars[i]["pixel"],
                           "reason": "Outside the earliest retained frame"} for i in outside] + removed, warnings
    retained, removed, warnings = _screen_candidates(stars, measurements)
    if outside:
        warnings = [*warnings, "No comparison is visible in the earliest retained frame. Select another comparison or exclude that frame before running."]
    return retained, removed, warnings


def _screen_candidates(stars, measurements):
    points = measurements["points"]
    aligned = [point for point in points if not any(
        star.get("error", "").startswith("Field tracking unavailable:") for star in point["stars"])]
    # Poor field alignment is inconclusive evidence about individual stars.
    if len(aligned) < 5 or len(aligned) < .8 * len(points):
        return list(stars), [], ["Across-frame screening was inconclusive. Candidates were retained; tracking failure is not evidence that a star is bad."]
    retained, warnings = [], []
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
            warnings.append(f"{candidate['label']}: {reason}. Retained for EXOTIC to evaluate.")
            retained.append({**candidate, "reasons": [*candidate.get("reasons", []), reason]})
        else:
            retained.append(candidate)
    return retained, [], warnings
