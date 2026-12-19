"""Plain-English reasons for a tutor to open the conversation with.

They describe what stands out about the student. They aren't the model's inner workings, and
they don't claim that any one of them causes a student to fail.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

NO_ACTIVITY = "No activity in the last two weeks"


def reasons(s: Mapping, class_mark: float | None = None) -> list[str]:
    out = []
    if s["active_days_14"] == 0:
        out.append(NO_ACTIVITY)
    if s["missed"] > 0:
        out.append(f"Missed {int(s['missed'])} of {int(s['due'])} assignments")
    mark = s["mark"]
    if mark is not None and not math.isnan(mark):
        if class_mark is not None and mark < class_mark - 10:
            out.append(f"Average mark {mark:.0f}, when the middle of the class has {class_mark:.0f}")
        elif mark < 40:
            out.append(f"Average mark {mark:.0f}")
    if s["active_days_14"] > 0:
        before, now = s["clicks_prev_14"], s["clicks_14"]
        if before >= 20 and now <= 0.5 * before:
            out.append(f"Activity down {1 - now / before:.0%} in two weeks")
        elif s["clicks_14_rank"] <= 0.2:
            out.append(f"Less active than {1 - s['clicks_14_rank']:.0%} of the class")
    if s["late"] > 0:
        out.append(f"{int(s['late'])} late assignment{'s' if s['late'] > 1 else ''}")
    if s["past_attempts"] > 0:
        out.append("Has taken this course before")
    if s["credits"] >= 120:
        out.append(f"Heavy load: {int(s['credits'])} credits")
    return out or ["Several small signs, none large on its own"]
