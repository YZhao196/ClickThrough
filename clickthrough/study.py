"""The validation study's analysis, written before the data exists. §14 slice 6.

``STUDY.md`` is the protocol. This is the part of it that is code, and the
reason to write it *now* rather than when the participants have been run is the
whole of what pre-registration buys: an analysis chosen in advance cannot be
chosen to suit the numbers afterwards. The statistic, the direction and the
falsification test are fixed here, in a file with a commit date on it.

**What it deliberately does not do:**

- **Set a significance threshold.** ``STUDY.md`` says a statistician should,
  because screens are correlated within a scenario and the effective sample is
  smaller than the screen count. This module has no opinion and should not grow
  one; it reports the numbers and the interval.
- **Decide anything from the correlation alone.** It reports the falsification
  comparison beside the headline figure, every time, so the two are read
  together. A reader who wants only the headline has to ignore the line
  underneath it in the same block.
- **Claim anything about people.** §1.2 holds before and after this study: the
  agents have no assistive needs, no screen reader, and a convenience sample of
  twenty-five is not a panel. A strong result here buys a *predictive* claim
  about interfaces, never an accessibility one.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

# Fixed in advance so the interval is reproducible. ``STUDY.md`` §6.
BOOTSTRAP_RESAMPLES = 5000
BOOTSTRAP_SEED = 20260925


@dataclass(frozen=True)
class ScreenObservation:
    """One screen, with both rates over it. §1.1.

    The unit of analysis is the screen, not the participant and not the run,
    because the primary metric is per-screen and pairing at that level is what
    gives a dozen people enough observations to say anything.
    """

    scenario: str
    screen: str
    agent_visits: int
    agent_failures: int
    participant_visits: int
    participant_failures: int
    # The mislabelled-control shape (§4.1): an application whose source says the
    # screen is fine. The falsification test runs on these. §6.
    baseline: bool = False

    @property
    def agent_rate(self) -> float:
        return self.agent_failures / self.agent_visits if self.agent_visits else 0.0

    @property
    def participant_rate(self) -> float:
        return (
            self.participant_failures / self.participant_visits
            if self.participant_visits
            else 0.0
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ScreenObservation":
        return cls(
            scenario=str(data.get("scenario") or ""),
            screen=str(data.get("screen") or ""),
            agent_visits=int(data.get("agent_visits") or 0),
            agent_failures=int(data.get("agent_failures") or 0),
            participant_visits=int(data.get("participant_visits") or 0),
            participant_failures=int(data.get("participant_failures") or 0),
            baseline=bool(data.get("baseline", False)),
        )


# What a facilitator records, one row per participant per screen. `STUDY.md` §5
# names the vocabulary, and it is theirs rather than mine because the sheet is
# filled in by a person watching, not by a program.
PROGRESSED = "proceeded"
FAILURE_OUTCOMES = ("stalled", "backtracked", "asked_for_help", "abandoned")

# The two record kinds in one sheet. A person should not have to keep two files
# in step with each other, and a study that loses its agent rows is a study with
# nothing to correlate against.
AGENT = "agent"
PARTICIPANT = "participant"


@dataclass(frozen=True)
class AgentVisit:
    """One agent reaching one screen, and whether it did anything there."""

    scenario: str
    screen: str
    run: str
    no_state_change: bool


@dataclass(frozen=True)
class ParticipantOutcome:
    """One participant reaching one screen, and what they did next. §5."""

    scenario: str
    screen: str
    participant: str
    outcome: str

    @property
    def failed(self) -> bool:
        return self.outcome.strip().lower() in FAILURE_OUTCOMES


def collect(
    agent_visits: Iterable[AgentVisit],
    participant_outcomes: Iterable[ParticipantOutcome],
    *,
    baseline_scenarios: Iterable[str] = (),
) -> list[ScreenObservation]:
    """Turn what was recorded into the per-screen rates `analyse` is written over.

    The rates are the unit of analysis (§6), but nobody should be computing
    them by hand. A facilitator records what happened; this turns that into the
    denominators the statistic needs. Arithmetic between the sheet and the
    analysis is where a study quietly stops being pre-registered — the numbers
    are then whatever somebody's spreadsheet did, and nothing in the record
    would show it.

    A screen nobody reached on one side is dropped rather than scored zero:
    there is no denominator, and a rate of nought would read as "nobody failed
    here" when it means "nobody got here".
    """
    baseline = set(baseline_scenarios)
    agents: dict[tuple[str, str], list[AgentVisit]] = {}
    for visit in agent_visits:
        agents.setdefault((visit.scenario, visit.screen), []).append(visit)

    people: dict[tuple[str, str], list[ParticipantOutcome]] = {}
    for outcome in participant_outcomes:
        people.setdefault((outcome.scenario, outcome.screen), []).append(outcome)

    rows: list[ScreenObservation] = []
    for (scenario, screen), visited in agents.items():
        reached = people.get((scenario, screen), [])
        if not reached:
            continue
        rows.append(
            ScreenObservation(
                scenario=scenario,
                screen=screen,
                agent_visits=len(visited),
                agent_failures=sum(1 for v in visited if v.no_state_change),
                participant_visits=len(reached),
                participant_failures=sum(1 for o in reached if o.failed),
                baseline=scenario in baseline,
            )
        )
    return rows


def from_csv(text: str) -> tuple[list[AgentVisit], list[ParticipantOutcome]]:
    """Read a facilitator's sheet. One file, two kinds of row.

    Columns: ``record,scenario,screen,who,outcome``. ``record`` is ``agent`` or
    ``participant``; for an agent row ``outcome`` is ``changed`` or
    ``no_state_change``, and for a participant it is one of the §5 vocabulary.
    A single sheet because a study that has to keep two files in step will not.

    Raises on an unknown outcome rather than ignoring the row: a value the
    analyst does not recognise is a row that would silently leave the
    denominator, and a study whose denominators quietly shrink is worse than
    one that stops.
    """
    import csv
    import io

    # `#` lines and blanks are dropped before parsing. CSV has no comment
    # syntax, and the sheet is filled in by a person: the top of it is exactly
    # where a warning about what the numbers are belongs, and a sheet that
    # cannot carry one ends up with the caveat in a separate file nobody opens.
    body = [
        line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    agents: list[AgentVisit] = []
    people: list[ParticipantOutcome] = []
    reader = csv.DictReader(io.StringIO("\n".join(body)))
    for line, row in enumerate(reader, start=2):
        record = (row.get("record") or "").strip().lower()
        scenario = (row.get("scenario") or "").strip()
        screen = (row.get("screen") or "").strip()
        who = (row.get("who") or "").strip()
        outcome = (row.get("outcome") or "").strip().lower()
        if not (record and scenario and screen and who):
            raise ValueError(f"line {line}: record, scenario, screen and who are all required")
        if record == AGENT:
            if outcome not in ("changed", "no_state_change"):
                raise ValueError(
                    f"line {line}: an agent outcome is 'changed' or "
                    f"'no_state_change', not {outcome!r}"
                )
            agents.append(
                AgentVisit(scenario, screen, who, outcome == "no_state_change")
            )
        elif record == PARTICIPANT:
            if outcome != PROGRESSED and outcome not in FAILURE_OUTCOMES:
                raise ValueError(
                    f"line {line}: {outcome!r} is not one of "
                    f"{', '.join((PROGRESSED, *FAILURE_OUTCOMES))}"
                )
            people.append(ParticipantOutcome(scenario, screen, who, outcome))
        else:
            raise ValueError(f"line {line}: record is 'agent' or 'participant', not {record!r}")
    return agents, people


@dataclass
class StudyResult:
    """What the analysis produced, with the caveats attached to it."""

    rho: float
    ci_low: float
    ci_high: float
    n_screens: int
    per_scenario: dict[str, float] = field(default_factory=dict)
    baseline_rho: float | None = None
    baseline_n: int = 0
    baseline_agent_rate: float = 0.0
    baseline_participant_rate: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def direction_matches(self) -> bool:
        """The pre-registered direction: agents struggling predicts people
        struggling, so the rank correlation is positive."""
        return self.rho > 0

    @property
    def interval_excludes_zero(self) -> bool:
        return self.ci_low > 0 or self.ci_high < 0

    @property
    def baseline_is_clean(self) -> bool:
        """Both rates flat at zero on the baseline: nothing failed for anyone.

        This is the falsification test *passing*, and it is easy to misreport as
        a failure. A clean application has no difficulty for either side to
        report, so there is no rank correlation to compute — and none is needed,
        because the thing the test looks for (agent-reported difficulty on an
        application that is fine) is absent by construction. Saying "not
        computable" and stopping would describe a pass as a gap.
        """
        return (
            self.baseline_n > 0
            and self.baseline_rho is None
            and self.baseline_agent_rate == 0.0
            and self.baseline_participant_rate == 0.0
        )


def _ranks(values: Sequence[float]) -> list[float]:
    """Average ranks, ties sharing the mean of the positions they span.

    Ties are the common case here, not the exception: a screen no agent failed
    on and a screen no participant failed on both score zero, and they are the
    majority on a clean application. Ranking them arbitrarily would manufacture
    an order that the data does not contain.
    """
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        shared = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = shared
        i = j + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Rank correlation, computed as Pearson's r over average ranks.

    Rank rather than a linear statistic because neither rate is normally
    distributed and the product's whole use is *ordering* screens by
    difficulty, which is what a rank statistic tests. §6.
    """
    if len(xs) != len(ys):
        raise ValueError("spearman needs two sequences of the same length")
    if len(xs) < 3:
        raise ValueError("a correlation over fewer than three screens is noise")
    rx, ry = _ranks(xs), _ranks(ys)
    n = len(rx)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    if dx == 0 or dy == 0:
        # One side has no variation at all: every screen scored the same. There
        # is no correlation to report, and returning 0.0 would let a reader
        # mistake "undefined" for "no relationship".
        raise ValueError(
            "one of the two rates is constant across every screen, so there is "
            "no rank correlation to compute"
        )
    return num / (dx * dy)


