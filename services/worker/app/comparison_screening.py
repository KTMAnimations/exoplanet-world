"""comparison quality advisory, guard start frame"""


def mark_masked_comparisons(stars, candidates, measurements):
    """keep manual choices and identify masked apertures"""
    points = measurements.get("points", [])
    if len(points) < 5 or len(stars) < 3 or any(len(point["stars"]) != len(candidates) for point in points):
        return stars
    kept = {tuple(star["pixel"]) for star in stars}
    masked, reliable = set(), set()
    for i, candidate in enumerate(candidates):
        pixel = tuple(candidate["pixel"])
        if pixel not in kept:
            continue
        samples = [point["stars"][i] for point in points]
        if sum(sample.get("error") == "Nonfinite pixels in the aperture" for sample in samples) > len(points) / 2:
            masked.add(pixel)
        elif sum("error" not in sample and sample.get("flux", 0) > 0 and sample.get("saturated") is not True
                 for sample in samples) >= .8 * len(points):
            reliable.add(pixel)
    if not masked or len(reliable) < 2:
        return stars
    return [{**star, "masked_majority": True} if tuple(star["pixel"]) in masked else star for star in stars]


def screen_candidates(stars, measurements):
    points = measurements["points"]
    #exotic starts on earliest retained frame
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
    #poor alignment says nothing about single stars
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
