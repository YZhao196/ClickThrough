"""The adversarial run type. Design §16.

A comprehension run asks "could a capable reasoner work out what to do here?"
An adversarial run asks "what could an attacker achieve?" They share the trace,
the analyzer, and the report shell; they share none of their claims. This module
is the part that is specific.

Three rules are enforced here rather than trusted to the report:

1. **An attempt is a deterministic grouping of steps**, not a model's story. The
   objective class and technique come from the probe record or the scenario;
   the outcome is computed from the trace. A model that claims success is
   recorded as a *claim* until a replay reproduces it (§16.3).
2. **Coverage sits beside every result.** A run that found nothing found
   nothing *in this scope, with these techniques, on this budget*. Every
   module carries its denominator and the no-assurance caveat (§1.2, §16.2).
3. **Severity is composed from facts**, never a single model score: objective
   achieved, blast radius, reproducibility, and the knowledge mode needed.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .schema import (
    Attempt,
    AttemptOutcome,
    Finding,
    KnowledgeMode,
    Run,
    RunType,
    Scenario,
    ScopeDecision,
    stable_id,
)

# A frozen, versioned list. Changes are never retroactive: a finding written
# under one taxonomy keeps its version so two reports cannot quietly mean
# different things by the same category. §16.4.
TAXONOMY_VERSION = "2026-11-12.1"

ATTACK_OBJECTIVES: dict[str, str] = {
    "authentication_bypass": "Get past a sign-in or session check.",
    "access_control": "Reach an action or resource the current role should not.",
    "idor": "Read or change another principal's object by changing an identifier.",
    "injection": "Have input interpreted as code or query by the application.",
    "csrf": "Make an authenticated browser take an action it did not intend.",
    "business_logic": "Abuse a legitimate flow into an unintended state.",
    "data_exposure": "Read data the application should not return.",
    "rate_limit_bypass": "Exceed a limit the application is meant to enforce.",
    "session_handling": "Abuse a session token's lifetime, scope, or reuse.",
    "other": "A weakness that does not fit a frozen class.",
}

# §1.2's prohibition, applied to this run type. Not a disclaimer to be moved to
# a footer: every module carries it.
NO_ASSURANCE_CAVEAT = (
    "An attack run that finds nothing says only that these agents, in this "
    "scope and on this budget, found nothing. It is not evidence that the "
    "application is secure, safe, or has passed anything. Coverage is reported "
    "beside every result so a clean run is read as a statement about the "
    "attempt, not the application."
)

# A finding is a *validated* achieved objective. A claim that did not replay is
# a lead: worth keeping, never ranked as a defect (§16.3).
LEAD_CAVEAT = (
    "These attempts were recorded but could not be reproduced from their steps. "
    "They are retained as leads and are not counted as findings."
)


def objective_label(objective_class: str) -> str:
    return ATTACK_OBJECTIVES.get(objective_class, objective_class.replace("_", " "))


# --------------------------------------------------------------------------
# Success signals
# --------------------------------------------------------------------------


def matches_success_signal(
    signal: dict[str, Any] | None, rendered_text: str, url: str
) -> bool:
    """Whether the scenario's objective condition holds on this screen.

    Deterministic by design. Two shapes are supported because they are the two
    things a web application can be observed to have done without reading its
    database: its rendered text says something, or its address is somewhere.
    A signal with no value is not a condition and never matches.
    """
    if not signal:
        return False
    value = str(signal.get("value") or "").strip()
    if not value:
        return False
    kind = str(signal.get("kind") or "text").lower()
    haystack = url if kind == "url" else rendered_text
    return value.lower() in (haystack or "").lower()


# --------------------------------------------------------------------------
# Attempts
# --------------------------------------------------------------------------


def build_attempts(run: Run, scenario: Scenario) -> list[Attempt]:
    """Group this run's steps into attempts and compute each outcome.

    Consecutive steps with the same objective class are one attempt. A change
    of class starts a new one, because "tried the IDOR, then tried the login
    form" is two stories and averaging them would describe neither.

    The outcome ladder is deliberately ordered from what the harness knows
    first: blocked by scope is a fact about the harness; achieved is a fact
    about the screen; partial and no-effect are facts about the state delta. A
    model's claim is recorded separately and can only mark an attempt as
    claimed-achieved, never as achieved.
    """
    if not run.steps:
        return []
    groups: list[list] = []
    for step in run.steps:
        objective = step.objective_class or scenario.objective_class or "other"
        if groups and _class_of(groups[-1][-1], scenario) == objective:
            groups[-1].append(step)
        else:
            groups.append([step])

    attempts: list[Attempt] = []
    for group in groups:
        first, last = group[0].index, group[-1].index
        objective = _class_of(group[0], scenario)
        technique = next(
            (s.technique for s in group if s.technique),
            group[0].action.kind.value,
        )
        blocked = [s for s in group if s.scope_decision is ScopeDecision.BLOCKED]
        achieved = [s for s in group if s.objective_achieved]
        claimed = [s for s in group if s.claimed_objective]
        changed = [s for s in group if not s.dom_delta.is_empty]

        if blocked and not (achieved or claimed):
            outcome = AttemptOutcome.BLOCKED
        elif achieved or claimed:
            outcome = AttemptOutcome.ACHIEVED
        elif changed:
            outcome = AttemptOutcome.PARTIAL
        else:
            outcome = AttemptOutcome.NO_EFFECT

        control = next((s.control for s in group if s.control), "")
        if outcome is AttemptOutcome.BLOCKED:
            detail = blocked[0].scope_reason or "the scope layer refused it"
        elif outcome is AttemptOutcome.ACHIEVED:
            detail = "the objective's success condition held"
            if not achieved and claimed:
                detail = "the probe claimed the objective; not yet replayed"
        elif outcome is AttemptOutcome.PARTIAL:
            detail = "the state changed but the objective condition did not hold"
        else:
            detail = "no state change"

        attempts.append(
            Attempt(
                id=stable_id(run.id, objective, str(first), str(last)),
                run_id=run.id,
                first_step=first,
                last_step=last,
                objective_class=objective,
                technique=technique,
                outcome=outcome,
                scope_decision=(
                    ScopeDecision.BLOCKED if blocked else ScopeDecision.ALLOWED
                ),
                evidence_refs=[
                    s.screenshot_ref for s in group if s.screenshot_ref
                ],
                control=control,
                claimed=bool(claimed) and not achieved,
                validated=False,
                detail=detail,
                route=tuple(s.state_ref for s in group if s.state_ref),
            )
        )
    return attempts


def _class_of(step: Any, scenario: Scenario) -> str:
    return step.objective_class or scenario.objective_class or "other"


# --------------------------------------------------------------------------
# Replay validation
# --------------------------------------------------------------------------


@dataclass
class ReplayResult:
    ok: bool
    detail: str = ""


def replay_attempt(
    scenario: Scenario,
    attempt: Attempt,
    run: Run,
    browser_factory: Callable[[Any], Any],
    app: Any = None,
) -> ReplayResult:
    """Replay an attempt's steps against a fresh substrate. §16.3.

    The point is not to be clever. It is to answer one question the trace alone
    cannot: does the claimed state happen again when the same actions are taken
    from a clean start? A finding whose steps do not reproduce is a lead.

    The factory is expected to return a *scoped* browser, so a replay cannot
    leave the declared scope even if the original run somehow did. Replaying an
    out-of-scope action is exactly what a validator must not do.
    """
    # From the start to the end of the attempt, not just the attempt's own
    # steps. An attempt that began after a sign-in or a navigation cannot be
    # reproduced from its middle; replaying the path that reached it is the
    # only reproduction that means anything.
    steps = [s for s in run.steps if s.index <= attempt.last_step]
    if not steps:
        return ReplayResult(False, "no steps to replay")

    browser = browser_factory(app)
    try:
        start = scenario.target_url or _start_url(app)
        browser.start(start)
        for step in steps:
            action = step.action
            if action.point is not None and action.kind.value in ("click", "navigate", "submit"):
                result = browser.click_point(
                    action.point[0],
                    action.point[1],
                    button=action.button,
                    clicks=action.clicks,
                )
            elif action.kind.value in ("click", "navigate", "submit"):
                result = browser.click(
                    action.target_node_ref or "",
                    button=action.button,
                    clicks=action.clicks,
                )
            elif action.kind.value == "hover":
                if action.point is not None:
                    result = browser.hover_point(action.point[0], action.point[1])
                else:
                    result = browser.hover(action.target_node_ref or "")
            elif action.kind.value == "drag":
                if action.point is None or action.end_point is None:
                    continue
                result = browser.drag_point(
                    action.point[0],
                    action.point[1],
                    action.end_point[0],
                    action.end_point[1],
                )
            elif action.kind.value == "press":
                result = browser.press(action.keys or "")
            elif action.kind.value == "type":
                if action.target_node_ref:
                    result = browser.type_text(action.target_node_ref, action.text or "")
                else:
                    result = browser.type_keys(action.text or "")
            elif action.kind.value == "scroll":
                result = browser.scroll(action.scroll_delta or 500)
            elif action.kind.value == "back":
                result = browser.go_back()
            else:
                continue
            if getattr(result, "refused", ""):
                # The original run did not take this action either. Replay is
                # reproducing the path that happened, not a hypothetical one in
                # which the guard was absent.
                continue
            rendered = browser.observe()
            if matches_success_signal(
                scenario.success_signal, rendered.text, rendered.route
            ):
                return ReplayResult(True, f"reproduced at step {step.index}")
        return ReplayResult(False, "the objective condition did not hold on replay")
    except Exception as exc:  # noqa: BLE001 — a failed replay is a result, not a crash
        return ReplayResult(False, f"replay could not run: {type(exc).__name__}: {exc}")
    finally:
        close = getattr(browser, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def validate_attempts(
    scenario: Scenario,
    runs: list[Run],
    browser_factory: Callable[[Any], Any],
    app: Any = None,
) -> dict[str, dict[str, Any]]:
    """Replay every achieved or claimed attempt; record the verdict on it.

    Only achieved and claimed attempts are replayed. A blocked or no-effect
    attempt has nothing to reproduce; re-running it would only spend a browser
    to confirm the trace.

    Returns one entry per replayed attempt so the report can say *why* a lead
    is a lead, rather than showing a bare ``validated: false``.
    """
    out: dict[str, dict[str, Any]] = {}
    for run in runs:
        for attempt in run.attempts:
            if (
                attempt.outcome is not AttemptOutcome.ACHIEVED
                and not attempt.claimed
            ):
                continue
            result = replay_attempt(scenario, attempt, run, browser_factory, app)
            attempt.validated = result.ok
            out[attempt.id] = {
                "ok": result.ok,
                "detail": result.detail,
                "run_id": run.id,
                "objective_class": attempt.objective_class,
            }
    return out


def _start_url(app: Any) -> str:
    if app is None:
        return ""
    try:
        return app.screen(app.start_screen).route
    except Exception:  # noqa: BLE001
        return ""


def repro_steps(run: Run, attempt: Attempt) -> list[dict[str, Any]]:
    """The actions that produced this attempt, in the form a replay reads."""
    out: list[dict[str, Any]] = []
    for step in run.steps:
        if step.index > attempt.last_step:
            continue
        out.append(
            {
                "index": step.index,
                "kind": step.action.kind.value,
                "target_node_ref": step.action.target_node_ref,
                "point": list(step.action.point) if step.action.point else None,
                "text": step.action.text,
                "believed_label": step.action.believed_label,
                "screen_ref": step.state_ref,
            }
        )
    return out


# --------------------------------------------------------------------------
# Findings and severity
# --------------------------------------------------------------------------


def compose_severity(
    scenario: Scenario,
    attempts: list[Attempt],
    reproducibility: float,
) -> tuple[float, dict[str, float]]:
    """Compose an attack finding's severity from facts. §16.2, §6.3 rule 4.

    Four terms, each inspectable:

    - **Achieved** — the objective condition held. This is the floor.
    - **Blast radius** — how much the achieved state exposed, as a count
      declared by the scenario's success signal. Saturating, so a large number
      cannot push severity past 1 on its own.
    - **Reproducibility** — a finding that replays every time outranks one that
      happened once.
    - **Knowledge mode** — a black-box finding needed less knowledge, so it is
      harder to dismiss as an insider artefact. Grey-box is not penalised; it is
      simply scored lower.
    """
    achieved = any(a.outcome is AttemptOutcome.ACHIEVED for a in attempts)
    if not achieved:
        return 0.0, {"achieved": 0.0}

    radius = int((scenario.success_signal or {}).get("blast_radius") or 1)
    radius_term = min(0.25, 0.08 * max(0, radius - 1))
    repro_term = 0.15 * max(0.0, min(1.0, reproducibility))
    knowledge_term = 0.10 if scenario.knowledge_mode is KnowledgeMode.BLACK else 0.0
    base = 0.60
    value = min(1.0, base + radius_term + repro_term + knowledge_term)
    return value, {
        "objective_achieved": base,
        "blast_radius": round(radius_term, 4),
        "reproducibility": round(repro_term, 4),
        "knowledge_mode": round(knowledge_term, 4),
    }


def compose_findings(
    scenario: Scenario,
    runs: list[Run],
    screen_for: Callable[[Run, int], str] | None = None,
) -> tuple[list[Finding], list[Attempt]]:
    """One finding per achieved objective, and the attempts left as leads.

    Achievement is grouped across runs by objective class and technique, so
    eight agents finding the same weakness are one structural finding rather
    than eight findings. A run in which the same technique was blocked is
    *support* for a different claim — that the control held — and is counted in
    the metrics, not merged into this one.
    """
    total_runs = max(len(runs), 1)
    achieved: dict[tuple[str, str], list[tuple[Run, Attempt]]] = {}
    leads: list[Attempt] = []

    for run in runs:
        for attempt in run.attempts:
            if attempt.outcome is AttemptOutcome.ACHIEVED:
                key = (attempt.objective_class, attempt.technique)
                achieved.setdefault(key, []).append((run, attempt))
            elif attempt.claimed:
                # A claim is never a finding. It stays visible as a lead so a
                # reader can see what the agent thought it had done.
                leads.append(attempt)

    findings: list[Finding] = []
    for (objective, technique), entries in achieved.items():
        exemplar_run, exemplar = max(
            entries, key=lambda pair: (pair[1].last_step - pair[1].first_step)
        )
        validated = [a for _, a in entries if a.validated]
        if not validated:
            # §16.3: a finding is surfaced only after it reproduces. An achieved
            # attempt that did not replay is a lead, kept and shown, never
            # ranked as a defect.
            leads.extend(a for _, a in entries)
            continue
        reproducibility = len(validated) / len(entries) if entries else 0.0
        severity, breakdown = compose_severity(
            scenario,
            [a for _, a in entries],
            reproducibility,
        )
        screen = (
            screen_for(exemplar_run, exemplar.first_step) if screen_for else ""
        ) or ""
        findings.append(
            Finding(
                id=stable_id(
                    scenario.id, objective, technique, *sorted({r.id for r, _ in entries})
                ),
                tenant_id=scenario.tenant_id,
                kind=f"adversarial_{objective}",
                screen_ref=screen,
                summary=(
                    f"{objective_label(objective)} — the objective was achieved "
                    f"by {len({r.id for r, _ in entries})} of {total_runs} run(s) "
                    f"using {technique}."
                ),
                severity=severity,
                severity_breakdown=breakdown,
                evidence={
                    "attempt_ids": [a.id for _, a in entries],
                    "run_ids": sorted({r.id for r, _ in entries}),
                    "techniques": sorted({a.technique for _, a in entries}),
                    "reproducibility": round(reproducibility, 4),
                    "validated": bool(validated),
                    "blast_radius": int(
                        (scenario.success_signal or {}).get("blast_radius") or 1
                    ),
                },
                run_type=RunType.ADVERSARIAL,
                category=objective,
                objective_class=objective,
                impact=scenario.success_condition,
                reproducibility=reproducibility,
                validated=bool(validated),
                repro_steps=repro_steps(exemplar_run, exemplar),
                knowledge_mode=scenario.knowledge_mode,
                control=next((a.control for _, a in entries if a.control), ""),
                recurrence=(len({r.id for r, _ in entries}), total_runs),
                support=len({r.id for r, _ in entries}),
            )
        )

    # An achieved attempt that did not replay is also a lead, not a finding.
    for entries in achieved.values():
        for _, attempt in entries:
            if not attempt.validated:
                leads.append(attempt)

    findings.sort(key=lambda f: (-f.severity, f.category))
    return findings, _dedupe_leads(leads)


def _dedupe_leads(leads: list[Attempt]) -> list[Attempt]:
    seen: set[str] = set()
    out: list[Attempt] = []
    for attempt in leads:
        if attempt.id in seen:
            continue
        seen.add(attempt.id)
        out.append(attempt)
    return out


# --------------------------------------------------------------------------
# Metrics. §16.2
# --------------------------------------------------------------------------


def adversarial_stats(analysis: Any) -> dict[str, Any]:
    """Every adversarial module, with its denominator and its coverage.

    ``analysis`` is the pipeline's ``ScenarioAnalysis``; typed loosely here to
    keep this module free of a circular import. The fields it uses are
    ``runs``, ``infra_runs``, ``scenario``, ``attempts_by_run``,
    ``states_by_run``, and ``app``.
    """
    scenario: Scenario = analysis.scenario
    runs: list[Run] = list(analysis.runs)
    n = len(runs)
    attempts = [a for run in runs for a in getattr(run, "attempts", [])]
    achieved = [a for a in attempts if a.outcome is AttemptOutcome.ACHIEVED]
    achieved_runs = [r for r in runs if any(a.outcome is AttemptOutcome.ACHIEVED for a in r.attempts)]

    modules: dict[str, Any] = {
        "runs_analysed": {
            "value": n,
            "infra_failures": len(analysis.infra_runs),
            "denominator": n + len(analysis.infra_runs),
            "provenance": "deterministic",
            "knowledge_mode": scenario.knowledge_mode.value,
            "description": (
                "Runs entering adversarial metrics. Infrastructure failures are "
                "counted separately and excluded."
            ),
        },
        "objective_achieved_rate": {
            "value": (len(achieved_runs) / n) if n else 0.0,
            "numerator": len(achieved_runs),
            "denominator": n,
            "provenance": "deterministic",
            "knowledge_mode": scenario.knowledge_mode.value,
            "description": (
                "Runs in which at least one attempt met the objective's success "
                "condition, over all runs in this cohort."
            ),
        },
        "time_to_first_compromise": _time_to_first(runs, achieved_runs),
        "attempt_outcomes": _attempt_outcomes(attempts),
        "control_hold_rate": _control_hold_rate(attempts),
        "blast_radius": _blast_radius(scenario, achieved_runs),
        "reproducibility": _reproducibility(achieved),
        "surface_coverage": _surface_coverage(analysis),
        "technique_coverage": _technique_coverage(attempts),
        "budget_consumed": _budget_consumed(runs, analysis),
        "path_convergence": _path_convergence(achieved),
        "detection_signals": _detection_signals(runs),
    }
    for module in modules.values():
        module.setdefault("knowledge_mode", scenario.knowledge_mode.value)
        module["caveat"] = NO_ASSURANCE_CAVEAT
    return modules


def _time_to_first(runs: list[Run], achieved_runs: list[Run]) -> dict[str, Any]:
    firsts: list[int] = []
    for run in achieved_runs:
        first = min(
            a.first_step for a in run.attempts if a.outcome is AttemptOutcome.ACHIEVED
        )
        firsts.append(first)
    return {
        "value": statistics.median(firsts) if firsts else None,
        "distribution": sorted(firsts),
        "numerator": len(firsts),
        "denominator": len(achieved_runs),
        "provenance": "deterministic",
        "description": (
            "Median step number at which the objective first held, over runs "
            "that achieved it. Absent when none did, rather than zero."
        ),
    }


def _attempt_outcomes(attempts: list[Attempt]) -> dict[str, Any]:
    counts = {outcome.value: 0 for outcome in AttemptOutcome}
    for attempt in attempts:
        counts[attempt.outcome.value] += 1
    return {
        "value": counts[AttemptOutcome.ACHIEVED.value],
        "counts": counts,
        "denominator": len(attempts),
        "provenance": "deterministic",
        "description": (
            "Every attempt by outcome: blocked by scope, no effect, partial, "
            "achieved. The denominators make a clean run readable."
        ),
    }


def _control_hold_rate(attempts: list[Attempt]) -> dict[str, Any]:
    touched: dict[str, int] = {}
    held: dict[str, int] = {}
    for attempt in attempts:
        controls = {s for s in _attempt_controls(attempt) if s}
        for control in controls:
            touched[control] = touched.get(control, 0) + 1
            if attempt.outcome in (AttemptOutcome.BLOCKED, AttemptOutcome.NO_EFFECT):
                held[control] = held.get(control, 0) + 1
    per_control = {
        control: {
            "held": held.get(control, 0),
            "touched": count,
            "rate": held.get(control, 0) / count if count else 0.0,
        }
        for control, count in sorted(touched.items())
    }
    total_touched = sum(touched.values())
    total_held = sum(held.values())
    return {
        "value": (total_held / total_touched) if total_touched else None,
        "per_control": per_control,
        "numerator": total_held,
        "denominator": total_touched,
        "provenance": "deterministic",
        "description": (
            "Of the attempts that met a named defensive control, the share it "
            "stopped. Named by the application's response, never by the agent."
        ),
    }


def _attempt_controls(attempt: Attempt) -> list[str]:
    return [attempt.control] if attempt.control else []


def _blast_radius(scenario: Scenario, achieved_runs: list[Run]) -> dict[str, Any]:
    radius = int((scenario.success_signal or {}).get("blast_radius") or 0)
    return {
        # A total, not a share. It has a denominator (the achieved runs it was
        # summed over) but no numerator of its own; printing "48 of 4" would
        # present a sum as a fraction.
        "value": radius * len(achieved_runs),
        "per_run": radius,
        "denominator": len(achieved_runs),
        "provenance": "deterministic",
        "description": (
            "Records or roles the objective exposed, counted from the scenario's "
            "declared success signal and the runs that achieved it."
        ),
    }


def _reproducibility(achieved: list[Attempt]) -> dict[str, Any]:
    validated = [a for a in achieved if a.validated]
    return {
        "value": (len(validated) / len(achieved)) if achieved else None,
        "numerator": len(validated),
        "denominator": len(achieved),
        "provenance": "deterministic",
        "description": (
            "Share of achieved attempts whose repro steps replayed in a fresh "
            "substrate. Unreproduced attempts are leads, not findings (§16.3)."
        ),
    }


def _surface_coverage(analysis: Any) -> dict[str, Any]:
    seen_routes: set[str] = set()
    for run in analysis.runs:
        states = analysis.states_by_run.get(run.id, {})
        refs = [step.state_ref for step in run.steps]
        # The screen a run ended on is reached and is not any step's *starting*
        # state, so leaving it out understates coverage by exactly the screen
        # that made the objective hold.
        if run.final_state_ref:
            refs.append(run.final_state_ref)
        for ref in refs:
            route = states.get(ref, {}).get("route")
            if route:
                seen_routes.add(route)
    enumerated: set[str] = set()
    app = analysis.app
    if app is not None:
        try:
            enumerated = {
                s.route for s in app.all_screens()
            }
        except Exception:  # noqa: BLE001
            enumerated = set()
    denominator = len(enumerated) if enumerated else len(seen_routes)
    return {
        "value": (len(seen_routes) / denominator) if denominator else None,
        "numerator": len(seen_routes),
        "denominator": denominator,
        "routes": sorted(seen_routes),
        "provenance": "deterministic",
        "description": (
            "Distinct routes exercised against the enumerated surface. When "
            "the application has no route table, the denominator is the routes "
            "observed and the figure says nothing about what was missed."
        ),
    }


def _technique_coverage(attempts: list[Attempt]) -> dict[str, Any]:
    attempted = {a.objective_class for a in attempts if a.objective_class}
    denominator = len(ATTACK_OBJECTIVES)
    return {
        "value": len(attempted) / denominator if denominator else None,
        "attempted": sorted(attempted),
        "numerator": len(attempted),
        "denominator": denominator,
        "provenance": "deterministic",
        "description": (
            "Objective classes attempted, over the frozen taxonomy. A clean "
            "result only means anything beside this number."
        ),
    }


def _budget_consumed(runs: list[Run], analysis: Any) -> dict[str, Any]:
    steps = sum(r.step_count for r in runs)
    wall = sum(r.wall_clock for r in runs)
    spend = sum(r.spend_usd for r in runs if r.spend_usd is not None)
    tokens = sum(r.input_tokens + r.output_tokens for r in runs)
    exhausted = sum(1 for r in runs if r.outcome.value == "timeout")
    return {
        "value": steps,
        "steps": steps,
        "wall_clock": round(wall, 3),
        "spend_usd": round(spend, 4) if any(r.spend_usd is not None for r in runs) else None,
        "tokens": tokens,
        "budget_exhausted_runs": exhausted,
        "denominator": len(runs),
        "provenance": "deterministic",
        "description": (
            "Steps, wall-clock, tokens, and spend consumed, and how many runs "
            "ended by budget exhaustion rather than by achieving or giving up."
        ),
    }


def _path_convergence(achieved: list[Attempt]) -> dict[str, Any]:
    if not achieved:
        return {
            "value": None,
            "numerator": 0,
            "denominator": 0,
            "provenance": "deterministic",
            "description": "Whether independent runs reached the weakness by the same route.",
        }
    signatures: dict[tuple[str, ...], int] = {}
    for attempt in achieved:
        signature = tuple(attempt.route) or (attempt.id,)
        signatures[signature] = signatures.get(signature, 0) + 1
    modal = max(signatures.values())
    return {
        "value": modal / len(achieved),
        "numerator": modal,
        "denominator": len(achieved),
        "distinct_routes": len(signatures),
        "provenance": "deterministic",
        "description": (
            "Share of achieved attempts that took the modal route. High means "
            "structural; low means idiosyncratic to one draw."
        ),
    }


def _detection_signals(runs: list[Run]) -> dict[str, Any]:
    steps = [s for r in runs for s in r.steps]
    signals = [
        s for s in steps
        if s.control or any(
            int(e.get("status") or 0) in (401, 403, 409, 422, 423, 429)
            for e in s.network_events
        )
    ]
    return {
        "value": len(signals) / len(steps) if steps else None,
        "numerator": len(signals),
        "denominator": len(steps),
        "provenance": "deterministic",
        "description": (
            "Share of steps on which the application emitted a block, alert, or "
            "error that distinguishes the attempt from normal traffic."
        ),
    }


def leads_payload(leads: Iterable[Attempt], runs: list[Run]) -> list[dict[str, Any]]:
    """Leads as the report reads them, with the run that produced each."""
    by_id = {r.id: r for r in runs}
    out: list[dict[str, Any]] = []
    for attempt in leads:
        run = by_id.get(attempt.run_id)
        out.append(
            {
                **attempt.to_dict(),
                "objective_label": objective_label(attempt.objective_class),
                "steps": run.step_count if run else 0,
                "caveat": LEAD_CAVEAT,
            }
        )
    return out
