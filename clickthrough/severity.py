"""Severity composition. Design §8.2, §6.3 rule 4, §15 open question 2.

**No single Jev score for severity.** Jev's Choice and Score outputs were
measured substantially overconfident and its Score levels are weakly calibrated
numerically, so severity is composed in our code from deterministic facts plus
decomposed judgments.

The composition below is a *proposal*, because §15 open question 2 leaves the
exact function undefined and calls it "the number customers will argue with
most". Three properties are deliberate and non-negotiable:

1. **Saturating.** Facts combine by probabilistic OR, so a long confused run
   cannot inflate severity past 1 by accumulating small findings, and a single
   hard fact (an unrecovered error) dominates.
2. **Decomposed and inspectable.** Every call returns its own breakdown, so the
   ranking can be argued with line by line instead of as a single opaque number.
3. **Facts outweigh opinions.** A model judgment enters at reduced weight and
   only above the tenant's confidence floor; below the floor it is retained for
   training and never surfaced (§7).

The *weights* are configuration, not code. A customer who argues with the
number should not have to edit this module to change it. ``SeverityConfig``
holds every hand-set number — the fact weights, the judgment weights, the
judgment confidence scale, the recurrence floor and ceiling, and the
finding-kind multiplier — and loads from a JSON file named by
``CLICKTHROUGH_SEVERITY_CONFIG``. The defaults are the numbers this repo ships
and every figure in the report was produced with them. Each breakdown records
the weights it applied, so a severity states the numbers behind it rather than
the ``severity.py`` line they were typed on; that is the same provenance §8.1
requires of every other number in the product.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from .schema import (
    Attributability,
    Fact,
    FactKind,
    Judgment,
    JudgmentKind,
)

# Names the JSON file that overrides the weights below, mirroring the
# convention retrieval.py uses for ``CLICKTHROUGH_REPO_CONFIG``.
ENV_SEVERITY_CONFIG = "CLICKTHROUGH_SEVERITY_CONFIG"

# Deterministic fact weights. These are the load-bearing numbers: they are
# recomputable, and a customer can disagree with a weight without disputing any
# observation.
FACT_WEIGHTS: dict[FactKind, float] = {
    FactKind.ERROR_UNRECOVERED: 0.95,
    FactKind.ABANDONMENT: 0.80,
    FactKind.HIT_TARGET_MISS: 0.55,
    FactKind.DEAD_END: 0.60,
    FactKind.ERROR_ENCOUNTERED: 0.45,
    FactKind.REVERSAL: 0.45,
    FactKind.REPEATED_ACTION: 0.40,
    FactKind.STATE_REENTRY: 0.30,
    FactKind.NETWORK_ERROR: 0.35,
    FactKind.CONSOLE_ERROR: 0.20,
    FactKind.ERROR_RECOVERED: 0.10,
    # Weak signals are present but visibly demoted (§2.5). Long dwell is
    # weakest of all: a slow step usually means a slow vision model.
    FactKind.OFF_PATH_STEP: 0.12,
    FactKind.LONG_DWELL: 0.04,
}

# Judgment contribution by kind and value. Reduced weights: a model opinion
# moves the ranking, it does not set it.
#
# The friction-type weights are the *root-cause* weights and are set high on
# purpose. A control that cannot be found, or whose label disagrees with where
# it goes, is a cause; "the agent struggled on this screen" is a symptom. Left
# to accumulate facts alone, symptoms outrank causes — a confused run piles up
# dead ends and re-entries and buries the single mislabelled control that
# caused all of them. That inversion is the failure mode this weighting
# exists to prevent.
JUDGMENT_WEIGHTS: dict[tuple[JudgmentKind, str], float] = {
    (JudgmentKind.ATTRIBUTABILITY, Attributability.APP_COMMUNICATED_POORLY.value): 0.35,
    (JudgmentKind.ATTRIBUTABILITY, Attributability.AGENT_ERRED.value): -0.30,
    (JudgmentKind.STEP_PLAUSIBILITY, "no"): 0.22,
    (JudgmentKind.GOAL_REACHABLE, "no"): 0.45,
    (JudgmentKind.FRICTION_TYPE, "mislabelled_control"): 0.80,
    (JudgmentKind.FRICTION_TYPE, "occluded_control"): 0.72,
    (JudgmentKind.FRICTION_TYPE, "unlabelled_control"): 0.68,
    (JudgmentKind.FRICTION_TYPE, "could_not_find_control"): 0.66,
    (JudgmentKind.FRICTION_TYPE, "unclear_label"): 0.55,
    (JudgmentKind.FRICTION_TYPE, "slow_response"): 0.18,
    (JudgmentKind.FRICTION_TYPE, "agent_error"): -0.30,
}

# Finding-kind multiplier, applied after composition. Transparent and arguable:
# a customer can dispute one number without disputing any observation.
#
# Causes rank above symptoms. A comprehension failure is real evidence and stays
# on the list; it is not allowed to outrank a control that caused it, because a
# reader who fixes the top item should be fixing a cause.
FINDING_KIND_MULTIPLIER: dict[str, float] = {
    "unreachable_goal": 1.0,
    "mislabelled_control": 1.0,
    "undiscoverable_route_forward": 1.0,
    "unnamed_control": 0.95,
    "unnecessary_click": 0.90,
    "unnecessary_screen": 0.70,
    "comprehension_failure": 0.55,
}

# Judgment weights are also scaled by this, so the whole model contribution
# stays strictly below the deterministic contribution's influence.
JUDGMENT_SCALE = 0.85

# A finding supported by recurrence across most lanes is structural (§8.4).
RECURRENCE_FLOOR = 0.70
RECURRENCE_CEILING = 1.0

# Ranges a weight may take. A fact term is a probability OR'd into the total,
# so it must lie in [0, 1]. A judgment weight is signed — ``agent_erred``
# subtracts — so it may be negative. The scale keeps the model contribution
# below the deterministic one, and a finding-kind multiplier only ever demotes;
# a value above 1 would invert the cause-above-symptom ordering the multiplier
# exists to enforce, so it is refused rather than accepted.
FACT_RANGE = (0.0, 1.0)
JUDGMENT_RANGE = (-1.0, 1.0)
UNIT_RANGE = (0.0, 1.0)

# The keys a weights file may set. A file is an *override*: it names only the
# weights a tenant disagrees with, and the rest keep their defaults.
_JSON_KEYS = frozenset(
    {
        "fact_weights",
        "judgment_weights",
        "finding_kind_multiplier",
        "judgment_scale",
        "recurrence_floor",
        "recurrence_ceiling",
    }
)

# JSON has no comments, so one leading "_comment" string is carried and
# ignored: a customer can keep their reasoning beside the numbers without
# opening the door to keys that look like settings but are not. It is a named
# exception, not a general escape from the unknown-key check.
_COMMENT_KEY = "_comment"


def _require_number(where: str, value: Any, low: float, high: float) -> float:
    """A number in range, or a loud failure. A silently dropped weight is worse.

    ``bool`` is an ``int`` in Python, so it is rejected explicitly: ``true``
    written where a weight belongs is a mistake, not the number 1.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} must be a number, got {value!r}")
    if not low <= float(value) <= high:
        raise ValueError(f"{where} = {value!r} is outside the range [{low}, {high}]")
    return float(value)


