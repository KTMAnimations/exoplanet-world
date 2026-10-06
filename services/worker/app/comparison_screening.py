"""Filter clear across-frame failures without treating raw scatter as variability."""


def screen_candidates(stars, measurements):
    points = measurements["points"]
    aligned = [point for point in points if not any(
        star.get("error", "").startswith("Field tracking unavailable:") for star in point["stars"])]
    # Poor field alignment is inconclusive evidence about individual stars.
    if len(aligned) < 5 or len(aligned) < .8 * len(points):
        return [], [{"label": star["label"], "pixel": star["pixel"],
            "reason": "Across-frame screening was inconclusive"} for star in stars], []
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
    return accepted, rejected, []