def bootstrap_ci(
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float]:
    """A percentile interval for the correlation, by resampling screens.

    Screens are resampled, not participants: the screen is the unit of analysis,
    so pretending the participants are independent would widen or narrow the
    interval for a reason that is not in the design. Ties within a resample can
    make a replicate degenerate, and those are skipped rather than counted as
    zero, which would pull the interval toward the middle.
    """
    pairs = list(zip(xs, ys))
    rng = random.Random(seed)
    rhos: list[float] = []
    for _ in range(resamples):
        sample = [pairs[rng.randrange(len(pairs))] for _ in pairs]
        try:
            rhos.append(spearman([a for a, _ in sample], [b for _, b in sample]))
        except ValueError:
            continue
    if len(rhos) < resamples // 10:
        # Too few usable replicates to percentile: say so by returning the full
        # range rather than a tight interval the data cannot support.
        return (-1.0, 1.0)
    rhos.sort()
    low = rhos[int(0.025 * len(rhos))]
    high = rhos[min(len(rhos) - 1, int(0.975 * len(rhos)))]
    return (low, high)


def analyse(observations: Iterable[ScreenObservation]) -> StudyResult:
    """The pre-registered analysis. §6.

    Reports the headline correlation and the falsification comparison side by
    side, and refuses to report the headline at all when there is nothing to
    correlate — a degenerate baseline is an outcome, not an error to hide.
    """
    rows = list(observations)
    rows = [r for r in rows if r.agent_visits and r.participant_visits]
    if len(rows) < 3:
        raise ValueError(
            f"{len(rows)} screen(s) carry both rates; the protocol says below "
            "about a dozen the correlation is noise and the study is "
            "underpowered, and below three it is undefined"
        )

    xs = [r.agent_rate for r in rows]
    ys = [r.participant_rate for r in rows]
    result = StudyResult(
        rho=spearman(xs, ys),
        ci_low=0.0,
        ci_high=0.0,
        n_screens=len(rows),
    )
    result.ci_low, result.ci_high = bootstrap_ci(xs, ys)

    scenarios: dict[str, list[int]] = {}
    for r in rows:
        scenarios.setdefault(r.scenario, []).append(r)
    for name, group in scenarios.items():
        if len(group) < 3:
            result.notes.append(
                f"scenario {name!r} has {len(group)} screen(s): its direction is "
                "not computed, and pooling it would average two different things"
            )
            continue
        try:
            result.per_scenario[name] = spearman(
                [r.agent_rate for r in group], [r.participant_rate for r in group]
            )
        except ValueError as exc:
            result.notes.append(f"scenario {name!r}: {exc}")

    if len(scenarios) > 1:
        directions = {rho > 0 for rho in result.per_scenario.values()}
        if len(directions) > 1:
            result.notes.append(
                "the scenarios disagree in direction, so the pooled figure is an "
                "average of two different things and should be read per scenario"
            )

    baseline = [r for r in rows if r.baseline]
    result.baseline_n = len(baseline)
    if baseline:
        result.baseline_agent_rate = sum(r.agent_rate for r in baseline) / len(baseline)
        result.baseline_participant_rate = (
            sum(r.participant_rate for r in baseline) / len(baseline)
        )
        try:
            result.baseline_rho = spearman(
                [r.agent_rate for r in baseline], [r.participant_rate for r in baseline]
            )
        except ValueError:
            # A flat baseline is the passing case, not a missing one, and it is
            # reported as such rather than as a note. See `baseline_is_clean`.
            result.baseline_rho = None
            if not result.baseline_is_clean:
                result.notes.append(
                    "the falsification test could not be computed on the baseline, "
                    "and the baseline is not clean: the headline is unchecked"
                )
    else:
        result.notes.append(
            "no baseline screens: the falsification test in STUDY.md §6 has not "
            "been run, and the headline figure is unchecked"
        )
    return result


