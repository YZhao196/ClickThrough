"""Deterministic analyzer. Design §2.5.

Pure code over the trace. Emits **facts, not opinions**. Same input, same
output, no model in the loop.

Computes: goal reached; step count; wall-clock; dead ends; repeated action on
the same node; reversal of a previous action; re-entry into a previously
visited state; error states encountered and whether recovery followed within k
steps; console and network errors; hit-target misses; abandonment step.

Also computes episode segmentation (§3.1) by clustering adjacent struggle
events, and the weak signals §2.5 requires be included but demoted: divergence
from the necessary path, and per-step dwell time.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Any, Sequence

from .schema import (
    ActionKind,
    DOMDelta,
    Episode,
    Fact,
    FactKind,
    FailureClass,
    Outcome,
    Run,
    Step,
    stable_id,
)

# Steps within this distance of each other are treated as the same struggle
# cluster. Adjacent struggle events are clustered; distant ones are not (§3.1).
CLUSTER_GAP = 2

# A cluster spanning more than this many steps is split at its widest internal
# gap, so one episode stays a reviewable unit.
MAX_EPISODE_SPAN = 12

# How many steps an error has to resolve within to count as recovered. §2.5.
RECOVERY_WINDOW = 3

# Struggle facts. Presence of any of these makes a step a struggle step.
STRUGGLE_FACTS = frozenset(
    {
        FactKind.DEAD_END,
        FactKind.REPEATED_ACTION,
        FactKind.REVERSAL,
        FactKind.STATE_REENTRY,
        FactKind.ERROR_ENCOUNTERED,
        FactKind.ERROR_UNRECOVERED,
        FactKind.CONSOLE_ERROR,
        FactKind.NETWORK_ERROR,
        FactKind.HIT_TARGET_MISS,
    }
)

# The subset that means "the agent acted but made no progress" — the
# deterministic proxy for a comprehension failure. Divergence is deliberately
# excluded: an off-path step may be perfectly reasonable (§2.5).
NO_PROGRESS_FACTS = frozenset(
    {FactKind.DEAD_END, FactKind.REPEATED_ACTION, FactKind.REVERSAL, FactKind.STATE_REENTRY}
)


@dataclass
class RunAnalysis:
    """The deterministic result for one run. Recomputable from the trace alone."""

    run_id: str
    scenario_id: str
    agent_model: str
    facts: list[Fact] = field(default_factory=list)
    goal_reached: bool = False
    step_count: int = 0
    wall_clock: float = 0.0
    outcome: Outcome = Outcome.ABANDONED
    failure_class: FailureClass | None = None
    abandonment_step: int | None = None
    visited_states: list[str] = field(default_factory=list)
    state_screens: dict[str, str] = field(default_factory=dict)
    # One entry per step: whether that step made no progress.
    no_progress: list[bool] = field(default_factory=list)
    on_necessary_path: list[bool] = field(default_factory=list)
    divergence_step: int | None = None
    # Minimal action count routing permits. None when routing reaches no goal.
    necessary_actions: int | None = None
    screen_sequence: list[str] = field(default_factory=list)
    struggle_steps: list[int] = field(default_factory=list)

    # -- counters, all derived from facts ---------------------------------

    def count(self, kind: FactKind) -> int:
        return sum(1 for f in self.facts if f.kind is kind)

    @property
    def dead_ends(self) -> int:
        return self.count(FactKind.DEAD_END)

    @property
    def repeated_actions(self) -> int:
        return self.count(FactKind.REPEATED_ACTION)

    @property
    def reversals(self) -> int:
        return self.count(FactKind.REVERSAL)

    @property
    def reentries(self) -> int:
        return self.count(FactKind.STATE_REENTRY)

    @property
    def errors_encountered(self) -> int:
        return self.count(FactKind.ERROR_ENCOUNTERED)

    @property
    def errors_unrecovered(self) -> int:
        return self.count(FactKind.ERROR_UNRECOVERED)

    @property
    def console_errors(self) -> int:
        return self.count(FactKind.CONSOLE_ERROR)

    @property
    def network_errors(self) -> int:
        return self.count(FactKind.NETWORK_ERROR)

    @property
    def hit_target_misses(self) -> int:
        return self.count(FactKind.HIT_TARGET_MISS)

    @property
    def struggle_count(self) -> int:
        return len(self.struggle_steps)

    @property
    def no_progress_count(self) -> int:
        return sum(1 for i, np in enumerate(self.no_progress) if np)

    @property
    def comprehension_failure(self) -> bool:
        """Did the agent act without making progress at least once?

        This is the per-run proxy for §3's per-step question: given only the
        goal and the current screen, the agent could not infer a productive
        next action. One no-progress step is enough to mark the run.
        """
        return self.no_progress_count > 0

    @property
    def efficiency(self) -> float | None:
        """Minimal actions / actions taken. 1.0 is a minimal traversal.

        Undefined when routing offers no route to the goal: there is no
        denominator, and reporting 0.0 would read as "maximally inefficient"
        when the truthful statement is "no path exists".
        """
        if not self.necessary_actions or not self.step_count:
            return None
        return self.necessary_actions / self.step_count

    def facts_on_step(self, index: int) -> list[Fact]:
        return [f for f in self.facts if f.step_index == index]

    def to_summary(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "agent_model": self.agent_model,
            "goal_reached": self.goal_reached,
            "outcome": self.outcome.value,
            "failure_class": self.failure_class.value if self.failure_class else None,
            "steps": self.step_count,
            "wall_clock": round(self.wall_clock, 3),
            "necessary_actions": self.necessary_actions,
            "efficiency": round(self.efficiency, 3) if self.efficiency is not None else None,
            "divergence_step": self.divergence_step,
            "abandonment_step": self.abandonment_step,
            "counts": {
                "dead_ends": self.dead_ends,
                "repeated_actions": self.repeated_actions,
                "reversals": self.reversals,
                "reentries": self.reentries,
                "errors_encountered": self.errors_encountered,
                "errors_unrecovered": self.errors_unrecovered,
                "console_errors": self.console_errors,
                "network_errors": self.network_errors,
                "hit_target_misses": self.hit_target_misses,
                "struggle_steps": self.struggle_count,
                "no_progress_steps": self.no_progress_count,
            },
        }


def analyze_run(
    run: Run,
    necessary_states: Sequence[str] | None = None,
    state_screen_titles: dict[str, str] | None = None,
    dwell_median_factor: float = 3.0,
    necessary_actions: int = 0,
) -> RunAnalysis:
    """Compute every deterministic fact for one run.

    ``necessary_states`` is the canonical screen sequence of a minimal route,
    derived from the route table. Passing ``None`` disables the divergence weak
    signal rather than guessing at it.
    """
    a = RunAnalysis(
        run_id=run.id,
        scenario_id=run.scenario_id,
        agent_model=run.agent_model,
        step_count=run.step_count,
        wall_clock=run.wall_clock,
        outcome=run.outcome,
        failure_class=run.failure_class,
        state_screens=dict(state_screen_titles or {}),
        necessary_actions=necessary_actions or None,
    )

    # An infrastructure failure is excluded from application metrics entirely
    # (§2.2). We still return the analysis, flagged, so the run is visible.
    if run.failure_class is FailureClass.INFRA:
        a.facts.append(
            Fact(
                kind=FactKind.ERROR_ENCOUNTERED,
                step_index=max(run.step_count - 1, 0),
                detail="run classified as infrastructure failure; excluded from app metrics",
                data={"excluded": True},
            )
        )
        return a

    a.goal_reached = run.outcome is Outcome.GOAL_REACHED
    if a.goal_reached:
        a.facts.append(
            Fact(
                kind=FactKind.GOAL_REACHED,
                step_index=max(run.step_count - 1, 0),
                detail="goal reached",
            )
        )

    # -- per-step deterministic facts -------------------------------------

    seen_states: dict[str, int] = {}
    seen_node_actions: dict[tuple[str, str], int] = {}
    previous: list[Step] = []
    error_steps: list[int] = []

    for step in run.steps:
        idx = step.index

        if step.state_ref:
            if step.state_ref in seen_states:
                a.facts.append(
                    Fact(
                        kind=FactKind.STATE_REENTRY,
                        step_index=idx,
                        detail=(
                            f"re-entered a state first seen at step "
                            f"{seen_states[step.state_ref]}"
                        ),
                        data={"first_seen_step": seen_states[step.state_ref]},
                    )
                )
            else:
                seen_states[step.state_ref] = idx
            a.visited_states.append(step.state_ref)
            a.screen_sequence.append(step.state_ref)

        # Dead end: the action produced no DOM delta and no navigation. A
        # hit-target miss and a raised error are each reported as their own
        # fact, so neither is double-counted here.
        if (
            step.dom_delta.is_empty
            and step.action.kind not in (ActionKind.ABANDON, ActionKind.WAIT)
            and not step.hit_target_missed
            and not step.error_message
        ):
            a.facts.append(
                Fact(
                    kind=FactKind.DEAD_END,
                    step_index=idx,
                    detail="action produced no DOM delta and no navigation",
                    data={"action": step.action.kind.value},
                )
            )

        # Repeated action against the same node.
        node = step.action.target_node_ref
        if node:
            key = (step.action.kind.value, node)
            if key in seen_node_actions:
                a.facts.append(
                    Fact(
                        kind=FactKind.REPEATED_ACTION,
                        step_index=idx,
                        detail=f"repeated {step.action.kind.value} on the same node",
                        data={
                            "node": node,
                            "first_step": seen_node_actions[key],
                        },
                    )
                )
            else:
                seen_node_actions[key] = idx

        # Reversal: a back/navigate that undoes the immediately preceding move.
        if step.action.kind is ActionKind.BACK and previous:
            prev = previous[-1]
            if prev.action.kind is ActionKind.CLICK and not prev.dom_delta.is_empty:
                a.facts.append(
                    Fact(
                        kind=FactKind.REVERSAL,
                        step_index=idx,
                        detail="backtracked to the previous state immediately after a move",
                        data={"undid_step": prev.index},
                    )
                )
        if step.action.kind is ActionKind.NAVIGATE and previous:
            prev = previous[-1]
            if prev.state_ref and step.state_ref == prev.prev_state_ref:
                a.facts.append(
                    Fact(
                        kind=FactKind.REVERSAL,
                        step_index=idx,
                        detail="navigated back to the state it just left",
                        data={"undid_step": prev.index},
                    )
                )

        # Errors.
        if step.error_message:
            a.facts.append(
                Fact(
                    kind=FactKind.ERROR_ENCOUNTERED,
                    step_index=idx,
                    detail=step.error_message,
                    data={"action": step.action.kind.value},
                )
            )
            error_steps.append(idx)

        for ev in step.console_events:
            if str(ev.get("level", "")).lower() in ("error", "severe"):
                a.facts.append(
                    Fact(
                        kind=FactKind.CONSOLE_ERROR,
                        step_index=idx,
                        detail=str(ev.get("text", "console error")),
                        data=ev,
                    )
                )
        for ev in step.network_events:
            status = int(ev.get("status", 200) or 200)
            if ev.get("failed") or status >= 400:
                a.facts.append(
                    Fact(
                        kind=FactKind.NETWORK_ERROR,
                        step_index=idx,
                        detail=f"{ev.get('method', 'GET')} {ev.get('url', '')} -> {status}",
                        data=ev,
                    )
                )

        if step.hit_target_missed:
            a.facts.append(
                Fact(
                    kind=FactKind.HIT_TARGET_MISS,
                    step_index=idx,
                    detail="the click landed on a different node than the one targeted",
                    data={"target": node or ""},
                )
            )

        previous.append(step)

    # -- recovery within k steps -----------------------------------------

    for err_idx in error_steps:
        a.facts.append(_recovery_fact(run, err_idx, RECOVERY_WINDOW))

    # -- abandonment ------------------------------------------------------

    if run.outcome in (Outcome.ABANDONED, Outcome.TIMEOUT) and run.steps:
        a.abandonment_step = run.steps[-1].index
        a.facts.append(
            Fact(
                kind=FactKind.ABANDONMENT,
                step_index=a.abandonment_step,
                detail=f"run ended as {run.outcome.value}",
                data={"outcome": run.outcome.value},
            )
        )

    # -- weak signal: divergence from the necessary path ------------------

    if necessary_states:
        a.on_necessary_path = []
        diverged = False
        for i, step in enumerate(run.steps):
            on_path = bool(step.state_ref) and step.state_ref in set(necessary_states)
            a.on_necessary_path.append(on_path)
            if not on_path and not diverged and step.state_ref:
                a.divergence_step = step.index
                diverged = True
                a.facts.append(
                    Fact(
                        kind=FactKind.OFF_PATH_STEP,
                        step_index=step.index,
                        detail="first step off the minimal route permitted by routing",
                        data={"state_ref": step.state_ref},
                    )
                )

    # -- weak signal: dwell time -----------------------------------------

    dwells = [s.dwell_seconds for s in run.steps if s.dwell_seconds > 0]
    if len(dwells) >= 4:
        med = statistics.median(dwells)
        threshold = med * dwell_median_factor
        for step in run.steps:
            if step.dwell_seconds > threshold and step.dwell_seconds > 0:
                a.facts.append(
                    Fact(
                        kind=FactKind.LONG_DWELL,
                        step_index=step.index,
                        detail=(
                            f"{step.dwell_seconds:.1f}s against a {med:.1f}s median "
                            "— weak signal: a slow step usually means a slow model"
                        ),
                        data={"dwell": round(step.dwell_seconds, 3), "median": round(med, 3)},
                    )
                )

    # Total order, not a partial one. Sorting on (step_index, kind) alone would
    # leave events at the same step and kind in arrival order, so two traces
    # differing only in the order of equal-timestamp events would produce
    # different fact sequences — and the same input would not always give the
    # same output, which is the one property this module has to hold.
    a.facts.sort(key=lambda f: (f.step_index, f.kind.value, f.detail))
    a.struggle_steps = sorted(
        {f.step_index for f in a.facts if f.kind in STRUGGLE_FACTS}
    )
    a.no_progress = [False] * run.step_count
    for f in a.facts:
        if f.kind in NO_PROGRESS_FACTS and 0 <= f.step_index < run.step_count:
            a.no_progress[f.step_index] = True

    # A step the safety guard refused is excluded, and this is not a nicety. The
    # step produced no state change *because the harness declined to act*, so
    # leaving it in would report our own guard as the interface failing to
    # communicate — the product inventing a finding out of its own defence.
    # (`Run.notes` records the refusal, so it is visible rather than silent.)
    for step in run.steps:
        if step.refused and 0 <= step.index < run.step_count:
            a.no_progress[step.index] = False

    return a


def _recovery_fact(run: Run, err_idx: int, window: int) -> Fact:
    """Did the run get out of the error state within k steps? §2.5."""
    err_step = run.steps[err_idx]
    err_state = err_step.state_ref
    for later in run.steps[err_idx + 1 : err_idx + 1 + window]:
        if later.error_message:
            continue
        progressed = not later.dom_delta.is_empty
        left_the_state = bool(later.state_ref) and later.state_ref != err_state
        if progressed or left_the_state:
            return Fact(
                kind=FactKind.ERROR_RECOVERED,
                step_index=err_idx,
                detail=f"recovered within {later.index - err_idx} step(s)",
                data={"recovered_at": later.index, "window": window},
            )
    return Fact(
        kind=FactKind.ERROR_UNRECOVERED,
        step_index=err_idx,
        detail=f"no recovery within {window} steps",
        data={"window": window},
    )


# --------------------------------------------------------------------------
# Episode segmentation. §3.1
# --------------------------------------------------------------------------


def segment_episodes(
    analysis: RunAnalysis,
    run: Run,
    screen_titles: dict[str, str] | None = None,
) -> list[Episode]:
    """Cluster adjacent struggle events into friction episodes.

    Do not mark raw events. A confused 40-step run can produce thirty markers,
    which is confetti. Adjacent struggle events cluster into one episode that
    carries a severity, a duration, and its constituent facts.
    """
    if not analysis.struggle_steps:
        return []

    clusters: list[list[int]] = []
    current = [analysis.struggle_steps[0]]
    for idx in analysis.struggle_steps[1:]:
        if idx - current[-1] <= CLUSTER_GAP:
            current.append(idx)
        else:
            clusters.append(current)
            current = [idx]
    clusters.append(current)

    split: list[list[int]] = []
    for cluster in clusters:
        split.extend(_split_wide_cluster(cluster))

    episodes: list[Episode] = []
    titles = screen_titles or analysis.state_screens
    for cluster in split:
        first, last = cluster[0], cluster[-1]
        facts = [
            f
            for f in analysis.facts
            if first <= f.step_index <= last and not f.is_weak
        ]
        facts = _dedupe(facts)
        if not facts:
            continue
        anchor = next((s for s in run.steps[first : last + 1] if s.state_ref), None)
        state_ref = anchor.state_ref if anchor else ""
        screen = titles.get(state_ref, state_ref)
        ep_id = stable_id(run.id, "episode", str(first), str(last), length=10)
        ep = Episode(
            id=ep_id,
            run_id=run.id,
            first_step=first,
            last_step=last,
            screen_ref=state_ref,
        )
        for f in facts:
            ep.add_fact(f)
        ep.summary = summarise_episode(ep, screen)
        episodes.append(ep)

    return episodes


def _dedupe(facts: list[Fact]) -> list[Fact]:
    """Collapse repeated identical facts, keeping the first and a count."""
    out: list[Fact] = []
    counts: dict[tuple[str, str], int] = {}
    for f in facts:
        key = (f.kind.value, f.detail)
        if key in counts:
            counts[key] += 1
            continue
        counts[key] = 1
        out.append(f)
    return out


def _split_wide_cluster(cluster: list[int]) -> list[list[int]]:
    """Split an over-long cluster at its widest internal gap, recursively."""
    if cluster[-1] - cluster[0] + 1 <= MAX_EPISODE_SPAN or len(cluster) < 3:
        return [cluster]
    best_gap, best_at = -1, -1
    for i in range(len(cluster) - 1):
        gap = cluster[i + 1] - cluster[i]
        if gap > best_gap:
            best_gap, best_at = gap, i
    if best_gap <= CLUSTER_GAP:
        return [cluster]
    return _split_wide_cluster(cluster[: best_at + 1]) + _split_wide_cluster(
        cluster[best_at + 1 :]
    )


_HUMAN_FACT = {
    FactKind.DEAD_END: "clicks that did nothing",
    FactKind.REPEATED_ACTION: "repeated attempts on the same control",
    FactKind.REVERSAL: "backtracking",
    FactKind.STATE_REENTRY: "re-entering a screen already seen",
    FactKind.ERROR_ENCOUNTERED: "an error",
    FactKind.ERROR_UNRECOVERED: "an unrecovered error",
    FactKind.ERROR_RECOVERED: "a recovered error",
    FactKind.CONSOLE_ERROR: "a console error",
    FactKind.NETWORK_ERROR: "a failed request",
    FactKind.HIT_TARGET_MISS: "a mis-landed click",
    FactKind.ABANDONMENT: "abandonment",
}


def summarise_episode(episode: Episode, screen: str) -> str:
    """One line a human can verify in about five seconds (§3)."""
    breadth = len(episode.judgments) if episode.judgments else 0
    parts: list[str] = []
    seen: set[FactKind] = set()
    for f in episode.facts:
        if f.kind in seen:
            continue
        seen.add(f.kind)
        label = _HUMAN_FACT.get(f.kind)
        if label:
            n = sum(1 for x in episode.facts if x.kind is f.kind)
            parts.append(f"{n} × {label}" if n > 1 else label)
    where = f"on {screen}" if screen else "on an unrecorded screen"
    span = (
        f"step {episode.first_step}"
        if episode.first_step == episode.last_step
        else f"steps {episode.first_step}–{episode.last_step}"
    )
    body = ", ".join(parts) if parts else "struggle"
    tail = f" ({breadth} judgment(s) attached)" if breadth else ""
    return f"{span} {where}: {body}{tail}"
