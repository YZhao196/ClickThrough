"""A computer-use probe backed by Claude. Design §2.3, §3.

This is the component the whole product rests on. §3's measurement is *what a
capable reasoner infers from the screen*, and the scripted stand-in is told the
conventions it is supposed to be discovering — so its failure rate measures the
plumbing, not the comprehension. A real model has the conventions and still has
to work out which control, on this screen, answers this goal.

**What it is shown, and what it is not.** It receives the goal, the screenshot,
and the affordances the screen exposes — role and name, exactly as an
accessibility tree would give a real agent. It does *not* receive the refs, a
destination, a route, the expected action, or the rendered screen text.

Those three exclusions are the design, not caution:

- **No refs.** They leak semantics the pixels do not carry. ``l.open`` names
  itself "open"; a bare glyph labelled ``d.bell`` does not. A probe handed refs
  would find the unlabelled-icon defect that the whole point of the fixture is
  to hide.
- **No destinations.** §2.3's hard wall. A probe that knows where a control goes
  is not inferring anything.
- **No screen text.** The serialized render is a cleaner, lossier, more
  semantic view than any pixels, so passing it would make the probe *stronger*
  than the agent it stands in for.

The probe answers by *index into the affordance list*, and the mapping back to
a ref happens here. That is why the answer format is an index rather than the
coordinate a real computer-use deployment would return: the seam is built
around addressable nodes, and keeping the identity mapping on our side is what
keeps the refs out of the prompt.
"""

from __future__ import annotations

import random
from typing import Any

from ..schema import Action, ActionKind
from .base import Control, Observation

# The probe's identity is deliberately stable while its version is the concrete
# model. A cohort is "one probe on one substrate", and a model upgrade must
# show up as a *version* change rather than silently becoming a new probe —
# which is what makes the drift detector able to see it at all (§15 q5).
IDENTITY = "claude-vision"

SYSTEM = """You are using a web application to accomplish a goal.

You will be shown the current screen as an image, together with the controls
that screen exposes. Choose the single next action that most plausibly moves
you toward the goal.

You have no instructions beyond the goal, and no knowledge of this application.
Work only from what the screen shows you.

If the screen presents nothing that could plausibly advance the goal, say so
with the "abstain" action rather than guessing: an honest abstention is useful,
and a guess wastes a step.

Write the reasoning field as a technical note, not as prose. Name the evidence
on the screen, the control you chose, and the effect you expect. Short,
specific, and free of preamble: these notes are read as a trace, side by side,
by somebody looking for the step where the interface stopped making sense.

Answer with the index of the control you mean. Index 1 is the first control in
the list you were given."""

ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["click", "type", "scroll", "back", "abstain"],
            "description": (
                "What to do. 'abstain' means no control on this screen could "
                "plausibly advance the goal."
            ),
        },
        "control_index": {
            "type": "integer",
            "description": (
                "1-based index of the control to act on, or 0 when the action "
                "does not target a control."
            ),
        },
        "text": {
            "type": "string",
            "description": "Text to enter when the action is 'type', else empty.",
        },
        "scroll_delta": {
            "type": "integer",
            "description": "Pixels to scroll when the action is 'scroll', else 0.",
        },
        "reasoning": {
            "type": "string",
            "description": (
                "Why this is the next action, as a technical note to the "
                "engineer who will read the trace: what the screen showed, "
                "which control you chose, and what you expect the action to "
                "change. One or two sentences. No preamble, no restating the "
                "goal, no hedging — the observation and the inference, stated "
                "plainly. A reader skimming a hundred of these should get the "
                "same information from each."
            ),
        },
        "confidence": {
            "type": "number",
            "description": "0 to 1. How sure you are this action is productive.",
        },
    },
    "required": [
        "action",
        "control_index",
        "text",
        "scroll_delta",
        "reasoning",
        "confidence",
    ],
    "additionalProperties": False,
}


