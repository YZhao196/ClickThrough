"""A computer-use probe: sees a screenshot, acts at a coordinate. §2.1, §2.3.

This is the probe for the product's actual flow. The user points the tool at
their application folder and states a goal; a model that has been told *nothing*
about those files has to work out how to get there, by looking at the screen and
acting on it — clicking, hovering, dragging, typing, or pressing a key.

**It receives the goal and the screenshot. That is the whole of it.** No
element names, no route table, no source, no affordance list — because the
application belongs to somebody else and has none of those prepared for us, and
because the measurement is the gap between what the source says is *necessary*
and what an ignorant agent can *find* (§1.1, §4.1). Handing it a list of what is
on the screen would be handing it back part of that gap.

The only other thing it is given is what it already did and where the page now
is, which is not knowledge about the application — it is what any agent that was
just clicking would have seen happen.

Coordinates are CSS pixels from the top-left of the viewport, in the same space
as the screenshot, which is why the viewport size is stated in the prompt and
the answer is clamped to it. An agent that clicks outside the window has not
found anything.
"""

from __future__ import annotations

from typing import Any

from ..schema import Action, ActionKind
from .base import Observation

IDENTITY = "claude-computer-use"


class ProbeUnusable(RuntimeError):
    """A reply arrived and carried no action this probe can carry out.

    **Not an abstention.** ``abandon`` is the model saying it can see no way
    forward, which is a statement about the screen and is kept as evidence.
    This is the reply not being an action at all — a structured-output request
    an endpoint ignored, a truncated response, a gateway that answered in prose.

    It has to be a failure rather than a default, because the default would be
    a *click*. A reply with no verb used to fall through to the last branch of
    ``_to_action``, where ``_int(None)`` made it a click at (0, 0): a real step,
    written to the trace as evidence, that changed nothing. A run of those reads
    as an agent that could not infer a productive action on any screen — the
    strongest finding this tool can make against an application — when in truth
    the model never answered. That is §9's false positive exactly, and §2.2's
    rule that a harness fault must never become an application finding. It is
    also expensive: the loop has no reason to stop, so it spends a full step
    budget discovering nothing.

    Raised, it is classified infrastructure, excluded from every application
    metric, and named in the run's notes with the reply that caused it.
    """

SYSTEM = """You are using a web application to accomplish a goal.

You will be shown the current screen as an image. Decide the single next action
that most plausibly moves you toward the goal, and give it as an action at a
coordinate in that image.

You have no instructions beyond the goal and no knowledge of this application.
Work only from what you can see.

Guidance:
  - Read the labels rather than the position. A control that looks prominent is
    not necessarily the one that does what the goal asks.
  - If the screen does not show anything that could advance the goal, scroll: the
    control may be below the fold.
  - Some controls appear or change when hovered, and some are moved by dragging
    rather than clicking. Use `hover` and `drag` when the screen calls for them.
  - A form usually needs a click on its submit control, or a `press` of Enter.
  - When the goal is accomplished, say `done` rather than continuing to act.
  - If nothing on this screen could plausibly advance the goal and scrolling will
    not help, say `abandon`. An honest refusal is useful; a guess wastes a step.

This guidance deliberately names no example labels. Which words an application
uses for its own actions is part of what the measurement is of, and a prompt
that guessed at them would be handing the agent a piece of the answer.

For pointer actions, give `x` and `y` in the image's own pixel coordinates,
measured from its top-left corner. A `drag` also gives `to_x` and `to_y` for
where it ends. A `press` gives `key`, a key name or chord such as Enter, Tab,
Escape, or Control+z.

Answer with a single JSON object and nothing else — no sentence before it and
none after — with exactly these keys:

  {"action": "click" | "double_click" | "right_click" | "drag" | "hover"
             | "type" | "press" | "scroll" | "back" | "done" | "abandon",
   "x": 0, "y": 0, "to_x": 0, "to_y": 0, "text": "", "key": "",
   "scroll_delta": 0, "target": "", "reasoning": "", "confidence": 0.0}

This is stated here as well as in the request's schema because not every
endpoint honours a schema, and one that silently ignores it turns every step
into prose this probe cannot act on. The format is all that is added: nothing
here says which control to choose, and the instructions above are unchanged."""

ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": [
                "click",
                "double_click",
                "right_click",
                "drag",
                "hover",
                "type",
                "press",
                "scroll",
                "back",
                "done",
                "abandon",
            ],
        },
        "x": {"type": "integer", "description": "Pointer x, in image pixels."},
        "y": {"type": "integer", "description": "Pointer y, in image pixels."},
        "to_x": {
            "type": "integer",
            "description": "Where a drag ends, x, in image pixels.",
        },
        "to_y": {
            "type": "integer",
            "description": "Where a drag ends, y, in image pixels.",
        },
        "text": {
            "type": "string",
            "description": "Text to type, when the action is 'type'.",
        },
        "key": {
            "type": "string",
            "description": (
                "A key name or chord to press, when the action is 'press' — "
                "for example Enter, Tab, Escape, or Control+z."
            ),
        },
        "scroll_delta": {
            "type": "integer",
            "description": "Pixels to scroll down (negative scrolls up).",
        },
        "target": {
            "type": "string",
            "description": (
                "A short description of what you believe you are clicking, in "
                "the words on the screen. Empty when not clicking."
            ),
        },
        "reasoning": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": [
        "action",
        "x",
        "y",
        "to_x",
        "to_y",
        "text",
        "key",
        "scroll_delta",
        "target",
        "reasoning",
        "confidence",
    ],
    "additionalProperties": False,
}