def _parse_fact_weights(raw: Any) -> dict[FactKind, float]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("fact_weights must be an object mapping a fact kind to a number")
    out: dict[FactKind, float] = {}
    for name, value in raw.items():
        try:
            kind = FactKind(str(name))
        except ValueError:
            known = ", ".join(k.value for k in FactKind)
            raise ValueError(f"unknown fact kind {name!r}; known: {known}") from None
        out[kind] = value
    return out


def _parse_judgment_weights(raw: Any) -> dict[tuple[JudgmentKind, str], float]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("judgment_weights must be an object mapping a judgment to a number")
    out: dict[tuple[JudgmentKind, str], float] = {}
    for key, value in raw.items():
        kind_name, sep, option = str(key).partition("=")
        if not sep or not option:
            raise ValueError(
                f"judgment weight key {key!r} must read 'kind=value', e.g. "
                "'friction_type=mislabelled_control'"
            )
        try:
            kind = JudgmentKind(kind_name)
        except ValueError:
            known = ", ".join(k.value for k in JudgmentKind)
            raise ValueError(
                f"unknown judgment kind {kind_name!r}; known: {known}"
            ) from None
        out[(kind, option)] = value
    return out


def _parse_multipliers(raw: Any) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("finding_kind_multiplier must be an object mapping a finding kind to a number")
    return {str(k): v for k, v in raw.items()}


