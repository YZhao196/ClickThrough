"""Model- and substrate-drift detection. Design §15 q5.

§8.1's statistics strip shows a delta against the previous batch and reads as a
deploy-regression view: "did this release make the interface harder to
understand?" That reading holds only if the same probe produced both batches. If
the model backing the cohort changed between them, the delta measures the model
change and is read as a release regression — silently, because the strip names
the model but not the version, and nothing compares the two.

This module answers §15 q5's second half the way
``runner.agent._classify_capture_health`` answers the first: it names the fault
rather than letting it pass as a harder interface. It works from the recorded
traces alone — no model, no network, nothing re-run. The two sources are the run
history (one snapshot per batch, §8.1) and the judgments already attached to an
analysis (step-level judge opinions and merged findings, each of which carries
its own model identity, version and calibration profile).

A detection that only says "something changed" cannot be acted on, so every
result names *what* changed, *where* (the batches or run ids carrying each
value), and *why* the comparison it corrupts is no longer the one it claims to
be.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:  # a runtime import would cycle: pipeline imports this module
    from .pipeline import ScenarioAnalysis
    from .schema import Judgment
    from .store import TraceStore


# Each sentence states the claim the delta would otherwise make, and would be
# wrong to make, because a drifting probe turns that claim into a statement
# about the probe rather than about the release.
_WHY = {
    ("across_batches", "agent_model"): (
        "These batches were run by different agent models, so the delta compares "
        "two probes rather than two releases."
    ),
    ("across_batches", "agent_version"): (
        "The probe's own version changed between these batches, so the delta "
        "compares two engines wearing one name — the model is the same, the "
        "instrument reading the screen is not."
    ),
    ("across_batches", "model_version"): (
        "The model backing the cohort changed between these batches, so the "
        "deploy-regression delta measures the model change and would be read as a "
        "change in the interface."
    ),
    ("across_batches", "calibration_profile_id"): (
        "The judgments were calibrated differently between these batches, so the "
        "same confidence does not mean the same thing on both sides of the delta."
    ),
    ("across_batches", "substrate"): (
        "A simulated page model and a real browser are different measurements of "
        "the same scenario; a delta across them compares the substrates, not the "
        "release."
    ),
    ("within_cohort", "model_version"): (
        "This cohort's judgments were produced by more than one version of the "
        "same model, so its figures are an average over two engines."
    ),
    ("within_cohort", "calibration_profile_id"): (
        "This cohort's judgments were calibrated by more than one profile, so its "
        "confidences are not on a single scale."
    ),
}


def _why(locus: str, field_name: str) -> str:
    return _WHY.get((locus, field_name), f"{field_name} differs between probes.")


def _disagrees_str(a: str, b: str) -> bool:
    """Two non-empty strings that differ. Blank means unknown, not changed."""
    return bool(a) and bool(b) and a != b


def _disagrees_set(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """Two non-empty value sets that differ. Blank means unknown, not changed."""
    return bool(a) and bool(b) and set(a) != set(b)


@dataclass(frozen=True)
class Probe:
    """What measured a batch: the instrument a delta assumes is constant.

    Its fields are exactly the things a comparison needs to be alike. Each is
    blank when it was never recorded (an old snapshot, a cohort with no
    judgments), and a blank is treated as unknown rather than as a disagreement,
    so a gap in the record is not mistaken for a change.
    """

    agent_model: str = ""
    agent_version: str = ""
    model_versions: tuple[str, ...] = ()
    calibration_profiles: tuple[str, ...] = ()
    substrate: str = ""

    def values_for(self, field_name: str) -> tuple[str, ...]:
        if field_name == "agent_model":
            return (self.agent_model,) if self.agent_model else ()
        if field_name == "agent_version":
            return (self.agent_version,) if self.agent_version else ()
        if field_name == "model_version":
            return self.model_versions
        if field_name == "calibration_profile_id":
            return self.calibration_profiles
        if field_name == "substrate":
            return (self.substrate,) if self.substrate else ()
        return ()

    def disagreements(self, other: "Probe") -> tuple[str, ...]:
        """The fields on which two probes differ; empty means comparable."""
        out: list[str] = []
        if _disagrees_str(self.agent_model, other.agent_model):
            out.append("agent_model")
        if _disagrees_str(self.agent_version, other.agent_version):
            out.append("agent_version")
        if _disagrees_set(self.model_versions, other.model_versions):
            out.append("model_version")
        if _disagrees_set(self.calibration_profiles, other.calibration_profiles):
            out.append("calibration_profile_id")
        if _disagrees_str(self.substrate, other.substrate):
            out.append("substrate")
        return tuple(out)


@dataclass(frozen=True)
class Drift:
    """One disagreement between probes, and what it would corrupt.

    ``field`` is the thing that changed and ``values`` are the values seen, so a
    reader is told the two engines being compared rather than that "drift" was
    found. ``where`` locates them — batch ids or run ids per value — and ``why``
    states the claim the disagreement undermines.
    """

    field: str
    values: tuple[str, ...]
    locus: str  # across_batches | within_cohort
    where: dict[str, Any]
    why: str

    @property
    def is_across_batches(self) -> bool:
        return self.locus == "across_batches"

    def describe(self) -> str:
        scene = "between batches" if self.is_across_batches else "within one cohort"
        joined = (
            " vs ".join(self.values)
            if len(self.values) == 2
            else ", ".join(self.values)
        )
        return f"{self.field} differs ({joined}) {scene}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "values": list(self.values),
            "locus": self.locus,
            "where": self.where,
            "why": self.why,
        }


@dataclass
class DriftReport:
    """Every disagreement found; empty when the batches are comparable."""

    drifts: list[Drift] = field(default_factory=list)

    @property
    def drifted(self) -> bool:
        return bool(self.drifts)

    def fields(self) -> tuple[str, ...]:
        return tuple(sorted({d.field for d in self.drifts}))

    def corrupts_delta(self) -> bool:
        """Whether a cross-batch delta would be measuring the wrong thing."""
        return any(d.is_across_batches for d in self.drifts)

    def summary(self) -> str:
        if not self.drifts:
            return "no drift: the batches compared were measured by one probe"
        return "; ".join(d.describe() for d in self.drifts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "drifted": self.drifted,
            "summary": self.summary(),
            "drifts": [d.to_dict() for d in self.drifts],
        }


# --------------------------------------------------------------------------
# Reading the probe off the traces
# --------------------------------------------------------------------------


def iter_judgments(analysis: "ScenarioAnalysis") -> Iterator["Judgment"]:
    """Every model opinion in an analysis, whichever layer left it.

    Three places carry them and any of the three can carry a version: the
    step-level judge outcomes (per run), the episodes the judge attached to, and
    the merged findings the reviewer wrote. A layer that did not run is simply
    absent, not an error — a pipeline analysed without the judge is a supported
    state (§14).
    """
    for outcome in (getattr(analysis, "judge_outcomes", {}) or {}).values():
        yield from (getattr(outcome, "judgments", None) or [])
        yield from (getattr(outcome, "gated", None) or [])
    for episodes in (getattr(analysis, "episodes", {}) or {}).values():
        for episode in episodes:
            yield from episode.judgments
    for finding in list(analysis.findings) + list(analysis.suppressed):
        yield from finding.judgments


def _judgments_with_run(
    analysis: "ScenarioAnalysis",
) -> Iterator[tuple["Judgment", str | None]]:
    """Judgments paired with the run that carries them, where one is known.

    Callers that only need the values ignore the run id; it is carried so a
    within-cohort drift can name the runs on each side of the disagreement
    rather than saying only that two versions exist.
    """
    for run_id, outcome in (getattr(analysis, "judge_outcomes", {}) or {}).items():
        for j in list(getattr(outcome, "judgments", None) or []) + list(
            getattr(outcome, "gated", None) or []
        ):
            yield j, run_id
    for run_id, episodes in (getattr(analysis, "episodes", {}) or {}).items():
        for episode in episodes:
            for j in episode.judgments:
                yield j, run_id
    for finding in list(analysis.findings) + list(analysis.suppressed):
        for j in finding.judgments:
            yield j, None


def probe_of_analysis(analysis: "ScenarioAnalysis") -> Probe:
    """The probe that produced this cohort, read from its own judgments."""
    versions: set[str] = set()
    profiles: set[str] = set()
    for j in iter_judgments(analysis):
        versions.add(j.model_version)
        if j.calibration_profile_id:
            profiles.add(j.calibration_profile_id)
    return Probe(
        agent_model=analysis.agent_model,
        agent_version=getattr(analysis, "agent_version", ""),
        model_versions=tuple(sorted(versions)),
        calibration_profiles=tuple(sorted(profiles)),
        substrate=analysis.substrate,
    )


def probe_of_snapshot(entry: dict[str, Any]) -> Probe:
    """The probe recorded for a past batch, blank where it was not recorded.

    Snapshots written before the version fields existed carry only the model
    name and the substrate; the version fields read blank and compare as
    unknown rather than as a disagreement.
    """
    versions = entry.get("model_versions")
    if versions is None:
        single = entry.get("model_version")
        versions = [single] if single else []
    profiles = entry.get("calibration_profiles")
    if profiles is None:
        single = entry.get("calibration_profile_id")
        profiles = [single] if single else []
    return Probe(
        agent_model=entry.get("agent_model") or "",
        agent_version=entry.get("agent_version") or "",
        model_versions=tuple(sorted(versions or [])),
        calibration_profiles=tuple(sorted(profiles or [])),
        substrate=entry.get("substrate") or "",
    )


def snapshot_probe_fields(analysis: "ScenarioAnalysis") -> dict[str, Any]:
    """The probe fields to record on a batch snapshot.

    Only the fields ``save_snapshot`` does not already write are returned; the
    agent model and the substrate are recorded there. Recording the versions
    here is what lets a later delta tell whether it is comparing like with like.
    """
    probe = probe_of_analysis(analysis)
    return {
        "agent_version": probe.agent_version,
        "model_versions": list(probe.model_versions),
        "calibration_profiles": list(probe.calibration_profiles),
    }


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------


def detect_within_cohort(analysis: "ScenarioAnalysis") -> list[Drift]:
    """One cohort whose judgments were not all made by one engine.

    Grouped by model identity on purpose. The reviewer and the judge are two
    engines by design (§5, §3.2) and their versions differ legitimately, so a
    cohort carrying both is expected; drift is *one* engine's version, or one
    engine's calibration profile, changing within a single cohort — which makes
    its figures an average over two engines rather than a measurement by one.
    """
    index: dict[tuple[str, str], dict[str, set[str]]] = {}
    for judgment, run_id in _judgments_with_run(analysis):
        for field_name, value in (
            ("model_version", judgment.model_version),
            ("calibration_profile_id", judgment.calibration_profile_id),
        ):
            if not value:
                continue
            by_value = index.setdefault((judgment.model_identity, field_name), {})
            by_value.setdefault(value, set())
            if run_id:
                by_value[value].add(run_id)

    drifts: list[Drift] = []
    for (identity, field_name), by_value in sorted(index.items()):
        if len(by_value) <= 1:
            continue
        drifts.append(
            Drift(
                field=field_name,
                values=tuple(sorted(by_value)),
                locus="within_cohort",
                where={
                    "model_identity": identity,
                    "runs_by_value": {
                        value: sorted(ids) for value, ids in sorted(by_value.items())
                    },
                },
                why=_why("within_cohort", field_name),
            )
        )
    return drifts


def detect_across_batches(
    history: list[dict[str, Any]],
    current: Probe,
    current_batch: str | None = None,
) -> list[Drift]:
    """Compare this batch's probe against every other recorded batch's.

    Every other batch is one the strip could compare against, or already has in
    its sparkline, so any disagreement is a delta waiting to be misread. The
    current batch is skipped: comparing a batch with itself is not drift.
    """
    by_field: dict[str, dict[str, Any]] = {}
    for entry in history or []:
        batch = entry.get("batch")
        if current_batch is not None and batch == current_batch:
            continue
        other = probe_of_snapshot(entry)
        for field_name in current.disagreements(other):
            bucket = by_field.setdefault(
                field_name, {"values": set(), "prior_batches": {}, "current_batch": current_batch}
            )
            bucket["values"] |= set(current.values_for(field_name))
            bucket["values"] |= set(other.values_for(field_name))
            bucket["prior_batches"][str(batch)] = list(other.values_for(field_name))

    return [
        Drift(
            field=field_name,
            values=tuple(sorted(bucket["values"])),
            locus="across_batches",
            where={
                "current_batch": bucket["current_batch"],
                "current_values": list(current.values_for(field_name)),
                "prior_batches": bucket["prior_batches"],
            },
            why=_why("across_batches", field_name),
        )
        for field_name, bucket in sorted(by_field.items())
    ]


def detect(store: "TraceStore", analysis: "ScenarioAnalysis") -> DriftReport:
    """Everything this cohort can be said to drift on, from stored data alone.

    Two questions, one answer: is this batch internally single-engine, and is it
    the same instrument as the batches the strip would compare it against.
    """
    from .pipeline import batch_id, previous_stats

    history = previous_stats(store, analysis.scenario.id) or []
    current = probe_of_analysis(analysis)
    drifts = detect_within_cohort(analysis)
    drifts += detect_across_batches(
        history, current, current_batch=batch_id(analysis)
    )
    return DriftReport(drifts)