# Derived from the schema rather than written out twice: the enum is what the
# model is asked for, and this is the set this module will act on.
ACTION_VERBS: tuple[str, ...] = tuple(ACTION_SCHEMA["properties"]["action"]["enum"])


class ComputerUsePolicy:
    """A ``VisionPolicy`` that acts by coordinate, with no knowledge of the app."""

    identity = IDENTITY
    # What it perceives, declared so the runner can build the right observation
    # rather than guessing from the class name.
    modality = "pixels"

    def __init__(
        self,
        client: Any,
        *,
        history: int = 3,
        credentials: Any = None,
        objective_class: str = "",
        technique: str = "",
    ) -> None:
        self.client = client
        provider = getattr(getattr(client, "config", None), "provider", "anthropic")
        # The cohort names the probe, and a GPT probe reported as
        # "claude-computer-use" would put every trace under an identity that
        # did not produce it.
        self.identity = IDENTITY if provider == "anthropic" else f"{provider}-computer-use"
        self.version = getattr(getattr(client, "config", None), "model", "") or "unknown"
        self.history = history
        # Grey-box only. A comprehension run never constructs this with
        # credentials, and ``Scenario.validate`` refuses one that tries (§16.1).
        self.credentials = credentials
        self.objective_class = objective_class
        self.technique = technique
        self.spend_usd = 0.0
        self._trail: list[str] = []
        self._last_record: dict[str, Any] | None = None

    def reset(self, seed: int | None = None) -> None:
        """Start a run.

        The seed is deliberately unused. The variation between runs comes from
        the model, not from us: a probe whose behaviour we perturbed to make the
        lanes differ would be manufacturing the recurrence the view is supposed
        to reveal (§8.4). If a model turns out to be deterministic here, that is
        a fact about the deployment worth seeing rather than papering over.
        """
        self._trail = []
        self._last_record = None

    def decide(self, observation: Observation) -> Action:
        if observation.screenshot_png is None:
            raise RuntimeError(
                "the computer-use probe needs a screenshot and the substrate "
                "produced none. Point the run at a real browser."
            )
        # The cap is deliberately not set here. It used to be a hard-coded 2048,
        # which undercut the configured ceiling of 16000 — and with adaptive
        # thinking a step that thinks for a while spends the budget before it
        # writes a word, so the reply comes back empty and the step fails. That
        # is what ended a 34-step run against a live site: early steps were
        # short and fine, later ones on a harder goal were not. The configured
        # cap is the operator's decision and the probe has no business being
        # stricter than it.
        reply = self.client.complete(
            system=SYSTEM,
            content=self._prompt(observation),
            images=[observation.screenshot_png],
            schema=ACTION_SCHEMA,
        )
        self.spend_usd += reply.cost_usd or 0.0
        return self._to_action(observation, reply.data or {}, reply)

    # -- prompt -----------------------------------------------------------

    def _prompt(self, observation: Observation) -> str:
        width, height = png_size(observation.screenshot_png or b"")
        lines = [
            f"Goal: {observation.goal_text}",
            "",
            f"Current page: {observation.current_url or '(unknown)'}",
            f"Step: {observation.step_index + 1}",
            f"Image size: {width} x {height} pixels",
        ]
        if self.objective_class:
            lines.append(f"Objective class: {self.objective_class}")
        if self.credentials is not None:
            # Grey-box, and only grey-box: the scenario explicitly supplied
            # these, and the run records that it did. A black-box run never
            # reaches this branch. The model is given placeholder names, not
            # the values, so the provider never receives a secret; the runner
            # substitutes the value when the action is typed.
            from ..credentials import credential_placeholders

            placeholders = credential_placeholders(self.credentials)
            if placeholders:
                lines.append("")
                lines.append(
                    "The scenario supplies credentials. Do not type the values; "
                    "type the placeholder exactly as written. The harness "
                    "substitutes the real value at the keyboard and keeps the "
                    "placeholder in the trace:"
                )
                for name in placeholders:
                    lines.append(f"  {name}: " + "{{" + name + "}}")
        if self._trail:
            lines.append("")
            lines.append("What you have done so far:")
            lines.extend(f"  - {entry}" for entry in self._trail[-self.history :])
        lines.append("")
        lines.append("What is the single next action?")
        return "\n".join(lines)

    # -- answer -----------------------------------------------------------

    def _to_action(
        self, observation: Observation, data: dict[str, Any], reply: Any
    ) -> Action:
        verb = str(data.get("action") or "").strip().lower()
        if verb not in ACTION_VERBS:
            # No default action exists. `click` is the wrong guess in every
            # direction: it is not what the model said, it is not neutral, and
            # it is recorded as evidence. See `ProbeUnusable`.
            raise ProbeUnusable(_unusable_reply(reply, verb))
        x, y = _int(data.get("x")), _int(data.get("y"))
        to_x, to_y = _int(data.get("to_x")), _int(data.get("to_y"))
        key = str(data.get("key") or "").strip()
        target = str(data.get("target") or "").strip()
        reasoning = str(data.get("reasoning") or "").strip()
        button = "right" if verb == "right_click" else "left"
        clicks = 2 if verb == "double_click" else 1

        if verb == "press" and not key:
            # A press with no key cannot be carried out. It is not an
            # abstention — the model answered, just not with an action.
            raise ProbeUnusable(_unusable_reply(reply, f"{verb} with no key"))

        width, height = png_size(observation.screenshot_png or b"")
        pointer = verb in (
            "click", "double_click", "right_click", "hover", "type", "drag",
        )
        off_screen = pointer and not _in_viewport(x, y, width, height)
        if verb == "drag" and not off_screen:
            # Both ends of a drag have to be on the screen: a drag that ends
            # outside the window is not an attempt the probe made anywhere real.
            off_screen = not _in_viewport(to_x, to_y, width, height)
        if off_screen:
            # Outside the window. Counting it as an action would credit the
            # probe with an attempt it did not make anywhere real.
            self._trail.append(f"{verb} at ({x},{y}) — outside the window")
            self._last_record = self._record(
                observation, verb, x, y, target, reasoning, reply, "off_screen",
                end=(to_x, to_y) if verb == "drag" else None,
                key=key,
                button=button,
                clicks=clicks,
            )
            return Action(kind=ActionKind.SCROLL, scroll_delta=600)

        record = self._record(
            observation, verb, x, y, target, reasoning, reply, "",
            end=(to_x, to_y) if verb == "drag" else None,
            key=key,
            button=button,
            clicks=clicks,
        )

        if verb == "done":
            self._last_record = record
            self._trail.append("declared the goal accomplished")
            return Action(kind=ActionKind.DONE, believed_label=target or None)
        if verb == "abandon":
            self._last_record = record
            self._trail.append("could not see a way forward")
            return Action(kind=ActionKind.ABANDON)
        if verb == "scroll":
            self._last_record = record
            delta = _int(data.get("scroll_delta")) or 600
            self._trail.append(f"scrolled {delta}px")
            return Action(kind=ActionKind.SCROLL, scroll_delta=delta)
        if verb == "back":
            self._last_record = record
            self._trail.append("went back")
            return Action(kind=ActionKind.BACK)
        if verb == "type":
            self._last_record = record
            text = str(data.get("text") or "")
            self._trail.append(f"typed {text!r}")
            return Action(kind=ActionKind.TYPE, text=text)
        if verb == "press":
            self._last_record = record
            self._trail.append(f"pressed {key!r}")
            return Action(kind=ActionKind.PRESS, keys=key)
        described = f" (believed to be {target!r})" if target else ""
        if verb == "hover":
            self._last_record = record
            self._trail.append(f"hovered ({x},{y}){described}")
            return Action(
                kind=ActionKind.HOVER,
                point=(x, y),
                believed_label=target or None,
            )
        if verb == "drag":
            self._last_record = record
            self._trail.append(f"dragged ({x},{y}) to ({to_x},{to_y}){described}")
            return Action(
                kind=ActionKind.DRAG,
                point=(x, y),
                end_point=(to_x, to_y),
                believed_label=target or None,
            )
        if verb in ("right_click", "double_click"):
            self._last_record = record
            self._trail.append(f"{verb.replace('_', '-')}ed ({x},{y}){described}")
            return Action(
                kind=ActionKind.CLICK,
                point=(x, y),
                button=button,
                clicks=clicks,
                believed_label=target or None,
            )
        # click
        self._last_record = record
        self._trail.append(f"clicked ({x},{y}){described}")
        return Action(
            kind=ActionKind.CLICK,
            point=(x, y),
            believed_label=target or None,
        )

    def _record(
        self,
        observation: Observation,
        verb: str,
        x: int,
        y: int,
        target: str,
        reasoning: str,
        reply: Any,
        note: str,
        *,
        end: tuple[int, int] | None = None,
        key: str = "",
        button: str = "left",
        clicks: int = 1,
    ) -> dict[str, Any]:
        return {
            "step_index": observation.step_index,
            "action": verb,
            "point": [x, y],
            "end_point": list(end) if end is not None else None,
            "key": key or None,
            "button": button,
            "clicks": clicks,
            "target": target,
            "abstained": verb in ("abandon", "done"),
            "reached_goal": verb == "done",
            "off_screen": note == "off_screen",
            "reasoning": reasoning,
            "model": reply.model_version,
            "cost_usd": reply.cost_usd,
            "objective_class": self.objective_class,
            "technique": self.technique,
            "objective_achieved": bool(
                self.objective_class and verb == "done"
            ),
        }

    def probe_record(self) -> dict[str, Any] | None:
        return self._last_record


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def png_size(data: bytes) -> tuple[int, int]:
    """The image's own dimensions, read from its IHDR.

    The screenshot is the authority on the coordinate space it defines: the
    probe answers in image pixels, so the size has to come from the image rather
    than from a viewport the browser was asked for and may not have honoured.
    Returns ``(0, 0)`` for anything that is not a PNG, which callers read as
    "unknown" rather than as a window of no size.
    """
    if not data.startswith(PNG_SIGNATURE) or len(data) < 24:
        return (0, 0)
    if data[12:16] != b"IHDR":
        return (0, 0)
    return (
        int.from_bytes(data[16:20], "big"),
        int.from_bytes(data[20:24], "big"),
    )


