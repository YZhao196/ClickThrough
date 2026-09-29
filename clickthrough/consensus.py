"""Discoverability baseline. Design §2.6.

Aggregates N independent runs into the **modal route** — what agents actually
attempt, unprompted.

This is the discoverability signal, *not* the correctness key, because a
majority can converge on the wrong control (§4.1). If eight of ten agents click
the obvious-but-wrong control, consensus records that click as expected and
marks the screen clean. The *necessary* path comes from routing and source, and
the gap between the modal and necessary routes is the primary output.

Every figure here is computed purely from deterministic clustering. No model
participates, which is what makes it the most defensible component in the
system (§8.4).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .schema import Run


@dataclass
class ConsensusResult:
    n_runs: int
    visit_counts: dict[str, int] = field(default_factory=dict)
    transition_counts: dict[tuple[str, str], int] = field(default_factory=dict)
    modal_route: list[str] = field(default_factory=list)
    per_run_sequences: list[list[str]] = field(default_factory=list)
    # Screen -> how many runs passed through it, in run order.
    screens_by_run: dict[str, list[str]] = field(default_factory=dict)

    def recurrence(self, screen: str) -> tuple[int, int]:
        """(runs visiting this screen, total runs). The n-of-m of §8.4."""
        return (self.visit_counts.get(screen, 0), self.n_runs)

    def is_structural(self, screen: str, threshold: float = 0.6) -> bool:
        seen, total = self.recurrence(screen)
        return total > 0 and seen / total >= threshold


def screen_sequence(run: Run, states: dict[str, dict[str, str]]) -> list[str]:
    """The screens a run passed through, in order, deduplicated consecutively."""
    out: list[str] = []
    refs = [s.state_ref for s in run.steps if s.state_ref]
    if run.final_state_ref:
        refs.append(run.final_state_ref)
    for ref in refs:
        screen = states.get(ref, {}).get("screen_id", ref)
        if not out or out[-1] != screen:
            out.append(screen)
    return out


def compute(
    runs: list[Run],
    states_by_run: dict[str, dict[str, dict[str, str]]] | None = None,
) -> ConsensusResult:
    """Aggregate runs into the modal route. Deterministic, order-stable."""
    states_by_run = states_by_run or {}
    app_runs = [r for r in runs if r.is_app_failure and r.steps]
    result = ConsensusResult(n_runs=len(app_runs))

    if not app_runs:
        return result

    visits: Counter[str] = Counter()
    transitions: Counter[tuple[str, str]] = Counter()
    by_run: dict[str, list[str]] = {}
    per_run: list[list[str]] = []

    for run in app_runs:
        seq = screen_sequence(run, states_by_run.get(run.id, {}))
        if not seq:
            continue
        per_run.append(seq)
        by_run[run.id] = seq
        for screen in set(seq):
            visits[screen] += 1
        for a, b in zip(seq, seq[1:]):
            transitions[(a, b)] += 1

    # Sorted, because the counters are filled by iterating a *set* of screen
    # names and Python randomises string hashing per process. The counts were
    # identical run to run and their order was not, so the report's embedded
    # JSON differed byte for byte between two generations of the same data —
    # which makes a committed artifact impossible to verify against a fresh
    # one and turns every regeneration into a diff that means nothing.
    result.visit_counts = dict(sorted(visits.items()))
    result.transition_counts = dict(sorted(transitions.items()))
    result.per_run_sequences = per_run
    result.screens_by_run = by_run
    result.modal_route = _modal_route(per_run, transitions)
    return result


def _modal_route(
    sequences: list[list[str]], transitions: Counter[tuple[str, str]]
) -> list[str]:
    """Greedy most-taken path from each observed start.

    Not a claim about the correct route: a modal route can be a well-trodden
    wrong one. Presented alongside the necessary route, never instead of it.
    """
    if not sequences:
        return []
    starts = Counter(seq[0] for seq in sequences if seq)
    if not starts:
        return []
    start = starts.most_common(1)[0][0]

    route = [start]
    outgoing: dict[str, Counter[str]] = defaultdict(Counter)
    for (a, b), n in transitions.items():
        outgoing[a][b] += n

    seen = {start}
    while True:
        options = outgoing.get(route[-1])
        if not options:
            break
        nxt, _ = options.most_common(1)[0]
        if nxt in seen:
            break
        route.append(nxt)
        seen.add(nxt)
        if len(route) > 64:
            break
    return route


def divergence_points(
    sequences: list[list[str]], necessary: list[str]
) -> list[tuple[str, int]]:
    """For each run, the first index at which it departs the necessary route."""
    out: list[tuple[str, int]] = []
    necessary_set = set(necessary)
    for seq in sequences:
        for i, screen in enumerate(seq):
            if screen not in necessary_set:
                out.append((screen, i))
                break
    return out
