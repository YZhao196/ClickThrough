"""Deterministic analyzer and episode segmentation. Design §11.

Unit tests against synthetic traces with known episodes, plus the property test
§11 asks for: fact output is stable under reordering of equal-timestamp events.
"""

from __future__ import annotations

import unittest

from clickthrough.analyzer import (
    RECOVERY_WINDOW,
    analyze_run,
    segment_episodes,
)
from clickthrough.schema import (
    Action,
    ActionKind,
    DOMDelta,
    FactKind,
    FailureClass,
    Outcome,
    Run,
    Step,
)


def step(
    index: int,
    *,
    kind: ActionKind = ActionKind.CLICK,
    node: str | None = None,
    state: str = "",
    prev_state: str = "",
    delta: DOMDelta | None = None,
    error: str | None = None,
    console: list[dict] | None = None,
    network: list[dict] | None = None,
    timestamp: float | None = None,
    hit_miss: bool = False,
    dwell: float = 0.0,
) -> Step:
    return Step(
        run_id="r",
        index=index,
        action=Action(kind=kind, target_node_ref=node, believed_label=node),
        timestamp=timestamp if timestamp is not None else float(index),
        dom_delta=delta if delta is not None else DOMDelta(added=1, removed=0, changed=0),
        state_ref=state,
        prev_state_ref=prev_state,
        error_message=error,
        console_events=console or [],
        network_events=network or [],
        hit_target_missed=hit_miss,
        dwell_seconds=dwell,
    )


def run(steps: list[Step], outcome: Outcome = Outcome.ABANDONED) -> Run:
    return Run(
        id="r", scenario_id="s", agent_model="m", started_at="t",
        outcome=outcome, steps=steps, final_state_ref=steps[-1].state_ref if steps else "",
    )


class DeadEnds(unittest.TestCase):
    def test_an_action_with_no_delta_is_a_dead_end(self):
        analysis = analyze_run(run([step(0, delta=DOMDelta())]))
        self.assertEqual(analysis.dead_ends, 1)

    def test_a_scroll_that_moves_nothing_is_a_dead_end(self):
        analysis = analyze_run(run([step(0, kind=ActionKind.SCROLL, delta=DOMDelta())]))
        self.assertEqual(analysis.dead_ends, 1)

    def test_an_abandonment_is_not_a_dead_end(self):
        analysis = analyze_run(run([step(0, kind=ActionKind.ABANDON, delta=DOMDelta())]))
        self.assertEqual(analysis.dead_ends, 0)
        self.assertEqual(analysis.count(FactKind.ABANDONMENT), 1)

    def test_a_hit_target_miss_is_not_double_counted_as_a_dead_end(self):
        analysis = analyze_run(run([step(0, delta=DOMDelta(), hit_miss=True)]))
        self.assertEqual(analysis.hit_target_misses, 1)
        self.assertEqual(analysis.dead_ends, 0)


class RepeatedActionsAndReversals(unittest.TestCase):
    def test_clicking_the_same_node_twice_is_a_repeat(self):
        analysis = analyze_run(
            run([step(0, node="a"), step(1, node="a")])
        )
        self.assertEqual(analysis.repeated_actions, 1)

    def test_backtracking_after_a_move_is_a_reversal(self):
        analysis = analyze_run(
            run(
                [
                    step(0, node="a", state="s2", prev_state="s1"),
                    step(1, kind=ActionKind.BACK, state="s1", prev_state="s2"),
                ]
            )
        )
        self.assertEqual(analysis.reversals, 1)


class StateReentry(unittest.TestCase):
    def test_returning_to_a_state_is_reentry(self):
        analysis = analyze_run(
            run(
                [
                    step(0, state="s1"),
                    step(1, state="s2"),
                    step(2, state="s1"),
                ]
            )
        )
        self.assertEqual(analysis.reentries, 1)


class ErrorRecovery(unittest.TestCase):
    def test_an_error_followed_by_progress_is_recovered(self):
        analysis = analyze_run(
            run(
                [
                    step(0, state="bad", error="rejected"),
                    step(1, state="good", delta=DOMDelta(added=1)),
                ]
            )
        )
        self.assertEqual(analysis.errors_encountered, 1)
        self.assertEqual(analysis.count(FactKind.ERROR_RECOVERED), 1)
        self.assertEqual(analysis.errors_unrecovered, 0)

    def test_an_error_with_no_progress_in_the_window_is_unrecovered(self):
        steps = [step(0, state="bad", error="rejected")]
        steps += [step(i, state="bad", delta=DOMDelta()) for i in range(1, RECOVERY_WINDOW + 2)]
        analysis = analyze_run(run(steps))
        self.assertEqual(analysis.errors_encountered, 1)
        self.assertEqual(analysis.errors_unrecovered, 1)

    def test_console_and_network_errors_are_separate_facts(self):
        analysis = analyze_run(
            run(
                [
                    step(
                        0,
                        console=[{"level": "error", "text": "boom"}],
                        network=[{"url": "/x", "status": 500, "method": "POST"}],
                    )
                ]
            )
        )
        self.assertEqual(analysis.console_errors, 1)
        self.assertEqual(analysis.network_errors, 1)


