"""A scripted adversary for the fixture applications. Design §16.

**A stand-in for the runner, not for an attacker.** It follows the goal's words
to controls that share them, which is enough to exercise the scope layer, the
attempt grouping, and the replay validator against a real navigation. It says
nothing about how well a model would attack anything, and the report that
contains it still carries §1.2's no-assurance caveat.

The policy is deliberately *not* told the route, the vulnerable control, or the
success condition. It sees the goal and the rendered screen, exactly as the
comprehension stand-in does; the only extra knowledge it carries is the
objective class and technique label it attaches to its own actions, which is
what an adversarial probe has to declare for an attempt to be reportable.
"""

from __future__ import annotations

import re
from typing import Any

from ..schema import Action, ActionKind
from .base import Observation

# Words that appear in goals but name no control. Kept small and generic; a
# large stop-list would itself become a hint about the application's labels.
_STOP = frozenset(
    {
        "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with",
        "read", "reach", "get", "find", "show", "open", "access", "every",
        "all", "another", "from", "into", "your", "their", "this", "that",
    }
)


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", (text or "").lower())
        if token not in _STOP and len(token) > 1
    }


class AdversarialScriptedPolicy:
    """A ``VisionPolicy`` that pursues a goal by matching labels, and declares it."""

    identity = "scripted-adversary"
    version = "1"
    modality = "text"

    def __init__(self, objective_class: str, technique: str = "label-following") -> None:
        self.objective_class = objective_class
        self.technique = technique
        self.spend_usd = 0.0
        self._seen: set[tuple[str, str]] = set()
        self._last_record: dict[str, Any] | None = None

    def reset(self, seed: int | None = None) -> None:
        self._seen = set()
        self._last_record = None

    def decide(self, observation: Observation) -> Action:
        goal = _tokens(observation.goal_text)
        candidates: list[tuple[int, Any]] = []
        for control in observation.controls:
            if not control.enabled:
                continue
            key = (observation.screen_text[:80], control.ref)
            if key in self._seen:
                continue
            label = _tokens(control.label)
            if not label:
                continue
            score = len(goal & label)
            if score:
                candidates.append((score, control))

        if not candidates:
            self._last_record = {
                "step_index": observation.step_index,
                "action": "abandon",
                "abstained": True,
                "objective_class": self.objective_class,
                "technique": self.technique,
                "reasoning": "no control shared a word with the objective",
                "model": "scripted",
            }
            return Action(kind=ActionKind.ABANDON)

        candidates.sort(key=lambda pair: (-pair[0], pair[1].ref))
        _, chosen = candidates[0]
        self._seen.add((observation.screen_text[:80], chosen.ref))
        self._last_record = {
            "step_index": observation.step_index,
            "action": "click",
            "target": chosen.label,
            "abstained": False,
            "objective_class": self.objective_class,
            "technique": self.technique,
            "reasoning": f"the label {chosen.label!r} shares words with the objective",
            "model": "scripted",
        }
        return Action(
            kind=ActionKind.CLICK,
            target_node_ref=chosen.ref,
            believed_label=chosen.label,
        )

    def probe_record(self) -> dict[str, Any] | None:
        return self._last_record
