"""Application follow-up policy, kept separate from LEO's published thresholds."""
from __future__ import annotations

import math

VERSION = 1
POLICY = "two-transit-monitoring-1"
REASON = "Two transits; more observations needed"


def two_intact_transits(vetting):
    """Two observed events, both retained, with adequate post-filter significance.

    A weak pair, a single good event, or losing events to quality cuts does not
    qualify. Missing metrics are not evidence that either condition passed.
    """
    metrics, thresholds = vetting.get("metrics", {}), vetting.get("thresholds", {})
    values = [metrics.get("N_transit"), metrics.get("new_N_transit"),
              metrics.get("new_MES"), thresholds.get("MES")]
    if any(not isinstance(value, (int, float)) or not math.isfinite(value) for value in values):
        return False
    observed, retained, strength, minimum = values
    return observed == retained == 2 and minimum > 0 and strength >= minimum


def needs_update(result):
    return any(vetting.get("policy_version", 0) < VERSION and two_intact_transits(vetting)
               and any(c["test"] == "invalid_transits" and c["status"] == "concern" for c in vetting.get("checks", []))
               for candidate in result.get("candidates", []) if (vetting := candidate.get("vetting", {})))


def apply(vetting):
    """Retain LEO's verdict, but defer event-count-only rejection for follow-up."""
    changed = False
    if two_intact_transits(vetting):
        for check in vetting.get("checks", []):
            if check["test"] == "invalid_transits" and check["status"] == "concern":
                check.update(leo_status=check["status"], leo_description=check["description"],
                             status="needs_data", description=REASON, policy=POLICY)
                changed = True
    if changed:
        checks = vetting["checks"]
        # Other failures remain failures; this never awards a clean flux pass.
        vetting["status"] = "concern" if any(c["status"] == "concern" for c in checks) else "not_evaluated"
        if vetting["status"] == "not_evaluated":
            vetting["reason"] = REASON
    vetting["policy_version"] = VERSION
    return changed
