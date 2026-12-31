"""The rows an experiment's activation event is tested on (#2599).

``metric_window_world``'s builder with other users: twelve in control and
eleven in treatment, an activation event ``cart_view`` and a metric on
``purchase``. Seven of the control's users activate and five of the
treatment's; with the metric's 24-hour window four and three of those
convert, where without an activation event eight and six users would.

Each row says which wrong population it tells apart: one that counts a user
who never activated, an activation before the assignment, one tagged with
another variant, an exposure of the event's name, the last activation instead
of the first, or a window that still starts at the assignment.

``reference`` is a second statement of the rule, written from its description
and sharing no code with the application: plain Python over ``(name, tag,
time, value)`` tuples.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from backend.tests.integration import metric_window_world as mw
from backend.tests.integration.metric_window_world import (
    DAY,
    HOUR,
    MICROSECOND,
    SECOND,
    Row,
    Sent,
)

ACTIVATION = "cart_view"


def _seen(at, **fields) -> Sent:
    return Sent(at, event_type=ACTIVATION, event_name=ACTIVATION, value=0.0, **fields)


def _row(number: int, sent: Sequence[Sent], counts: bool, why: str, **fields) -> Row:
    arm = "control" if number % 2 else "treatment"
    return Row(f"u{number:02d}", arm, tuple(sent), counts, why, **fields)


#: ``counts``: a converting user with the activation event and the window.
ROWS: Tuple[Row, ...] = (
    _row(1, [_seen(HOUR), Sent(2 * HOUR)], True, "activates, then converts"),
    _row(2, [_seen(HOUR), Sent(3 * HOUR)], True, "activates, then converts"),
    _row(
        3,
        [Sent(HOUR, value=1000.0), _seen(2 * HOUR)],
        False,
        "converted before activating: in the population, not a converter",
    ),
    _row(
        4,
        [Sent(HOUR, value=1000.0), _seen(2 * HOUR), Sent(4 * HOUR)],
        True,
        "one purchase before activating and one after: only the second counts",
    ),
    _row(
        5,
        [_seen(-HOUR), Sent(HOUR)],
        False,
        "activated before the assignment only: not in the population",
    ),
    _row(6, [_seen(HOUR)], False, "activates and never converts"),
    _row(7, [_seen(HOUR), Sent(HOUR)], True, "both at one instant"),
    _row(8, [Sent(HOUR)], False, "converts and never activates"),
    _row(
        9,
        [_seen(HOUR), Sent(3 * HOUR), _seen(5 * HOUR)],
        True,
        "activates twice: the first is the start",
    ),
    _row(10, [], False, "assigned, and nothing else"),
    _row(11, [Sent(HOUR)], False, "converts and never activates"),
    _row(
        12,
        [_seen(-HOUR), Sent(HOUR), _seen(3 * HOUR)],
        False,
        "activates before the assignment and after it: starts at the second",
    ),
    _row(
        13,
        [_seen(HOUR, tag="treatment"), Sent(2 * HOUR)],
        False,
        "an activation tagged with the other variant",
    ),
    _row(14, [], False, "assigned, and nothing else"),
    _row(
        15,
        [_seen(SECOND / 5)],
        False,
        "activates in the second of the assignment, but earlier: counted",
        assigned=SECOND * 7 / 10,
    ),
    _row(
        16,
        [
            Sent(
                "2026-11-01T02:00:00-08:00",
                event_type=ACTIVATION,
                event_name=ACTIVATION,
                raw=True,
            ),
            Sent(6 * HOUR),
        ],
        True,
        "an activation stored as a legacy text with an offset (5 h after S)",
    ),
    _row(17, [_seen(HOUR), Sent(HOUR + DAY)], False, "exactly at the window's end"),
    _row(18, [], False, "assigned, and nothing else"),
    _row(
        19,
        [_seen(2 * HOUR), Sent(HOUR + DAY)],
        True,
        "25 h after the assignment, 23 h after activating",
    ),
    _row(20, [], False, "assigned, and nothing else"),
    _row(
        21,
        [Sent(HOUR, event_type="exposure", event_name=ACTIVATION), Sent(2 * HOUR)],
        False,
        "an exposure named like the activation event",
    ),
    _row(22, [Sent(2 * HOUR)], False, "converts and never activates"),
    _row(23, [], False, "assigned, and nothing else"),
)

#: What every view answers, worked out by hand from the rows above.
EXPECTED = {"control": {"n": 7, "converted": 4}, "treatment": {"n": 5, "converted": 3}}
#: The assigned users.
ASSIGNED = {"control": 12, "treatment": 11}
#: The same metric when the experiment has no activation event.
WITHOUT = {"control": {"n": 12, "converted": 8}, "treatment": {"n": 11, "converted": 6}}
#: Revenue per activated user inside the window: 10 a purchase, and never the
#: 1,000 of u03 and u04, spent before they activated.
REVENUE_MEANS = {"control": 40 / 7, "treatment": 30 / 5}


# ---------------------------------------------------------------------------
# The reference
# ---------------------------------------------------------------------------

#: ``(event name, variant tag, when, value)``.
Happened = Tuple[str, str, datetime, float]


@dataclass(frozen=True)
class History:
    """One user: their variant, when they were assigned, what they sent."""

    arm: str
    assigned: datetime
    sent: Tuple[Happened, ...]


def start_of(history: History, activation: Optional[str]) -> Optional[datetime]:
    """When the user starts to count, or None: never."""
    if activation is None:
        return history.assigned
    second = history.assigned - timedelta(microseconds=history.assigned.microsecond)
    times = sorted(
        at
        for name, tag, at, _ in history.sent
        if name == activation and tag == history.arm and at >= second
    )
    return times[0] if times else None


def reference(
    histories: Sequence[History],
    event: str,
    activation: Optional[str],
    window: Optional[int] = None,
    delay: int = 0,
) -> Dict[str, Tuple[int, int, float]]:
    """``arm -> (users, users who did the event, the sum of its values)``."""
    out = {"control": (0, 0, 0.0), "treatment": (0, 0, 0.0)}
    for history in histories:
        start = start_of(history, activation)
        if start is None:
            continue
        opens = start - timedelta(microseconds=start.microsecond)
        opens += timedelta(hours=delay)
        inside = [
            value
            for name, tag, at, value in history.sent
            if name == event
            and tag == history.arm
            and at >= opens
            and (window is None or at < start + timedelta(hours=delay + window))
        ]
        users, did, total = out[history.arm]
        out[history.arm] = (users + 1, did + bool(inside), total + sum(inside))
    return out


def random_histories(rng: random.Random, users: int, names: Sequence[str]) -> List:
    """Users whose events fall on and around every edge of the rule: before the
    assignment, in its second, repeated, at the instant of the activation, and
    a microsecond either side of a window counted from either."""
    histories = []
    for index in range(users):
        arm = rng.choice(("control", "treatment"))
        other = "treatment" if arm == "control" else "control"
        assigned = mw.S + timedelta(
            seconds=rng.randrange(7200),
            microseconds=rng.choice((0, 1, 500_000, 999_999)),
        )
        anchors = [assigned, assigned.replace(microsecond=0)]
        sent: List[Happened] = []
        for _ in range(rng.choice((0, 1, 1, 2, 3))):
            offset = rng.choice(
                (-HOUR, -MICROSECOND, 0 * SECOND, MICROSECOND, HOUR, 5 * HOUR)
            )
            at = rng.choice(anchors[:2]) + offset
            tag = arm if rng.random() < 0.85 else other
            sent.append((ACTIVATION, tag, at, 0.0))
            anchors.append(at)
        for _ in range(rng.randrange(5)):
            offset = rng.choice(
                (
                    -HOUR,
                    -MICROSECOND,
                    0 * SECOND,
                    MICROSECOND,
                    HOUR,
                    2 * HOUR,
                    DAY - MICROSECOND,
                    DAY,
                    DAY + HOUR,
                    DAY + 2 * HOUR,
                )
            )
            tag = arm if rng.random() < 0.9 else other
            value = float(rng.randrange(1, 20))
            sent.append((rng.choice(names), tag, rng.choice(anchors) + offset, value))
        histories.append(History(arm, assigned, tuple(sent)))
    return histories


def as_rows(histories: Sequence[History]) -> List[Row]:
    """The histories as ``metric_window_world`` rows."""
    return [
        Row(
            f"u{index:03d}",
            history.arm,
            tuple(
                Sent(at - mw.S, tag=tag, event_type=name, event_name=name, value=value)
                for name, tag, at, value in history.sent
            ),
            False,
            "random",
            assigned=history.assigned - mw.S,
        )
        for index, history in enumerate(histories)
    ]
