"""Calibration and confidence gating. Design §7.

Three findings from independent measurement shape this module, and each is
handled rather than noted:

- **Out-of-the-box calibration is not usable.** One out-of-distribution study
  measured ECE 0.107 against a 0.024 noise floor, with errors running in
  *opposite directions* by question type (yes/no underconfident, Choice and
  Score overconfident). So calibration is per question family and fits both a
  slope and an intercept — a single global temperature cannot fix errors that
  point in two directions.
- **Cold start is an onboarding cost, not an optimisation.** Roughly 50 labelled
  decisions per tenant to fit a slope and refit an intercept; that cut ECE by
  74% in one study. ``MIN_LABELS`` encodes that expectation, and the store
  reports how far a tenant is from it.
- **Below the floor, a judgment is retained for training but never surfaced.**
  Thresholds belong at the extremes, around 0.2 and 0.9, rather than the middle
  where signal is weakest.

**Where the labels come from.** Confirmation and dismissal of findings in the
review UI (§8) is the labelling stream. A confirmed finding endorses the
judgment attached to it; a dismissal does not. That is the mapping
``observations_from_labels`` implements, and it is why the review UI is not
optional.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from .schema import Label, utc_now

# Roughly 50 labelled decisions to fit a slope and refit an intercept (§7).
MIN_LABELS = 50

# Thresholds belong at the extremes. Below the floor, a judgment is retained
# for training and never surfaced; above the ceiling it is surfaced without
# suppression.
DEFAULT_FLOOR = 0.2
DEFAULT_CEILING = 0.9

# Fitting hyperparameters. Deliberately small and deterministic: this is a
# two-parameter fit, not a modelling exercise.
L2 = 0.25
# Coarse slope grid, then one refinement pass around the winner. See ``fit``
# for why this problem is solved directly rather than iteratively.
SLOPE_GRID = (
    0.02, 0.05, 0.08, 0.12, 0.18, 0.25, 0.35, 0.5, 0.7, 1.0, 1.4, 2.0, 3.0, 5.0,
)
REFINE_POINTS = 25
BISECTION_STEPS = 60
INTERCEPT_RANGE = 12.0

# Logit compression. A saturated engine returns exactly 1.00, whose logit is
# infinite, so the extreme has to be pulled in before a fit can be conditioned
# on it. 1e-3 puts a stated 1.00 at a logit of about 6.9, which is large enough
# to preserve the ordering and small enough that the fit does not chase a
# clamp artifact. This is label smoothing by another name, and it is the reason
# the fitted mapping can move a saturated 1.00 at all.
_EPS = 1e-3


def _logit(p: float) -> float:
    p = min(max(p, _EPS), 1 - _EPS)
    return math.log(p / (1 - p))


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


@dataclass
class CalibrationProfile:
    """One tenant, one question family. §10."""

    tenant_id: str
    question_family: str
    slope: float = 1.0
    intercept: float = 0.0
    ece: float | None = None
    n_labels: int = 0
    floor: float = DEFAULT_FLOOR
    updated_at: str = ""
    history: list[dict] = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"{self.tenant_id}:{self.question_family}:{self.n_labels}"

    def apply(self, confidence: float) -> float:
        return _sigmoid(self.slope * _logit(confidence) + self.intercept)

    def is_fitted(self) -> bool:
        return self.n_labels >= MIN_LABELS

    def to_dict(self) -> dict:
        return asdict(self)


def expected_calibration_error(
    pairs: Iterable[tuple[float, int]], bins: int = 10
) -> float | None:
    """ECE over (confidence, outcome) pairs.

    Binned and reported because it is the number §7 asks to be tracked per
    tenant over time, per question family.
    """
    pairs = list(pairs)
    if not pairs:
        return None
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for confidence, outcome in pairs:
        index = min(int(confidence * bins), bins - 1)
        buckets[index].append((confidence, outcome))
    total = len(pairs)
    ece = 0.0
    for bucket in buckets:
        if not bucket:
            continue
        avg_conf = sum(c for c, _ in bucket) / len(bucket)
        accuracy = sum(o for _, o in bucket) / len(bucket)
        ece += (len(bucket) / total) * abs(accuracy - avg_conf)
    return ece


def _log_loss(xs, ys, slope, intercept, l2) -> float:
    total = 0.0
    for x, y in zip(xs, ys):
        p = _sigmoid(slope * x + intercept)
        p = min(max(p, 1e-12), 1 - 1e-12)
        total -= y * math.log(p) + (1.0 - y) * math.log(1.0 - p)
    # Ridge toward the identity prior (slope 1, intercept 0), not toward zero.
    # "Leave the confidence alone" is the neutral position; shrinking toward a
    # slope of 0 would assert that the engine knows nothing, which is a far
    # stronger claim than the data supports.
    total += l2 * ((slope - 1.0) ** 2 + intercept ** 2)
    return total / max(len(xs), 1)


def _fit_intercept(xs, ys, slope, l2) -> float:
    """Exact intercept for a fixed slope, by bisection.

    The gradient with respect to the intercept is strictly increasing in it, so
    bisection is guaranteed to converge and needs no curvature estimate. That
    matters here: the sample is dominated by saturated inputs where the local
    curvature collapses toward zero, and any step size derived from it is
    unusable.
    """
    lo, hi = -INTERCEPT_RANGE, INTERCEPT_RANGE
    for _ in range(BISECTION_STEPS):
        mid = (lo + hi) / 2.0
        gradient = sum(
            _sigmoid(slope * x + mid) - y for x, y in zip(xs, ys)
        ) + 2.0 * l2 * mid
        if gradient > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2.0


def fit(pairs: list[tuple[float, int]], l2: float = L2) -> tuple[float, float]:
    """Fit slope and intercept (Platt scaling).

    Both parameters, not just a temperature, because calibration error runs in
    opposite directions by question family (§7): a pure slope fixes
    overconfidence and worsens underconfidence.

    Solved directly — a coarse scan over the slope with an exact intercept by
    bisection at each step, then one refinement pass — rather than by gradient
    or Newton iteration. The reason is specific to this problem: a saturated
    engine puts most of its mass on one extreme input, where the logistic
    curvature tends to zero and the likelihood is nearly flat. Gradient descent
    crawls there and Newton's method diverges. Two parameters is few enough that
    a direct search is both cheaper and more reliable than either.
    """
    if not pairs:
        return 1.0, 0.0

    xs = [_logit(c) for c, _ in pairs]
    ys = [float(o) for _, o in pairs]

    def evaluate(slope: float) -> tuple[float, float, float]:
        intercept = _fit_intercept(xs, ys, slope, l2)
        return slope, intercept, _log_loss(xs, ys, slope, intercept, l2)

    scored = [evaluate(slope) for slope in SLOPE_GRID]
    best_slope, best_intercept, best_loss = min(scored, key=lambda t: t[2])

    # One refinement pass on a narrow bracket around the winner.
    lo = max(best_slope / 1.6, 1e-4)
    hi = best_slope * 1.6
    if hi > lo:
        step = (hi - lo) / (REFINE_POINTS - 1)
        for i in range(REFINE_POINTS):
            slope = lo + i * step
            candidate = evaluate(slope)
            if candidate[2] < best_loss:
                best_slope, best_intercept, best_loss = candidate

    return best_slope, best_intercept


def observations_from_labels(
    labels: list[Label], finding_judgments: dict[str, list[tuple[str, float]]]
) -> dict[str, list[tuple[float, int]]]:
    """Turn finding verdicts into (confidence, outcome) pairs per family.

    ``finding_judgments`` maps a finding id to [(question_family, confidence)].

    A confirmed finding endorses the judgments attached to it; a dismissed
    finding does not. This is a proxy for ground truth on the *attribution*
    claim, not on the observation: a customer who dismisses a finding is
    disputing the interpretation, not the fact that the agent did the thing.
    That distinction is the determinism seam again (§5), and it is why facts
    are never calibrated.
    """
    by_family: dict[str, list[tuple[float, int]]] = {}
    for label in labels:
        outcome = 1 if label.verdict == "confirmed" else 0
        for family, confidence in finding_judgments.get(label.finding_id, []):
            by_family.setdefault(family, []).append((confidence, outcome))
    return by_family


class CalibrationStore:
    """Per-tenant slope, intercept, and ECE tracked over time. §2.9, §7."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, tenant_id: str, family: str) -> Path:
        return self.root / f"{tenant_id}__{family}.json"

    def load(self, tenant_id: str, family: str) -> CalibrationProfile:
        path = self.path(tenant_id, family)
        if not path.exists():
            return CalibrationProfile(tenant_id=tenant_id, question_family=family)
        raw = json.loads(path.read_text(encoding="utf-8"))
        return CalibrationProfile(**raw)

    def load_all(self, tenant_id: str) -> dict[str, CalibrationProfile]:
        out: dict[str, CalibrationProfile] = {}
        for path in self.root.glob(f"{tenant_id}__*.json"):
            raw = json.loads(path.read_text(encoding="utf-8"))
            profile = CalibrationProfile(**raw)
            out[profile.question_family] = profile
        return out

    def save(self, profile: CalibrationProfile) -> Path:
        path = self.path(profile.tenant_id, profile.question_family)
        path.write_text(json.dumps(profile.to_dict(), indent=2), encoding="utf-8")
        return path

    def refit(
        self,
        tenant_id: str,
        family: str,
        pairs: list[tuple[float, int]],
        floor: float = DEFAULT_FLOOR,
    ) -> CalibrationProfile:
        """Refit from labels, and record ECE before and after.

        The before/after pair is the honest part: it shows whether the tenant's
        volume is enough yet, rather than claiming calibration has been solved.
        """
        profile = self.load(tenant_id, family)
        if not pairs:
            return profile

        raw_ece = expected_calibration_error(pairs)
        slope, intercept = fit(pairs)
        calibrated = [(_sigmoid(slope * _logit(c) + intercept), o) for c, o in pairs]
        calibrated_ece = expected_calibration_error(calibrated)

        profile.slope = slope
        profile.intercept = intercept
        profile.ece = calibrated_ece
        profile.n_labels = len(pairs)
        profile.floor = floor
        profile.updated_at = utc_now()
        profile.history.append(
            {
                "at": profile.updated_at,
                "n_labels": len(pairs),
                "ece_raw": raw_ece,
                "ece_calibrated": calibrated_ece,
                "slope": round(slope, 4),
                "intercept": round(intercept, 4),
            }
        )
        self.save(profile)
        return profile

    def gate(self, confidence: float, family: str, profile: CalibrationProfile | None) -> bool:
        """Whether a judgment may be surfaced. §7. See module-level ``gate``."""
        return gate(confidence, family, profile)


def gate(
    confidence: float, family: str, profile: CalibrationProfile | None
) -> bool:
    """Whether a judgment may be surfaced. §7.

    Below the floor it is retained for training and not surfaced. With no
    fitted profile the default floor is still applied: an uncalibrated model's
    confident answer is exactly the thing §7 warns is not usable out of the
    box, so the safe default is to withhold.
    """
    if profile is None or not profile.is_fitted():
        return confidence >= DEFAULT_FLOOR
    return confidence >= profile.floor


def tenant_readiness(store: CalibrationStore, tenant_id: str) -> dict[str, dict]:
    """How far each family is from the cold-start threshold of §7."""
    profiles = store.load_all(tenant_id)
    out: dict[str, dict] = {}
    for family, profile in profiles.items():
        out[family] = {
            "question_family": family,
            "n_labels": profile.n_labels,
            "needed": max(0, MIN_LABELS - profile.n_labels),
            "ready": profile.is_fitted(),
            "ece": profile.ece,
            "floor": profile.floor,
        }
    return out
