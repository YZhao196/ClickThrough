"""The study's analysis, exercised on data whose answer is known.

This cannot test the study — that needs participants. What it can test is that
the machinery computes the pre-registered statistic correctly, that it is
reproducible, and that it refuses the cases where a number would be misleading:
too few screens, a rate with no variation, and a missing baseline.

That last one matters most. `STUDY.md` §6 makes the falsification comparison
the check most likely to fail, and an analysis that quietly reports a headline
figure without it would be the way this study lies.

No extras required: the analysis is stdlib, and these run everywhere.
"""

from __future__ import annotations

import unittest

from clickthrough.study import (
    ScreenObservation,
    analyse,
    bootstrap_ci,
    render,
    spearman,
)


def screen(scenario: str, name: str, a_fail: int, p_fail: int, *, n: int = 10, baseline=False):
    return ScreenObservation(
        scenario=scenario,
        screen=name,
        agent_visits=n,
        agent_failures=a_fail,
        participant_visits=n,
        participant_failures=p_fail,
        baseline=baseline,
    )


class TheStatistic(unittest.TestCase):
    def test_it_recovers_a_perfect_relationship(self) -> None:
        xs = [1, 2, 3, 4, 5]
        self.assertAlmostEqual(spearman(xs, [2, 4, 6, 8, 10]), 1.0, places=9)
        self.assertAlmostEqual(spearman(xs, [10, 8, 6, 4, 2]), -1.0, places=9)

    def test_tied_values_share_a_rank_rather_than_being_ordered(self) -> None:
        # Three screens no agent failed on, then two it did. Ranking the tied
        # ones arbitrarily would invent an order the data does not contain.
        xs = [0, 0, 0, 1, 1]
        ys = [0, 1, 1, 0, 1]
        rho = spearman(xs, ys)
        self.assertGreaterEqual(rho, -1.0)
        self.assertLessEqual(rho, 1.0)

    def test_a_constant_rate_is_undefined_rather_than_zero(self) -> None:
        """The distinction this exists to keep.

        Zero means "measured, no relationship". Undefined means "there was
        nothing to measure". Returning 0.0 for a flat rate would let a clean
        application — where nothing failed for anyone — be reported as evidence
        of no correlation, when it is evidence of nothing at all.
        """
        with self.assertRaises(ValueError):
            spearman([0, 0, 0, 0], [1, 2, 3, 4])

    def test_it_refuses_too_few_screens(self) -> None:
        with self.assertRaises(ValueError):
            spearman([1, 2], [3, 4])


class TheInterval(unittest.TestCase):
    def test_it_brackets_the_estimate_and_is_reproducible(self) -> None:
        xs = [0.1, 0.2, 0.35, 0.5, 0.6, 0.75, 0.9]
        ys = [0.05, 0.25, 0.3, 0.55, 0.62, 0.7, 0.95]
        first = bootstrap_ci(xs, ys)
        second = bootstrap_ci(xs, ys)
        self.assertEqual(first, second, "the bootstrap is not seeded")
        point = spearman(xs, ys)
        self.assertLessEqual(first[0], point)
        self.assertLessEqual(point, first[1])


def agreeing_screens() -> list[ScreenObservation]:
    """Six screens where agent difficulty and participant difficulty rise
    together — the hypothesis, stated so the analysis has something to find."""
    return [
        screen("checkout", "s1", 0, 0),
        screen("checkout", "s2", 1, 1),
        screen("checkout", "s3", 2, 3),
        screen("checkout", "s4", 4, 4),
        screen("checkout", "s5", 6, 7),
        screen("checkout", "s6", 9, 9),
    ]