def render(result: StudyResult) -> str:
    """The result as a reader should see it: headline and falsification together."""
    lines = [
        "The validation study — analysis",
        "=" * 78,
        f"screens with both rates : {result.n_screens}",
        f"Spearman rho            : {result.rho:+.3f}"
        f"   95% interval [{result.ci_low:+.3f}, {result.ci_high:+.3f}]",
        f"pre-registered direction: positive — {'holds' if result.direction_matches else 'does NOT hold'}",
    ]
    if result.ci_low <= 0 <= result.ci_high:
        lines.append(
            "  the interval includes zero, so this is not evidence of a relationship"
        )
    if not result.interval_excludes_zero:
        lines.append("")
    lines.append("")
    lines.append("The falsification test (STUDY.md §6), read with the above:")
    if result.baseline_rho is None and not result.baseline_n:
        lines.append("  NOT RUN — no baseline screens were supplied")
    else:
        lines.append(f"  baseline screens        : {result.baseline_n}")
        lines.append(
            f"  baseline agent rate     : {result.baseline_agent_rate:.3f}"
        )
        lines.append(
            f"  baseline participant rate: {result.baseline_participant_rate:.3f}"
        )
        if result.baseline_is_clean:
            lines.append("  baseline rho            : undefined — and that is the test passing")
            lines.append("     Nothing failed for agents or for people on the clean")
            lines.append("     application, so there is no agent-reported difficulty for")
            lines.append("     the headline correlation to be carried by. A clean baseline")
            lines.append("     cannot produce a correlation, and does not need to.")
        elif result.baseline_rho is None:
            lines.append("  baseline rho            : not computable — read the note below")
        else:
            lines.append(f"  baseline rho            : {result.baseline_rho:+.3f}")
        lines.append(
            "  The test: if agents report difficulty on an application the source"
        )
        lines.append(
            "  says is fine, and people do not, the headline is being carried by"
        )
        lines.append("  agent noise and the wrong metric is being reported.")
    if result.per_scenario:
        lines.append("")
        lines.append("Per scenario, reported separately even when pooled:")
        for name, rho in sorted(result.per_scenario.items()):
            lines.append(f"  {name:32s} rho {rho:+.3f}")
    for note in result.notes:
        lines.append("")
        lines.append(f"note: {note}")
    lines.append("")
    lines.append(
        "No significance threshold is applied. STUDY.md leaves it to a "
        "statistician, because screens are correlated within a scenario."
    )
    lines.append(
        "And nothing here is a claim about accessibility (§1.2), before or after."
    )
    return "\n".join(lines)
