"""The vision policy seam, and the contamination wall. Design §2.3, §11.

**Hard wall: no path, no route hint, no repository knowledge, no expected
action ever reaches a test agent.** Contamination makes the comprehension
measurement meaningless, so the wall is a type, not a convention:
``Observation`` is the only thing a policy ever receives, and it is
constructible from exactly two things — the goal and the current rendered
screen. There is no field for a route, a repository, or an expected action,
because there is no legitimate use for one.

``assert_observation_clean`` is the security-style check §11 requires in CI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol, Sequence, runtime_checkable

from ..apps.base import RenderedScreen
from ..schema import Action


@dataclass(frozen=True)
class Control:
    """One control as the agent perceives it. Carries no semantics beyond what
    is painted on the screen — no destination, no purpose, no correctness."""

    ref: str
    role: str
    label: str
    enabled: bool = True


@dataclass(frozen=True)
class Observation:
    """Everything a test agent is allowed to know. §2.3.

    Deliberately minimal. If a field would tell the agent where to go, it does
    not belong here.
    """

    goal_text: str
    screen_text: str
    controls: tuple[Control, ...]
    current_url: str
    step_index: int
    # The same screen, in another modality. A real computer-use agent is shown
    # pixels, and a policy that is shown text instead is being handed a cleaner
    # rendering than any real agent gets — which would inflate the measurement
    # rather than make it. It is the *same screen*: no route, no repository, no
    # expected action. ``assert_observation_clean`` treats the bytes as a
    # possible smuggling channel and scans them accordingly.
    screenshot_png: bytes | None = None

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(c.ref for c in self.controls)


def build_observation(
    goal_text: str,
    rendered: RenderedScreen,
    step_index: int,
    screenshot: bytes | None = None,
    include_text: bool = True,
) -> Observation:
    """The only sanctioned constructor. Reads the rendered screen, nothing else.

    ``screenshot`` is the capture the substrate already took of this same
    screen. Passing anything else here — a stored artifact from another step, a
    page fetched separately — would be a different observation wearing this
    one's type.

    ``include_text=False`` is for a probe that perceives pixels. The rendered
    text and the affordance list are a *cleaner* view of the screen than any
    image — pre-segmented, pre-named, with the layout already resolved — so a
    probe handed both is stronger than the agent it stands in for, and the
    comprehension it reports is not the comprehension being measured (§3). The
    text is still recorded for the trace and the reviewer; it just does not
    reach the thing doing the navigating.
    """
    return Observation(
        goal_text=goal_text,
        screen_text=rendered.text if include_text else "",
        controls=tuple(
            Control(ref=n.ref, role=n.role, label=n.label, enabled=n.enabled)
            for n in rendered.visible_nodes
        )
        if include_text
        else (),
        current_url=rendered.route,
        step_index=step_index,
        screenshot_png=screenshot,
    )


@runtime_checkable
class VisionPolicy(Protocol):
    """A computer-use VLM, behind a seam. §2.3.

    Implementations: a scripted stand-in for the defect suite, and a real
    vision model for a pilot. The runner loop does not know which it holds.
    """

    identity: str
    version: str

    def decide(self, observation: Observation) -> Action:
        """Infer the next action from the goal and the current screen alone."""

    def reset(self, seed: int | None = None) -> None:
        """Clear per-run state.

        ``seed`` varies per run. N runs of a scenario must be N independent
        draws, not one trajectory repeated: a single trajectory replicated
        eight times makes the recurrence view (§8.4) meaningless, because every
        episode would appear in every lane by construction. A stochastic
        implementation may ignore the seed and rely on sampling temperature
        instead; a deterministic stand-in must not.
        """


# --------------------------------------------------------------------------
# Contamination guard
# --------------------------------------------------------------------------

# Phrases and identifiers that would betray repository content reaching a test
# agent. The implementation identifiers are the sharper half of this list: none
# of them can appear on a rendered screen, so any occurrence is a leak rather
# than a coincidence.
_LEAK_PHRASES = (
    "expected action",
    "necessary path",
    "minimal path",
    "click here to",
    "the correct",
    "you should click",
    "next step is",
    "route table",
    "source code",
    # Implementation identifiers from the app model. A rendered screen never
    # says "navigates_to"; a leaked source dump does.
    "navigates_to",
    "submits_form",
    "success_screen",
    "start_screen",
    "required_screens",
    "known_defect",
    "blocked_screens",
    "occluded_by",
    "requires_hover",
    "minimal_route",
)


# The exact fields an observation may carry. A regression that adds a field —
# a route, an expected action, a repository path — breaks the freeze test in
# tests/test_contamination.py. §11.
#
# ``screenshot_png`` was added deliberately, and the distinction is the whole
# reason this set is still worth freezing: every other field names *knowledge*
# the agent is entitled to, and a new one would be a leak. This one names a
# second *modality* of a screen the agent is already shown. Removing the freeze
# would let a route in; adding a modality does not, and refusing it would mean
# the real policy could never see what a real agent sees.
OBSERVATION_FIELDS = frozenset(
    {
        "goal_text",
        "screen_text",
        "controls",
        "current_url",
        "step_index",
        "screenshot_png",
    }
)


def _png_text_chunks(data: bytes) -> list[str]:
    """Text-bearing payloads embedded in a PNG.

    Pixels can carry prose: ``tEXt``, ``iTXt``, ``zTXt``, ``eXIf`` and any
    future ancillary chunk all hold arbitrary bytes alongside the image. That
    makes a screenshot a smuggling channel, and a channel the wall does not
    inspect is not a wall.
    """
    out: list[str] = []
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return out
    offset = 8
    while offset + 8 <= len(data):
        length = int.from_bytes(data[offset : offset + 4], "big")
        kind = data[offset + 4 : offset + 8]
        start = offset + 8
        end = start + length
        if end > len(data):
            break
        if kind not in (b"IDAT", b"IEND"):
            out.append(data[start:end].decode("latin-1", errors="replace"))
        if kind == b"IEND":
            break
        offset = end + 4  # skip the CRC
    return out


def assert_observation_clean(
    observation: Observation,
    forbidden: Sequence[str] = (),
) -> None:
    """Raise if the observation carries anything it must not. §11, §2.3.

    Two checks, both aimed at real regressions:

    1. No phrase betraying a known expected action.
    2. No repository token — the reviewer's correctness key is the only place
       repository knowledge exists, and it runs strictly downstream.

    The structural half of the wall is covered elsewhere, because it is a
    different kind of claim: ``OBSERVATION_FIELDS`` freezes what an observation
    can carry, and the render tests assert that hidden controls (below the
    fold, occluded, hover-only) never appear on the screen a probe is shown.
    Screen *ids* are deliberately not treated as contamination here: a visible
    "Team" nav link legitimately names a destination, and forbidding that would
    flag an affordance as a leak.
    """
    haystack = "\n".join(
        [
            observation.goal_text,
            observation.screen_text,
            observation.current_url,
            *[c.label for c in observation.controls],
            *[c.ref for c in observation.controls],
        ]
    )
    lowered = haystack.lower()

    for phrase in _LEAK_PHRASES:
        if phrase in lowered:
            raise AssertionError(
                f"contamination: the observation contains {phrase!r}. No path, route "
                "hint, or expected action may reach a test agent (design §2.3)."
            )

    for token in forbidden:
        if not token or len(token) < 3:
            continue
        if re.search(rf"(?<![a-z0-9_]){re.escape(token.lower())}(?![a-z0-9_])", lowered):
            raise AssertionError(
                f"contamination: the observation mentions {token!r}. No repository "
                "knowledge may reach a test agent (design §2.3)."
            )

    # The screenshot is text-scanned too. It is not enough that the *typed*
    # fields are clean: a PNG can carry a caption, and an agent shown a picture
    # with the route written in its metadata has been told the route.
    if observation.screenshot_png:
        embedded = "\n".join(_png_text_chunks(observation.screenshot_png)).lower()
        for phrase in _LEAK_PHRASES:
            if phrase in embedded:
                raise AssertionError(
                    f"contamination: the screenshot's metadata contains {phrase!r}. "
                    "A rendered screen carries pixels; anything else carried "
                    "alongside them is a leak (design §2.3)."
                )
        for token in forbidden:
            if not token or len(token) < 3:
                continue
            if re.search(rf"(?<![a-z0-9_]){re.escape(token.lower())}(?![a-z0-9_])", embedded):
                raise AssertionError(
                    f"contamination: the screenshot's metadata mentions {token!r}. "
                    "No repository knowledge may reach a test agent (design §2.3)."
                )


def contamination_tokens(repo_ref: str | None) -> list[str]:
    """Repository strings a legitimate observation must never contain.

    Only the whole reference, plus fragments that look like paths or hostnames.
    Bare words are deliberately *not* tokens: a repository owned by "northwind"
    serving a product called Northwind would otherwise fail its own
    contamination check on every run, because the product name is legitimately
    painted on the screen. A guard that fires on the product's own name is one
    that gets disabled, so the implementation-identifier list above does the
    real work.
    """
    if not repo_ref:
        return []
    tokens = [repo_ref]
    tokens.extend(
        part
        for part in re.split(r"[\s,;]+", repo_ref)
        if len(part) >= 5 and ("/" in part or "." in part)
    )
    return sorted(set(tokens))