def _in_viewport(x: int, y: int, width: int, height: int) -> bool:
    if width <= 0 or height <= 0:
        return True  # unknown geometry: do not invent a refusal
    return 0 <= x < width and 0 <= y < height


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _unusable_reply(reply: Any, verb: str) -> str:
    """Say enough about the failure to diagnose it from the run's notes alone.

    The reply is quoted because the cause is usually visible in it: an endpoint
    that ignored the requested schema answers in prose, and an operator who can
    read that prose knows in one line that the fault is the deployment rather
    than the application under test.
    """
    seen = str(getattr(reply, "text", "") or "").strip()
    if len(seen) > 240:
        seen = seen[:240] + "…"
    stop = str(getattr(reply, "stop_reason", "") or "")
    if not seen and stop == "max_tokens":
        # The actionable one, and worth its own sentence: an empty reply that
        # stopped on the token ceiling is a budget problem, not a silent model.
        # Raising the cap fixes it; retrying does not.
        return (
            "the model hit its token ceiling before writing an answer, so the "
            "reply was empty. With adaptive thinking the budget can be spent "
            "before any output — raise CLICKTHROUGH_MAX_TOKENS."
        )
    return (
        f"the model replied with no usable action (action={verb!r}, "
        f"model={getattr(reply, 'model_version', '') or 'unknown'}"
        + (f", stop_reason={stop!r}" if stop else "")
        + f"). The reply was: {seen or '(empty)'}"
    )
