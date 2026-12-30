"""Bounded replayable scheduling from visible task state, independent of action choice.

Dispatch only affects which project gets its next slot. It neither selects the
underlying repair nor grants permission to use a layout. The same policy is
usable with an executor or a trace reader; observations enter after completion.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Request:
    case: str
    context: str
    cells: int
    step: int
    ceiling: float
    score: float = 0.
    elapsed: float = 0.

    def __post_init__(self):
        if (not self.case or not self.context or type(self.cells) is not int or self.cells <= 0
                or type(self.step) is not int or self.step not in (0, 1)
                or not 0 <= self.score <= self.ceiling <= 1 or not math.isfinite(self.elapsed)
                or self.elapsed < 0 or bool(self.step) != bool(self.elapsed)
                or (not self.step and self.score)):
            raise ValueError("invalid dispatch state")


class Dispatch:
    """One batch at a time. No access to future costs, proposed actions or reports."""
    modes = ("serial", "round_robin", "small_first", "fixed", "adaptive")

    def __init__(self, mode):
        if mode not in self.modes:
            raise ValueError("unknown policy")
        self.mode = mode
        self._history = defaultdict(dict)

    def estimate(self, req):
        # Prior from R24: first attempts often repair much of the deficit,
        # second attempts seldom improve the incumbent. Use cheap size forecast
        # until the first implementation reveals the cost of this design.
        gap = req.ceiling - req.score
        seconds = req.elapsed or (85 + .07 * req.cells)
        probability = .1 if req.step else .6
        count = 0
        if self.mode == "adaptive":
            # Each other project contributes once to this stage. Shrink to
            # three prior observations to avoid reacting fully to the first.
            for key, (value, ratio) in self._history[req.context, req.step].items():
                if key == req.case:
                    continue
                count += 1
                alpha = 1 / (3 + count)
                probability += alpha * (value - probability)
                seconds += alpha * (ratio * (req.elapsed or (85 + .07 * req.cells)) - seconds)
        return dict(donors=count, gain=gap*probability, seconds=seconds,
                    priority=gap*probability / seconds)

    def select(self, ready):
        """Ties follow arrival order. A request is eligible only once per stage."""
        if not ready or len({r.case for r in ready}) != len(ready):
            raise ValueError("expected unique pending requests")
        if self.mode == "serial":
            return ready[0]
        if self.mode == "round_robin":
            return min(ready,key=lambda r:r.step)
        if self.mode == "small_first":
            return min(ready,key=lambda r:(r.step,r.cells))
        return max(ready, key=lambda r:self.estimate(r)["priority"])

    def observe(self, req, delivered, seconds):
        if (not req.score <= delivered <= req.ceiling or not math.isfinite(seconds) or seconds <= 0):
            raise ValueError("invalid delivered observation")
        history = self._history[req.context, req.step]
        if req.case in history:
            raise ValueError("duplicate dispatch observation")
        gap = req.ceiling - req.score
        fraction = (delivered-req.score)/gap if gap else 0.
        relative = seconds/(req.elapsed or (85 + .07 * req.cells))
        history[req.case] = (fraction, min(3., max(.33, relative)))