class ComprehensionFailureProxy(unittest.TestCase):
    def test_acting_without_progress_marks_the_run(self):
        analysis = analyze_run(run([step(0, delta=DOMDelta())]))
        self.assertTrue(analysis.comprehension_failure)
        self.assertEqual(analysis.no_progress_count, 1)

    def test_progress_does_not_mark_the_run(self):
        analysis = analyze_run(run([step(0, delta=DOMDelta(added=3))]))
        self.assertFalse(analysis.comprehension_failure)

    def test_divergence_alone_does_not_mark_a_run(self):
        """An off-path step may be perfectly reasonable. §2.5."""
        analysis = analyze_run(
            run([step(0, state="elsewhere", delta=DOMDelta(added=1))]),
            necessary_states=["s1"],
        )
        self.assertEqual(analysis.divergence_step, 0)
        self.assertFalse(analysis.comprehension_failure)


class InfraFailuresAreExcluded(unittest.TestCase):
    def test_an_infra_run_produces_no_application_facts(self):
        r = run([step(0, delta=DOMDelta()), step(1, delta=DOMDelta())], Outcome.CRASHED)
        r.failure_class = FailureClass.INFRA
        analysis = analyze_run(r)
        self.assertEqual(analysis.dead_ends, 0)
        self.assertFalse(analysis.comprehension_failure)
        self.assertFalse(analysis.goal_reached)

    def test_efficiency_is_undefined_without_a_route(self):
        analysis = analyze_run(run([step(0)]), necessary_actions=0)
        self.assertIsNone(analysis.efficiency)

    def test_efficiency_is_minimal_actions_over_actions_taken(self):
        analysis = analyze_run(
            run([step(0), step(1), step(2), step(3)]), necessary_actions=2
        )
        self.assertAlmostEqual(analysis.efficiency, 0.5)


class StabilityUnderReordering(unittest.TestCase):
    """§11's property test: equal-timestamp events may arrive in any order."""

    def test_fact_output_is_stable_under_event_reordering(self):
        first = [
            {"level": "error", "text": "alpha"},
            {"level": "error", "text": "beta"},
        ]
        analysis_a = analyze_run(run([step(0, timestamp=1.0, console=first)]))
        analysis_b = analyze_run(run([step(0, timestamp=1.0, console=list(reversed(first)))]))
        self.assertEqual(
            [(f.kind, f.step_index, f.detail) for f in analysis_a.facts],
            [(f.kind, f.step_index, f.detail) for f in analysis_b.facts],
        )

    def test_repeated_analysis_is_identical(self):
        r = run(
            [
                step(0, node="a", state="s1"),
                step(1, node="a", state="s1"),
                step(2, node="b", state="s2", error="no"),
            ]
        )
        a = analyze_run(r)
        b = analyze_run(r)
        self.assertEqual([f.detail for f in a.facts], [f.detail for f in b.facts])


class EpisodeSegmentation(unittest.TestCase):
    def test_adjacent_struggles_cluster_into_one_episode(self):
        steps = [
            step(0, node="a", delta=DOMDelta()),
            step(1, node="b", delta=DOMDelta()),
            step(2, node="c", delta=DOMDelta()),
        ]
        r = run(steps)
        analysis = analyze_run(r)
        episodes = segment_episodes(analysis, r)
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0].step_range, (0, 2))

    def test_distant_struggles_stay_separate(self):
        steps = [
            step(0, node="a", delta=DOMDelta()),
            step(1, delta=DOMDelta(added=1)),
            step(2, delta=DOMDelta(added=1)),
            step(3, delta=DOMDelta(added=1)),
            step(4, delta=DOMDelta(added=1)),
            step(9, node="z", delta=DOMDelta()),
        ]
        r = run(steps)
        analysis = analyze_run(r)
        episodes = segment_episodes(analysis, r)
        self.assertEqual(len(episodes), 2)

    def test_a_clean_run_produces_no_episodes(self):
        r = run([step(i, delta=DOMDelta(added=1)) for i in range(4)])
        analysis = analyze_run(r)
        self.assertEqual(segment_episodes(analysis, r), [])

    def test_segmentation_is_stable_across_calls(self):
        steps = [step(i, node=f"n{i % 2}", delta=DOMDelta()) for i in range(8)]
        r = run(steps)
        analysis = analyze_run(r)
        first = [(e.step_range, e.summary) for e in segment_episodes(analysis, r)]
        second = [(e.step_range, e.summary) for e in segment_episodes(analysis, r)]
        self.assertEqual(first, second)

    def test_episode_ids_are_deterministic(self):
        steps = [step(i, node=f"n{i}", delta=DOMDelta()) for i in range(3)]
        r = run(steps)
        analysis = analyze_run(r)
        self.assertEqual(
            [e.id for e in segment_episodes(analysis, r)],
            [e.id for e in segment_episodes(analysis, r)],
        )

    def test_a_wide_cluster_is_split_at_its_widest_gap(self):
        steps = []
        for i in range(20):
            if i in (0, 1, 15, 16):
                steps.append(step(i, node=f"n{i}", delta=DOMDelta()))
            else:
                steps.append(step(i, delta=DOMDelta(added=1)))
        r = run(steps)
        analysis = analyze_run(r)
        episodes = segment_episodes(analysis, r)
        self.assertEqual(len(episodes), 2)


if __name__ == "__main__":
    unittest.main()
