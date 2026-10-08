from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SelectOption:
    value: str
    label: str


def normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def choose_option(
    options: list[SelectOption],
    *,
    preferred_id: str | None,
    labels: list[str],
) -> SelectOption | None:
    usable = [option for option in options if option.value]
    if preferred_id:
        exact_id = next((option for option in usable if option.value == preferred_id), None)
        # Verified IDs are authoritative. A dependent dropdown may still contain
        # the previous site's equipment; never fall back to a different record.
        return exact_id
    if len(usable) == 1:
        return usable[0]

    desired = [normalize(label) for label in labels if normalize(label)]
    scored: list[tuple[int, SelectOption]] = []
    for option in usable:
        text = normalize(option.label)
        score = 0
        for label in desired:
            if text == label:
                score = max(score, 100)
            elif text in label or label in text:
                score = max(score, 60)
            else:
                tokens = [token for token in label.split() if len(token) > 3]
                score = max(score, sum(10 for token in tokens if token in text))
        scored.append((score, option))

    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored or scored[0][0] == 0:
        return None
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return None
    return scored[0][1]
