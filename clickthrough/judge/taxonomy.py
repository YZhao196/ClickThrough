"""Frozen, versioned taxonomies. Design §6.3 rule 5.

Option wording moved 32.5% of answers in one independent audit (AUROC 0.81 →
0.58). Two consequences are enforced here:

1. A released taxonomy version is immutable. ``FrozenTaxonomy`` has no mutation
   path for its options, and the version string is bound to a hash of them, so
   a silent edit changes the version rather than the meaning of past answers.
2. Taxonomy versions are stored with every judgment and changes are never
   retroactive. A judgment answered under v1 keeps saying v1 forever.

The abstain option is a member of every Choice set rather than a special case
in code, because without one the engine picks the least-wrong answer at high
confidence. Independent testing found 86% of answerable cases returned at
exactly 1.00 confidence, and 0 of 30 out-of-scope inputs flagged.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable

# The wording of this option is load-bearing and must not be reworded in place.
ABSTAIN = "not_determinable_from_this_evidence"


@dataclass(frozen=True)
class Option:
    value: str
    description: str


@dataclass(frozen=True)
class FrozenTaxonomy:
    """An immutable, versioned option set."""

    name: str
    release: str
    options: tuple[Option, ...]
    includes_abstain: bool = True

    @property
    def version(self) -> str:
        """Version bound to the option wording, not to a date.

        So an edit cannot masquerade as the same version. A change produces a
        new version, and past judgments keep citing the old one.
        """
        payload = "|".join(f"{o.value}:{o.description}" for o in self.options)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
        return f"{self.release}+{digest}"

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(o.value for o in self.options)

    def option(self, value: str) -> Option | None:
        return next((o for o in self.options if o.value == value), None)

    def render(self) -> str:
        """The option block handed to the engine, one option per line."""
        return "\n".join(f"- {o.value}: {o.description}" for o in self.options)


def _friction_options() -> tuple[Option, ...]:
    """Why a step failed. The vocabulary is closed and the wording is frozen."""
    return (
        Option("could_not_find_control",
               "The control needed to proceed was not apparent on the screen."),
        Option("unlabelled_control",
               "A control was present but carried no name or label."),
        Option("unclear_label",
               "A control's wording did not indicate what it would do."),
        Option("mislabelled_control",
               "A control's wording indicated something different from its effect."),
        Option("occluded_control",
               "A control was covered or obscured by another element."),
        Option("disabled_control",
               "The control needed to proceed was present but not available."),
        Option("slow_response",
               "The screen did not respond within the time the model allowed."),
        Option("unexpected_navigation",
               "The action led somewhere the model did not appear to intend."),
        Option("agent_error",
               "The action was inconsistent with the goal and the screen as rendered."),
        Option(ABSTAIN,
               "The evidence supplied does not determine which of these applies."),
    )


FRICTION_TAXONOMY_V1 = FrozenTaxonomy(
    name="friction_type",
    release="friction-v1",
    options=_friction_options(),
)

# Registry of every released version. Look-up by version string is how a
# historical judgment is rendered with the wording it was answered under.
_RELEASED: dict[str, FrozenTaxonomy] = {FRICTION_TAXONOMY_V1.version: FRICTION_TAXONOMY_V1}


def released() -> dict[str, FrozenTaxonomy]:
    return dict(_RELEASED)


def release(taxonomy: FrozenTaxonomy) -> FrozenTaxonomy:
    """Publish a new version. Never replaces an existing one."""
    if taxonomy.version in _RELEASED:
        raise ValueError(f"taxonomy version {taxonomy.version} is already released")
    _RELEASED[taxonomy.version] = taxonomy
    return taxonomy


def friction_values() -> tuple[str, ...]:
    return FRICTION_TAXONOMY_V1.values


def assert_abstain_present(options: Iterable[Option], context: str) -> None:
    """Every Choice set includes an explicit abstain option. §6.3 rule 2."""
    values = {o.value for o in options}
    if ABSTAIN not in values:
        raise ValueError(
            f"Choice set {context!r} has no abstain option. Without one, the engine "
            "picks the least-wrong answer at high confidence (design §6.3 rule 2)."
        )