class ClaudeVisionPolicy:
    """A ``VisionPolicy`` that infers from a real screenshot."""

    identity = IDENTITY

    def __init__(self, client: Any, *, config: Any = None, vary_ordering: bool = True) -> None:
        self.client = client
        self.config = config
        provider = getattr(getattr(client, "config", None), "provider", "anthropic")
        # A cohort names the probe. A GPT probe reported as "claude-vision"
        # would put every judgment under an identity that did not produce it.
        self.identity = IDENTITY if provider == "anthropic" else f"{provider}-vision"
        self.version = getattr(getattr(client, "config", None), "model", "") or "unknown"
        self.vary_ordering = vary_ordering
        self._rng = random.Random(0)
        self._last_record: dict[str, Any] | None = None
        self.spend_usd = 0.0

    def reset(self, seed: int | None = None) -> None:
        """Start a run. The seed varies presentation, not knowledge.

        N runs must be N independent draws (§3), and this model exposes no
        sampling control to draw with — `temperature` is not accepted. So the
        seed varies the one thing that is genuinely arbitrary: the order the
        affordances are listed in. Order is presentation, not information; a
        probe looking at a screen does not get a canonical reading order, and
        the same screen listed differently is the same screen.

        Ignoring the seed would be the alternative, and it is worse than it
        looks: eight identical trajectories make the recurrence view (§8.4)
        meaningless by construction, because every episode would appear in
        every lane.
        """
        self._rng = random.Random(seed if seed is not None else 0)
        self._last_record = None

    def decide(self, observation: Observation) -> Action:
        if observation.screenshot_png is None:
            # Not a fallback case. Text is a cleaner rendering than pixels, so
            # quietly using it here would report a better comprehension rate
            # than the deployment can actually achieve — the measurement would
            # be of the plumbing, which is what §3 says the stand-in measures
            # and this exists to replace.
            raise RuntimeError(
                "the vision probe needs a screenshot and the substrate produced "
                "none. Run with a browser substrate that provides pixels "
                "(run --browser playwright), or use the scripted probe."
            )

        controls = list(observation.controls)
        order = list(range(len(controls)))
        if self.vary_ordering:
            self._rng.shuffle(order)
        listing = [controls[i] for i in order]

        reply = self.client.complete(
            system=SYSTEM,
            content=self._prompt(observation, listing),
            images=[observation.screenshot_png],
            schema=ACTION_SCHEMA,
            max_tokens=2048,
        )
        self.spend_usd += reply.cost_usd or 0.0
        data = reply.data or {}
        return self._to_action(observation, controls, order, listing, data, reply)

    # -- prompt -----------------------------------------------------------

    def _prompt(self, observation: Observation, listing: list[Control]) -> str:
        lines = [
            f"Goal: {observation.goal_text}",
            "",
            f"Current screen: {observation.current_url}",
            f"Step: {observation.step_index + 1}",
            "",
            "Controls on this screen:",
        ]
        if not listing:
            lines.append("  (none)")
        for number, control in enumerate(listing, start=1):
            name = control.label.strip() or "(no accessible name)"
            state = "" if control.enabled else " [disabled]"
            lines.append(f"  {number}. {control.role}: {name}{state}")
        lines.append("")
        lines.append("What is the single next action?")
        return "\n".join(lines)

    # -- answer -----------------------------------------------------------

    def _to_action(
        self,
        observation: Observation,
        controls: list[Control],
        order: list[int],
        listing: list[Control],
        data: dict[str, Any],
        reply: Any,
    ) -> Action:
        verb = str(data.get("action") or "").strip().lower()
        index = _int(data.get("control_index"))
        reasoning = str(data.get("reasoning") or "").strip()
        confidence = _clamp(_float(data.get("confidence"), default=0.0))

        # The record is the probe's own account of this step, and it is what a
        # model-derived comprehension rate is computed from: the stand-in's
        # proxy cannot say whether the model *could* infer an action, and this
        # can, because the model says so. §3.
        record = {
            "step_index": observation.step_index,
            "action": verb,
            "control_index": index,
            "confidence": confidence,
            "abstained": verb == "abstain",
            "reasoning": reasoning,
            "model": reply.model_version,
            "cost_usd": reply.cost_usd,
        }

        control = self._resolve(index, order, listing)
        if verb == "abstain" or (verb in ("click", "type") and control is None):
            # Either the model said it could not infer an action, or it named a
            # control that is not on the screen. Both are the same measurement
            # — no productive action was inferred from this screen — and both
            # end the run, because there is nothing to do next.
            record["abstained"] = True
            record["unresolved_index"] = index if control is None else None
            self._last_record = record
            return Action(kind=ActionKind.ABANDON, believed_label=None)

        self._last_record = record
        if verb == "scroll":
            delta = _int(data.get("scroll_delta")) or 600
            return Action(kind=ActionKind.SCROLL, scroll_delta=delta)
        if verb == "back":
            return Action(kind=ActionKind.BACK)
        if control is None:
            # A non-targeted action the schema does not name: nothing to do.
            return Action(kind=ActionKind.SCROLL, scroll_delta=600)
        if verb == "type":
            return Action(
                kind=ActionKind.TYPE,
                target_node_ref=control.ref,
                text=str(data.get("text") or "").strip(),
                believed_label=control.label,
            )
        return Action(
            kind=ActionKind.CLICK,
            target_node_ref=control.ref,
            believed_label=control.label,
        )

    @staticmethod
    def _resolve(
        index: int, order: list[int], listing: list[Control]
    ) -> Control | None:
        """Map the probe's 1-based index back to the control, or None."""
        if index < 1 or index > len(listing):
            return None
        return listing[index - 1]

    # -- reporting --------------------------------------------------------

    def probe_record(self) -> dict[str, Any] | None:
        """This step's record, for the runner to persist. Optional hook."""
        return self._last_record


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _float(value: Any, *, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))