def _assert_known_judgment_values(weights: Mapping[tuple[JudgmentKind, str], float]) -> None:
    """Refuse a weight keyed to an option the taxonomy does not contain.

    A mistyped option fails here. Everywhere else it would fail silently: the
    weight would simply never match, and the severity would come out wrong and
    look authoritative. The friction and attributability vocabularies are
    closed (§6.3 rule 5), so a value outside them is a typo by construction.
    The import is local because a taxonomy lives above this module; severity
    depends on ``schema`` alone at import time.
    """
    from .judge.taxonomy import ABSTAIN, friction_values

    closed = {
        JudgmentKind.ATTRIBUTABILITY: frozenset(a.value for a in Attributability),
        JudgmentKind.FRICTION_TYPE: frozenset(friction_values()),
        JudgmentKind.STEP_PLAUSIBILITY: frozenset(("yes", "no", ABSTAIN)),
        JudgmentKind.GOAL_REACHABLE: frozenset(("yes", "no", ABSTAIN)),
    }
    for kind, value in weights:
        allowed = closed.get(kind)
        if allowed is not None and value not in allowed:
            raise ValueError(
                f"unknown {kind.value} option {value!r}; known: {', '.join(sorted(allowed))}"
            )


@dataclass(frozen=True)
class SeverityConfig:
    """Every hand-set number severity is composed from.

    Frozen because it is shared: the module default is one object, and a caller
    that could mutate it would change every severity in the process. Validation
    is deliberately loud (unknown key, unknown option, non-number, out-of-range)
    because the failure this must not have is a typo that is ignored, leaving a
    severity that is wrong and looks authoritative. A file is an override: keys
    it omits keep their defaults.
    """

    fact_weights: Mapping[FactKind, float] = field(
        default_factory=lambda: dict(FACT_WEIGHTS)
    )
    judgment_weights: Mapping[tuple[JudgmentKind, str], float] = field(
        default_factory=lambda: dict(JUDGMENT_WEIGHTS)
    )
    finding_kind_multiplier: Mapping[str, float] = field(
        default_factory=lambda: dict(FINDING_KIND_MULTIPLIER)
    )
    judgment_scale: float = JUDGMENT_SCALE
    recurrence_floor: float = RECURRENCE_FLOOR
    recurrence_ceiling: float = RECURRENCE_CEILING
    # Where the weights came from: "defaults", or the path of the file loaded.
    # Recorded so a severity can name its provenance, not just its value.
    source: str = "defaults"

    def __post_init__(self) -> None:
        facts: dict[FactKind, float] = {}
        for key, value in self.fact_weights.items():
            if not isinstance(key, FactKind):
                raise ValueError(f"unknown fact kind {key!r}")
            facts[key] = _require_number(
                f"fact weight for {key.value}", value, *FACT_RANGE
            )
        object.__setattr__(self, "fact_weights", MappingProxyType(facts))

        judgments: dict[tuple[JudgmentKind, str], float] = {}
        for key, value in self.judgment_weights.items():
            if (
                not isinstance(key, tuple)
                or len(key) != 2
                or not isinstance(key[0], JudgmentKind)
                or not isinstance(key[1], str)
                or not key[1]
            ):
                raise ValueError(
                    f"malformed judgment weight key {key!r}; expected (JudgmentKind, value)"
                )
            judgments[key] = _require_number(
                f"judgment weight for {key[0].value}={key[1]}", value, *JUDGMENT_RANGE
            )
        object.__setattr__(self, "judgment_weights", MappingProxyType(judgments))

        multipliers: dict[str, float] = {}
        for key, value in self.finding_kind_multiplier.items():
            if key not in FINDING_KIND_MULTIPLIER:
                known = ", ".join(sorted(FINDING_KIND_MULTIPLIER))
                raise ValueError(f"unknown finding kind {key!r}; known: {known}")
            multipliers[key] = _require_number(
                f"finding-kind multiplier for {key}", value, *UNIT_RANGE
            )
        object.__setattr__(
            self, "finding_kind_multiplier", MappingProxyType(multipliers)
        )

        object.__setattr__(
            self,
            "judgment_scale",
            _require_number("judgment_scale", self.judgment_scale, *UNIT_RANGE),
        )
        object.__setattr__(
            self,
            "recurrence_floor",
            _require_number("recurrence_floor", self.recurrence_floor, *UNIT_RANGE),
        )
        object.__setattr__(
            self,
            "recurrence_ceiling",
            _require_number("recurrence_ceiling", self.recurrence_ceiling, *UNIT_RANGE),
        )
        if self.recurrence_floor > self.recurrence_ceiling:
            raise ValueError("recurrence_floor must not exceed recurrence_ceiling")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, source: str = "defaults") -> "SeverityConfig":
        if not isinstance(data, Mapping):
            raise ValueError("a severity config must be a JSON object")
        unknown = sorted(set(data) - _JSON_KEYS - {_COMMENT_KEY})
        if unknown:
            known = ", ".join(sorted(_JSON_KEYS))
            raise ValueError(
                f"unknown severity config key(s): {', '.join(unknown)}; expected any of {known}"
            )
        config = cls(
            fact_weights={**FACT_WEIGHTS, **_parse_fact_weights(data.get("fact_weights"))},
            judgment_weights={
                **JUDGMENT_WEIGHTS,
                **_parse_judgment_weights(data.get("judgment_weights")),
            },
            finding_kind_multiplier={
                **FINDING_KIND_MULTIPLIER,
                **_parse_multipliers(data.get("finding_kind_multiplier")),
            },
            judgment_scale=data.get("judgment_scale", JUDGMENT_SCALE),
            recurrence_floor=data.get("recurrence_floor", RECURRENCE_FLOOR),
            recurrence_ceiling=data.get("recurrence_ceiling", RECURRENCE_CEILING),
            source=source,
        )
        _assert_known_judgment_values(config.judgment_weights)
        return config

    @classmethod
    def load(cls, path: str | Path) -> "SeverityConfig":
        p = Path(path)
        try:
            text = p.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"severity config {p} could not be read: {exc}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"severity config {p} is not valid JSON: {exc}") from exc
        return cls.from_dict(data, source=str(p))

    @classmethod
    def from_env(cls) -> "SeverityConfig":
        """The file named by ``CLICKTHROUGH_SEVERITY_CONFIG``, or the defaults.

        Absent the variable the defaults apply, so a checkout with no
        configuration behaves exactly as before. A file that is named but
        unreadable or invalid raises: composing severity from silently-ignored
        weights is worse than not composing it at all.
        """
        path = os.environ.get(ENV_SEVERITY_CONFIG)
        if not path:
            return DEFAULT_CONFIG
        return cls.load(path)

    def to_dict(self) -> dict[str, Any]:
        """The weights as a JSON-shaped object, for writing a starting file."""
        return {
            "fact_weights": {k.value: v for k, v in self.fact_weights.items()},
            "judgment_weights": {
                f"{k.value}={v}": w for (k, v), w in self.judgment_weights.items()
            },
            "finding_kind_multiplier": dict(self.finding_kind_multiplier),
            "judgment_scale": self.judgment_scale,
            "recurrence_floor": self.recurrence_floor,
            "recurrence_ceiling": self.recurrence_ceiling,
        }