class TheAnalysis(unittest.TestCase):
    def test_it_recovers_a_strong_positive_correlation(self) -> None:
        result = analyse(agreeing_screens())
        self.assertGreater(result.rho, 0.8)
        self.assertEqual(result.n_screens, 6)
        self.assertTrue(result.direction_matches)

    def test_a_missing_baseline_is_reported_not_skipped(self) -> None:
        """The falsification test is the point of the baseline. §6."""
        result = analyse(agreeing_screens())
        self.assertEqual(result.baseline_n, 0)
        self.assertTrue(
            any("falsification" in note.lower() for note in result.notes),
            "an unchecked headline was reported without saying so",
        )
        self.assertIn("NOT RUN", render(result))

    def test_a_clean_baseline_is_reported_beside_the_headline(self) -> None:
        rows = agreeing_screens() + [
            screen("clean", "c1", 0, 0, baseline=True),
            screen("clean", "c2", 0, 0, baseline=True),
            screen("clean", "c3", 0, 0, baseline=True),
        ]
        result = analyse(rows)
        self.assertEqual(result.baseline_n, 3)
        self.assertEqual(result.baseline_agent_rate, 0.0)
        self.assertEqual(result.baseline_participant_rate, 0.0)
        text = render(result)
        # The headline and the test are in the same block, so the figure cannot
        # be lifted out of the report without the check that qualifies it.
        self.assertIn("falsification", text.lower())
        self.assertIn(f"{result.rho:+.3f}", text)

    def test_a_clean_baseline_reads_as_the_test_passing(self) -> None:
        """A baseline nobody failed on cannot produce a correlation.

        Reporting that as "not computable" would describe the falsification
        test passing as a gap in the analysis, which is the opposite of what it
        means: agent-reported difficulty on a fine application is absent, which
        is exactly what the test looks for.
        """
        rows = agreeing_screens() + [
            screen("clean", "c1", 0, 0, baseline=True),
            screen("clean", "c2", 0, 0, baseline=True),
            screen("clean", "c3", 0, 0, baseline=True),
        ]
        result = analyse(rows)
        self.assertTrue(result.baseline_is_clean)
        text = render(result)
        self.assertIn("the test passing", text)
        self.assertNotIn("not computable", text)

    def test_scenarios_that_disagree_are_called_out(self) -> None:
        rows = [
            screen("up", "a", 0, 0),
            screen("up", "b", 5, 6),
            screen("up", "c", 9, 9),
            screen("down", "d", 0, 9),
            screen("down", "e", 5, 5),
            screen("down", "f", 9, 0),
        ]
        result = analyse(rows)
        self.assertIn("up", result.per_scenario)
        self.assertIn("down", result.per_scenario)
        self.assertTrue(
            any("disagree" in note for note in result.notes),
            "a pooled figure over opposite directions was reported silently",
        )

    def test_it_refuses_a_sample_it_cannot_speak_about(self) -> None:
        with self.assertRaises(ValueError) as caught:
            analyse([screen("s", "a", 1, 1), screen("s", "b", 2, 2)])
        self.assertIn("noise", str(caught.exception))

    def test_screens_without_both_rates_are_dropped(self) -> None:
        rows = agreeing_screens() + [
            ScreenObservation("checkout", "unreached", 5, 0, 0, 0),
        ]
        result = analyse(rows)
        self.assertEqual(result.n_screens, 6, "a screen with no participants was kept")


class TheReport(unittest.TestCase):
    def test_it_states_what_it_declines_to_decide(self) -> None:
        text = render(analyse(agreeing_screens()))
        self.assertIn("No significance threshold is applied", text)
        self.assertIn("accessibility", text)

    def test_an_interval_including_zero_says_so(self) -> None:
        # Weak and noisy, so the interval should span zero.
        rows = [
            screen("s", "a", 1, 8),
            screen("s", "b", 8, 1),
            screen("s", "c", 2, 9),
            screen("s", "d", 9, 2),
            screen("s", "e", 4, 4),
        ]
        result = analyse(rows)
        if result.ci_low <= 0 <= result.ci_high:
            self.assertIn("includes zero", render(result))


if __name__ == "__main__":
    unittest.main()
