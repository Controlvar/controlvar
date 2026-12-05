"""When visitors arrive: the arrival rhythm of a demo traffic generator.

The arrival rate at time ``t`` of the run's clock (whole POSIX seconds, UTC) is::

    rate(t) = base * hours[hour of t] * weekdays[weekday of t] * burst(t)

``hours`` holds 24 factors (00:00 first) and ``weekdays`` 7 (Monday first),
each set averaging 1.0, so a whole week at ``base`` visitors a second brings
``base * 604800`` visitors on average whatever the shape. A burst is
``(start, end, multiplier)``: whole seconds after the run's origin (a history
plan's day 0 at 00:00, or a live run's start) during which the rate is
multiplied. Bursts do not overlap.

Arrivals are a Poisson process. Time is cut into spans of constant rate (each
clock hour, cut again at every burst edge); a span of ``s`` seconds at rate
``r`` gets a Poisson(``r * s``) number of visitors, each at a whole second
drawn uniformly from the span, in order. Every draw comes from the stream the
caller passes, so one seed gives the same arrivals on every machine.

Live, the run's clock starts at the real UTC time and runs ``clock_speed``
times faster than real time (``MIN_CLOCK_SPEED`` to ``MAX_CLOCK_SPEED``, one
week a minute at most). A history plan's clock is a fixed calendar.

Standard library only, and it names no app, so each demo's generator can
carry the same file.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Iterator

HOUR = 3600
DAY = 86400
WEEK = 7 * DAY
#: 1970-01-01, POSIX day 0, was a Thursday: index 3 counting Monday as 0.
_EPOCH_WEEKDAY = 3
MIN_CLOCK_SPEED = 1.0
MAX_CLOCK_SPEED = 10080.0
#: Poisson draws are summed in parts of at most this mean, so ``exp(-part)``
#: never underflows.
_POISSON_PART = 30.0
_TOLERANCE = 1e-9


def hour_of(t: int) -> int:
    """The UTC hour, 0-23, of POSIX second *t*."""
    return (t // HOUR) % 24


def weekday_of(t: int) -> int:
    """The UTC weekday of POSIX second *t*, Monday 0 to Sunday 6."""
    return (t // DAY + _EPOCH_WEEKDAY) % 7


def poisson(rng: random.Random, mean: float) -> int:
    """A Poisson draw of *mean* from *rng*: Knuth's product of uniforms, over
    parts of at most ``_POISSON_PART``, which add up to the same law."""
    if not mean >= 0 or math.isinf(mean):
        raise ValueError(f"a Poisson mean is finite and at least 0, not {mean!r}")
    count = 0
    left = mean
    while left > 0:
        part = min(left, _POISSON_PART)
        left -= part
        limit = math.exp(-part)
        product = rng.random()
        while product > limit:
            count += 1
            product *= rng.random()
    return count


def _averages_one(name: str, factors: tuple[float, ...], size: int) -> None:
    if len(factors) != size:
        raise ValueError(f"{name} holds {size} factors, not {len(factors)}")
    if any(not (f >= 0) or math.isinf(f) for f in factors):
        raise ValueError(f"{name} factors are finite and at least 0: {factors}")
    if abs(math.fsum(factors) - size) > _TOLERANCE * size:
        raise ValueError(
            f"{name} factors average {math.fsum(factors) / size!r}, not 1.0"
        )


@dataclass(frozen=True)
class Rhythm:
    """The shape of the arrival rate; the base rate is the caller's."""

    hours: tuple[float, ...] = (1.0,) * 24
    weekdays: tuple[float, ...] = (1.0,) * 7
    bursts: tuple[tuple[int, int, float], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "hours", tuple(float(f) for f in self.hours))
        object.__setattr__(self, "weekdays", tuple(float(f) for f in self.weekdays))
        object.__setattr__(
            self,
            "bursts",
            tuple((int(s), int(e), float(m)) for s, e, m in self.bursts),
        )
        _averages_one("hours", self.hours, 24)
        _averages_one("weekdays", self.weekdays, 7)
        previous_end = None
        for start, end, multiplier in sorted(self.bursts):
            if not 0 <= start < end:
                raise ValueError(
                    f"a burst runs from 0 <= start < end, not {start}-{end}"
                )
            if not (multiplier > 0) or math.isinf(multiplier):
                raise ValueError(f"a burst's multiplier is above 0, not {multiplier!r}")
            if previous_end is not None and start < previous_end:
                raise ValueError("bursts do not overlap")
            previous_end = end

    def burst(self, since_origin: int) -> float:
        """The multiplier *since_origin* seconds after the origin (1.0 outside
        every burst)."""
        for start, end, multiplier in self.bursts:
            if start <= since_origin < end:
                return multiplier
        return 1.0

    def factor(self, t: int, origin: int) -> float:
        """``rate(t) / base`` for a run whose origin is *origin*."""
        return (
            self.hours[hour_of(t)]
            * self.weekdays[weekday_of(t)]
            * self.burst(t - origin)
        )

    def peak(self) -> float:
        """The largest factor any second can have."""
        multipliers = [m for _, _, m in self.bursts]
        return max(self.hours) * max(self.weekdays) * max([1.0, *multipliers])

    def _next_edge(self, t: int, origin: int) -> int:
        edge = (t // HOUR + 1) * HOUR
        for start, end, _ in self.bursts:
            for at in (origin + start, origin + end):
                if t < at < edge:
                    edge = at
        return edge

    def arrivals(
        self,
        rng: random.Random,
        base: float,
        start: int,
        *,
        origin: int | None = None,
        end: int | None = None,
    ) -> Iterator[int]:
        """Arrival times, whole POSIX seconds in order, from *start* to *end*
        (for ever when *end* is None), at *base* visitors a second times the
        rhythm. *origin* (default *start*) is where the bursts count from."""
        if not base > 0 or math.isinf(base):
            raise ValueError(f"the base rate is above 0, not {base!r}")
        t = int(start)
        origin = t if origin is None else int(origin)
        while end is None or t < end:
            edge = self._next_edge(t, origin)
            if end is not None:
                edge = min(edge, int(end))
            count = poisson(rng, base * self.factor(t, origin) * (edge - t))
            yield from sorted(rng.randrange(t, edge) for _ in range(count))
            t = edge