# The shipped weights. Every figure in the report so far was produced with them.
DEFAULT_CONFIG = SeverityConfig()


@dataclass
class Severity:
    value: float
    breakdown: dict[str, float] = field(default_factory=dict)
    excluded_judgments: int = 0
    # "defaults" or the path of the weights file, so the number names where it
    # came from.
    weights_source: str = "defaults"

    def to_dict(self) -> dict:
        return {
            "value": round(self.value, 4),
            "breakdown": {k: round(v, 4) for k, v in self.breakdown.items()},
            "excluded_judgments": self.excluded_judgments,
            "weights_source": self.weights_source,
        }


def _or_combine(weights: Iterable[float]) -> float:
    """1 - Π(1 - w). Saturating, so accumulation cannot exceed 1."""
    remaining = 1.0
    for w in weights:
        w = min(max(w, 0.0), 0.999)
        remaining *= 1.0 - w
    return 1.0 - remaining


def compose(
    facts: Iterable[Fact],
    judgments: Iterable[Judgment] = (),
    confidence_floor: float = 0.0,
    recurrence: tuple[int, int] | None = None,
    kind: str | None = None,
    config: SeverityConfig | None = None,
) -> Severity:
    """Compose severity from deterministic facts plus decomposed judgments.

    ``kind`` selects the finding-kind multiplier, which is what keeps causes
    ranked above symptoms. ``config`` supplies the weights and defaults to the
    environment's, so a tenant who disagrees with a number changes a file and
    not this function. Each weight that entered the sum is written into the
    breakdown, alongside the sums it produced.
    """
    config = config or SeverityConfig.from_env()
    fact_list = list(facts)
    judgment_list = list(judgments)

    breakdown: dict[str, float] = {}
    fact_terms: list[float] = []
    for f in fact_list:
        weight = config.fact_weights.get(f.kind, 0.0)
        if weight <= 0:
            continue
        fact_terms.append(weight)
        breakdown[f"fact:{f.kind.value}"] = breakdown.get(f"fact:{f.kind.value}", 0.0) + weight
        breakdown[f"weight:fact:{f.kind.value}"] = weight

    deterministic = _or_combine(fact_terms)

    excluded = 0
    judgment_terms: list[float] = []
    scaled = False
    for j in judgment_list:
        if j.confidence < confidence_floor:
            # Below the floor: retained for training, never surfaced. §7.
            excluded += 1
            continue
        raw = config.judgment_weights.get((j.kind, j.value), 0.0)
        if raw == 0.0:
            continue
        scaled = True
        contribution = raw * j.confidence * config.judgment_scale
        if contribution >= 0:
            judgment_terms.append(contribution)
        breakdown[f"judgment:{j.kind.value}={j.value}"] = contribution
        breakdown[f"weight:judgment:{j.kind.value}={j.value}"] = raw

    model_term = _or_combine(judgment_terms)
    if scaled:
        breakdown["weight:judgment_scale"] = config.judgment_scale

    # Facts dominate; judgments add on top without displacing them. A negative
    # judgment (agent erred) does not erase an observation of a dead end, but a
    # strongly negative one suppresses the ranking — handled by the caller
    # through attributability, not by deleting the fact.
    combined = _or_combine([deterministic, model_term])

    recurrence_factor = 1.0
    if recurrence:
        seen, total = recurrence
        if total > 0:
            ratio = seen / total
            if ratio >= config.recurrence_floor:
                recurrence_factor = config.recurrence_ceiling
                breakdown["recurrence:structural"] = config.recurrence_ceiling
                breakdown["weight:recurrence_floor"] = config.recurrence_floor
            else:
                recurrence_factor = 0.6 + 0.4 * ratio
                breakdown["recurrence:incidental"] = recurrence_factor

    kind_factor = config.finding_kind_multiplier.get(kind or "", 1.0)
    value = min(1.0, combined * recurrence_factor * kind_factor)
    breakdown["deterministic"] = deterministic
    breakdown["model"] = model_term
    if kind and kind_factor != 1.0:
        breakdown[f"kind:{kind}"] = kind_factor
    return Severity(
        value=value,
        breakdown=breakdown,
        excluded_judgments=excluded,
        weights_source=config.source,
    )


def compose_episode_judgment_penalty(
    judgments: Iterable[Judgment],
    confidence_floor: float = 0.0,
    config: SeverityConfig | None = None,
) -> float:
    """Convenience for callers that only want the decomposed judgment term."""
    config = config or SeverityConfig.from_env()
    terms = []
    for j in judgments:
        if j.confidence < confidence_floor or not j.provenance.is_model:
            continue
        raw = config.judgment_weights.get((j.kind, j.value), 0.0)
        if raw > 0:
            terms.append(raw * j.confidence * config.judgment_scale)
    return _or_combine(terms)


def tier_label(value: float) -> str:
    if value >= 0.75:
        return "severe"
    if value >= 0.5:
        return "high"
    if value >= 0.3:
        return "moderate"
    if value > 0:
        return "low"
    return "none"
