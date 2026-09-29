"""What is worth measuring about an interface. `ANALYTICS.md` is the reasoning.

Ten of these are computed from the trace as it already stands, and one — the
label the agent actually hit — is recorded now specifically so it can be. All of
them answer the same question: somebody has built a page and wants to know where
to look. None of them answers "how good is this page", which is not a question a
number can answer.

Everything here describes agents. Nothing here is a claim about people, and none
of it replaces the source review, which is the other half of what the folder is
for (§4.1).
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from .schema import ActionKind

# A screen is not ranked on the strength of one step. A single action that
# changed nothing is as likely to be a hesitation as a defect, and a ranking
# that puts a screen top because of one step teaches a reader to ignore it.
MIN_STEPS_TO_RANK = 3

UNKNOWN_SCREEN = "(screen not recorded)"


@dataclass(frozen=True)
class ScreenReport:
    """What one screen did to the agents that reached it."""

    screen: str
    title: str
    reached_by: int
    visits: int
    steps: int
    no_progress: int
    misread: int
    reversals: int
    loops: int
    longest_visit: int
    # Pointer travel, in the CSS pixels of the viewport the run used. See
    # `_travel` for what this is and, more importantly, what it is not.
    travel: int = 0
    hops: int = 0
    longest_hop: int = 0

    @property
    def failure_rate(self) -> float:
        """Steps here that changed nothing, over steps taken here."""
        return self.no_progress / self.steps if self.steps else 0.0

    @property
    def mean_hop(self) -> float:
        """The average distance between two things this screen made an agent reach for."""
        return self.travel / self.hops if self.hops else 0.0

    @property
    def rankable(self) -> bool:
        return self.steps >= MIN_STEPS_TO_RANK


@dataclass
class Analytics:
    """The measurements, per screen and per run."""

    runs: int
    finished: int
    screens: list[ScreenReport] = field(default_factory=list)
    first_wrong_turn: dict[str, int] = field(default_factory=dict)
    stopped_at: dict[str, str] = field(default_factory=dict)
    misreadings: list[dict[str, str]] = field(default_factory=list)

    @property
    def hardest(self) -> list[ScreenReport]:
        """Screens worth looking at first, worst first.

        Ranked by failure rate over screens with enough steps to mean it, and
        screens below that floor are still reported — they are simply not
        ranked, because a rate over one step is not a rate.
        """
        ranked = [s for s in self.screens if s.rankable and s.no_progress]
        ranked.sort(key=lambda s: (-s.failure_rate, -s.steps, s.screen))
        return ranked

    @property
    def unreached_attention(self) -> list[ScreenReport]:
        """Screens most runs got to, which is the opposite end of reach."""
        return sorted(self.screens, key=lambda s: (-s.reached_by, s.screen))


def compute(analysis: Any) -> Analytics:
    """Read the screen-level measurements out of one analysed batch."""
    states_by_run = getattr(analysis, "states_by_run", {}) or {}
    runs = list(getattr(analysis, "runs", []) or [])

    reached: Counter[str] = Counter()
    visits: Counter[str] = Counter()
    steps: Counter[str] = Counter()
    no_progress: Counter[str] = Counter()
    misread: Counter[str] = Counter()
    reversals: Counter[str] = Counter()
    loops: Counter[str] = Counter()
    longest: dict[str, int] = defaultdict(int)
    titles: dict[str, str] = {}
    travel: Counter[str] = Counter()
    hops: Counter[str] = Counter()
    longest_hop: dict[str, int] = defaultdict(int)

    wrong_turn: dict[str, int] = {}
    stopped_at: dict[str, str] = {}
    misreadings: list[dict[str, str]] = []
    finished = 0

    for run in runs:
        if getattr(run, "is_app_failure", False) and run.steps:
            finished += 1
        states = states_by_run.get(run.id, {})
        seen: set[str] = set()
        current, streak = "", 0
        previous_point: tuple[int, int] | None = None

        for index, step in enumerate(run.steps):
            info = states.get(step.state_ref, {})
            screen = str(info.get("screen_id") or UNKNOWN_SCREEN)
            titles.setdefault(screen, str(info.get("title") or ""))

            steps[screen] += 1
            if screen != current:
                # A new stay on this screen. The first arrival is a reach; any
                # later one is the run coming back to somewhere it has been.
                if current:
                    longest[current] = max(longest[current], streak)
                if screen in seen:
                    loops[screen] += 1
                else:
                    reached[screen] += 1
                    seen.add(screen)
                visits[screen] += 1
                current, streak = screen, 0
                # Travel is within one stay. The distance from a point on this
                # screen to a point on the next is not travel *here*, and
                # counting it would put a screen's figure up because of where
                # the run went afterwards.
                previous_point = None
            streak += 1

            point = getattr(step.action, "point", None)
            if point is not None:
                if previous_point is not None:
                    hop = _distance(previous_point, point)
                    travel[screen] += hop
                    hops[screen] += 1
                    longest_hop[screen] = max(longest_hop[screen], hop)
                previous_point = tuple(point)

            # `is_empty` already counts a changed address as a change, so a
            # click that navigated is progress even when the markup behind it
            # happened to be identical.
            #
            # Declaring the goal accomplished or giving up is not an action on
            # the page, so nothing changing is the expected result and not a
            # failure to act. Counting it would put a high failure rate on
            # whichever screen every run happened to end on.
            acting = step.action.kind not in (ActionKind.DONE, ActionKind.ABANDON)
            if acting and step.dom_delta.is_empty:
                no_progress[screen] += 1
                wrong_turn.setdefault(run.id, index)

            if step.action.kind is ActionKind.BACK:
                reversals[screen] += 1
            elif index >= 2 and step.state_ref == run.steps[index - 2].state_ref:
                reversals[screen] += 1

            believed = str(step.action.believed_label or "").strip()
            actual = str(getattr(step, "hit_label", "") or "").strip()
            if believed and actual and not _same_label(believed, actual):
                misread[screen] += 1
                misreadings.append(
                    {
                        "run": run.id,
                        "step": str(index),
                        "screen": screen,
                        "believed": believed,
                        "actual": actual,
                    }
                )

        if current:
            longest[current] = max(longest[current], streak)
        if run.steps:
            stopped_at[run.id] = str(
                states.get(run.steps[-1].state_ref, {}).get("screen_id") or UNKNOWN_SCREEN
            )

    screens = [
        ScreenReport(
            screen=screen,
            title=titles.get(screen, ""),
            reached_by=reached[screen],
            visits=visits[screen],
            steps=count,
            no_progress=no_progress[screen],
            misread=misread[screen],
            reversals=reversals[screen],
            loops=loops[screen],
            longest_visit=longest[screen],
            travel=travel[screen],
            hops=hops[screen],
            longest_hop=longest_hop[screen],
        )
        for screen, count in steps.items()
    ]
    screens.sort(key=lambda s: s.screen)

    return Analytics(
        runs=len(runs),
        finished=finished,
        screens=screens,
        first_wrong_turn=wrong_turn,
        stopped_at=stopped_at,
        misreadings=misreadings,
    )


def _distance(a: tuple[int, int], b: tuple[int, int]) -> int:
    """Straight-line distance between two recorded points, in CSS pixels.

    Rounded to whole pixels because the input is whole pixels: a fractional
    figure here would be precision the trace does not have.
    """
    return int(round(math.hypot(a[0] - b[0], a[1] - b[1])))


def _same_label(believed: str, actual: str) -> bool:
    """Whether two descriptions of a control are the same description.

    Case-folded and whitespace-collapsed, and **either containing the other**,
    because an agent describing the control it pressed says more than the label
    does — "Community navigation link" for a link reading "Community" is a
    correct reading, not a misunderstanding. Requiring the two to be equal
    flagged nearly every successful click, which would have made the most direct
    measurement here the least trustworthy.
    """
    left = " ".join(believed.lower().split())
    right = " ".join(actual.lower().split())
    if not left or not right:
        return True
    return left in right or right in left
