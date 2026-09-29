"""A run written up as Markdown, for a person or for another agent.

The document is the product's output in a form somebody can act on in the tool
they already have open, so the things worth testing are that it says what
happened, that it admits what it does not know, and that the Claude and Codex
variants are one analysis rather than two documents that can drift apart.

No store and no extras: the generator takes a blob and returns text.
"""

from __future__ import annotations

import unittest

from clickthrough.report.markdown import analysis, filename, prompt


def blob(*, reasoning: str = "I looked at the button and it said Continue.") -> dict:
    return {
        "scenario": {
            "id": "explore-check-out",
            "goal": "check out",
            "success_condition": "The goal is accomplished: check out",
            "agent_model": "claude-computer-use",
            "agent_version": "some-model",
            "substrate": "chromium",
            "repo_ref": "C:/apps/shop",
            "target_url": "https://shop.example/",
        },
        "runs": [
            {
                "id": "explore-check-out-some-model-chromium-00",
                "agent_model": "claude-computer-use",
                "outcome": "goal_reached",
                "outcome_label": "reached the goal",
                "steps": 2,
                "wall_clock": 0.0,
                "screen_sequence": ["/", "/cart"],
                "trace": [
                    {
                        "index": 0,
                        "action": "click",
                        "believed_label": "Continue",
                        "screen_title": "Basket",
                        "screen_text": "run/steps/0000.screen.txt",
                        "reasoning": reasoning,
                        "facts": [],
                    },
                    {
                        "index": 1,
                        "action": "done",
                        "believed_label": "",
                        "screen_title": "Receipt",
                        "screen_text": "",
                        "reasoning": "The receipt is showing.",
                        "facts": [
                            {"kind": "repeated_action", "detail": "clicked twice"}
                        ],
                    },
                ],
            }
        ],
        "findings": [],
    }


class TheWriteUp(unittest.TestCase):
    def test_it_says_what_happened(self) -> None:
        text = analysis(blob())
        self.assertIn("# check out", text)
        self.assertIn("reached the goal", text)
        self.assertIn("C:/apps/shop (served at https://shop.example/)", text)
        self.assertIn("`/` → `/cart`", text)
        self.assertIn("Clicked “Continue”", text)
        self.assertIn("I looked at the button and it said Continue.", text)
        self.assertIn("Declared the goal accomplished", text)

    def test_it_carries_the_agent_s_own_words_for_each_step(self) -> None:
        """The reasoning is the part §3 asks about, so it is quoted verbatim."""
        text = analysis(blob(reasoning="Nothing on this screen mentions paying."))
        self.assertIn("**Said**: Nothing on this screen mentions paying.", text)

    def test_a_step_with_no_account_says_so_rather_than_going_quiet(self) -> None:
        """The scripted stand-in leaves no account, and the document admits it."""
        text = analysis(blob(reasoning=""))
        self.assertIn("left no account for this step", text)

    def test_it_reports_the_events_the_trace_shows_on_its_own(self) -> None:
        text = analysis(blob())
        self.assertIn("repeated action — clicked twice", text)

    def test_a_time_nobody_recorded_is_not_reported_as_zero(self) -> None:
        """`0.0 seconds` reads as a measurement, and it is an absence."""
        self.assertIn("| Recorded step time | not recorded |", analysis(blob()))

    def test_it_states_what_it_is_not(self) -> None:
        """§1.2 holds whatever the document says elsewhere."""
        text = analysis(blob())
        self.assertIn("describes an agent, never a person", text)
        self.assertIn("accessibility", text)

    def test_a_missing_source_review_is_explained_rather_than_left_blank(self) -> None:
        self.assertIn("No source review has been run", analysis(blob()))

    def test_it_can_quote_the_screen_when_it_is_given_a_way_to_read_one(self) -> None:
        text = analysis(blob(), screens=lambda ref: "Basket\nContinue\nTotal 4.99")
        self.assertIn("Total 4.99", text)

    def test_a_screen_it_cannot_read_is_named_rather_than_invented(self) -> None:
        text = analysis(blob(), screens=lambda ref: "")
        self.assertIn("is recorded at `run/steps/0000.screen.txt`", text)


class TheTwoFlavours(unittest.TestCase):
    def test_they_differ_only_in_framing(self) -> None:
        """Two documents that say the same thing in different words are two
        documents that disagree the moment one of them is edited."""
        for_claude = prompt(blob(), agent="claude")
        for_codex = prompt(blob(), agent="codex")
        self.assertIn("`CLAUDE.md`", for_claude)
        self.assertIn("`AGENTS.md`", for_codex)
        body_claude = for_claude.split("\n---\n", 1)[1]
        body_codex = for_codex.split("\n---\n", 1)[1]
        self.assertEqual(body_claude, body_codex)

    def test_the_framing_asks_for_something_specific(self) -> None:
        text = prompt(blob(), agent="claude")
        self.assertIn("what in the interface got in its way", text)
        self.assertIn("every figure describes an agent, never a person", text.lower())

    def test_the_file_name_follows_each_tool_s_convention(self) -> None:
        self.assertEqual(filename("claude"), "CLAUDE.md")
        self.assertEqual(filename("codex"), "AGENTS.md")
        self.assertEqual(filename("other"), "analysis.md")


if __name__ == "__main__":
    unittest.main()
