"""What is worth measuring about an interface. `ANALYTICS.md` is the reasoning.

These are the definitions, held still: what counts as reaching a screen, what
counts as failing to act on one, when two descriptions of a control are a
misunderstanding and when they are one description written twice.

They matter more than most tests because every one of them is a number somebody
will act on — a screen named as the worst is a screen somebody will go and
rewrite — so a definition that quietly counts the wrong thing sends them to the
wrong place.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field

from clickthrough.analytics import MIN_STEPS_TO_RANK, compute
from clickthrough.schema import Action, ActionKind, DOMDelta, Outcome, Run, Step


def step(
    index: int,
    *,
    kind: ActionKind = ActionKind.CLICK,
    state: str = "s0",
    changed: bool = True,
    believed: str = "",
    hit: str = "",
) -> Step:
    return Step(
        run_id="r",
        index=index,
        action=Action(kind=kind, point=(10, 10), believed_label=believed or None),
        timestamp=float(index),
        dom_delta=DOMDelta(changed=1 if changed else 0),
        state_ref=state,
        prev_state_ref="",
        hit_label=hit,
    )


def run(*steps: Step, run_id: str = "r") -> Run:
    return Run(
        id=run_id,
        scenario_id="s",
        agent_model="test",
        started_at="2026-01-01T00:00:00+00:00",
        steps=list(steps),
        outcome=Outcome.GOAL_REACHED,
    )


@dataclass
class FakeAnalysis:
    runs: list = field(default_factory=list)
    states_by_run: dict = field(default_factory=dict)


def analysis(*runs: Run, screens: dict[str, str] | None = None) -> FakeAnalysis:
    mapping = screens or {}
    return FakeAnalysis(
        runs=list(runs),
        states_by_run={
            r.id: {
                s.state_ref: {"screen_id": mapping.get(s.state_ref, s.state_ref), "title": ""}
                for s in r.steps
            }
            for r in runs
        },
    )


class WhatCountsAsFailure(unittest.TestCase):
    def test_a_step_that_changed_something_is_not_a_failure(self) -> None:
        a = compute(analysis(run(step(0, changed=True))))
        self.assertEqual(a.screens[0].no_progress, 0)

    def test_a_step_that_changed_nothing_is_one(self) -> None:
        a = compute(analysis(run(step(0, changed=False))))
        self.assertEqual(a.screens[0].no_progress, 1)

    def test_declaring_the_goal_is_not_a_failed_action(self) -> None:
        """Nothing changes when a run says it has finished, and that is correct.

        Counting it would put the highest failure rate on whichever screen every
        run happened to end on, which is an artefact of where runs stop rather
        than a property of the screen.
        """
        a = compute(
            analysis(run(step(0, changed=False), step(1, kind=ActionKind.DONE, changed=False)))
        )
        by_screen = {s.screen: s for s in a.screens}
        # Two steps changed nothing. Only the acting one is a failure, so the
        # count is one and the screen the run finished on is not counted at all.
        self.assertEqual(by_screen["s0"].no_progress, 1)
        self.assertNotIn("s1", by_screen)

    def test_giving_up_is_not_a_failed_action_either(self) -> None:
        a = compute(analysis(run(step(0, kind=ActionKind.ABANDON, state="s1", changed=False))))
        self.assertEqual(a.screens[0].no_progress, 0)


class WhatCountsAsReaching(unittest.TestCase):
    def test_reach_counts_runs_rather_than_steps(self) -> None:
        """Six steps on one screen is one run reaching it, not six."""
        a = compute(
            analysis(run(*[step(i, state="s0") for i in range(6)]))
        )
        self.assertEqual(a.screens[0].reached_by, 1)
        self.assertEqual(a.screens[0].steps, 6)
        self.assertEqual(a.screens[0].visits, 1)

    def test_two_runs_reaching_a_screen_are_two(self) -> None:
        a = compute(
            analysis(run(step(0, state="s0"), run_id="a"), run(step(0, state="s0"), run_id="b"))
        )
        self.assertEqual(a.screens[0].reached_by, 2)

    def test_the_longest_stay_is_reported(self) -> None:
        a = compute(
            analysis(
                run(step(0, state="s0"), step(1, state="s1"), step(2, state="s1"), step(3, state="s1"))
            )
        )
        by_screen = {s.screen: s for s in a.screens}
        self.assertEqual(by_screen["s0"].longest_visit, 1)
        self.assertEqual(by_screen["s1"].longest_visit, 3)


class WhatCountsAsComingBack(unittest.TestCase):
    def test_returning_to_a_screen_is_a_loop_and_a_second_visit(self) -> None:
        a = compute(
            analysis(run(step(0, state="s0"), step(1, state="s1"), step(2, state="s0")))
        )
        by_screen = {s.screen: s for s in a.screens}
        self.assertEqual(by_screen["s0"].loops, 1)
        self.assertEqual(by_screen["s0"].visits, 2)
        self.assertEqual(by_screen["s0"].reached_by, 1, "one run reached it, twice")

    def test_going_back_is_a_reversal(self) -> None:
        a = compute(analysis(run(step(0, state="s0"), step(1, kind=ActionKind.BACK, state="s1"))))
        by_screen = {s.screen: s for s in a.screens}
        self.assertEqual(by_screen["s1"].reversals, 1)

    def test_a_screen_you_have_been_on_is_not_a_loop(self) -> None:
        """Staying is not returning."""
        a = compute(analysis(run(step(0, state="s0"), step(1, state="s0"), step(2, state="s0"))))
        self.assertEqual(a.screens[0].loops, 0)


class WhatCountsAsMisreading(unittest.TestCase):
    def test_describing_a_control_more_fully_is_not_a_misunderstanding(self) -> None:
        """"Community navigation link" for a link reading "Community" is right."""
        a = compute(
            analysis(
                run(step(0, believed="Community navigation link", hit="Community"))
            )
        )
        self.assertEqual(a.screens[0].misread, 0)
        self.assertEqual(a.misreadings, [])

    def test_a_different_label_is_a_misunderstanding(self) -> None:
        a = compute(analysis(run(step(0, believed="Save draft", hit="Delete pipeline"))))
        self.assertEqual(a.screens[0].misread, 1)
        self.assertEqual(a.misreadings[0]["believed"], "Save draft")
        self.assertEqual(a.misreadings[0]["actual"], "Delete pipeline")

    def test_a_substrate_that_records_no_label_is_not_a_misunderstanding(self) -> None:
        """An absent reading is not a disagreement."""
        a = compute(analysis(run(step(0, believed="Save", hit=""))))
        self.assertEqual(a.screens[0].misread, 0)


class Ranking(unittest.TestCase):
    def test_a_screen_with_one_step_is_reported_but_not_ranked(self) -> None:
        """A rate over one step is not a rate, and ranking it teaches a reader
        to ignore the ranking."""
        a = compute(analysis(run(step(0, changed=False))))
        self.assertEqual(len(a.screens), 1)
        self.assertFalse(a.screens[0].rankable)
        self.assertEqual(a.hardest, [])

    def test_a_screen_with_enough_steps_is_ranked_and_sorted_worst_first(self) -> None:
        steps = [step(i, state="bad", changed=False) for i in range(MIN_STEPS_TO_RANK)]
        steps += [step(i + 10, state="good", changed=True) for i in range(MIN_STEPS_TO_RANK)]
        a = compute(analysis(run(*steps)))
        self.assertEqual([s.screen for s in a.hardest], ["bad"])
        self.assertGreaterEqual(len(a.screens), 2, "the clean screen is still reported")

    def test_the_hardest_list_reports_the_rate_and_the_denominator(self) -> None:
        steps = [step(i, state="bad", changed=False) for i in range(4)]
        a = compute(analysis(run(*steps)))
        self.assertEqual(a.hardest[0].failure_rate, 1.0)
        self.assertEqual(a.hardest[0].steps, 4)


if __name__ == "__main__":
    unittest.main()
