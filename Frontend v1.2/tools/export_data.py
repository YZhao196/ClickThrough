"""Export the static data snapshot used by Frontend v1.2.

Run from the repository root with the engine importable:

    python "Frontend v1.2/tools/export_data.py"

The snapshot is deliberately trimmed: the design prototype needs the fields a
page shows, not the whole trace blob. Step screenshots are copied into
``assets/shots`` so the prototype opens without a store or a server.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parents[1]
SHOTS = OUT / "assets" / "shots"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from clickthrough.report.app import run_blob  # noqa: E402
from clickthrough.store import TraceStore  # noqa: E402

# (scenario, store, slug, project card)
SCENARIOS = (
    ("invite_and_upgrade", "runs/verification/browser/suite", "invite"),
    ("adversarial_access_control", "runs-live-ollama", "attack"),
    ("clean_two_factor", "runs-live-ollama", "clean"),
    ("explore-create-a-workspace", "runs-live-ollama", "explore"),
)


def _trim_step(step: dict[str, Any], slug: str, store: TraceStore) -> dict[str, Any]:
    shot = None
    ref = step.get("screenshot_png")
    if ref:
        source = store.artifact_path(ref)
        if source.is_file():
            name = f"{slug}-{int(step.get('index') or 0):04d}.png"
            shutil.copyfile(source, SHOTS / name)
            shot = f"assets/shots/{name}"
    screen_text = step.get("screen_text") or ""
    if "/" in screen_text or "\\" in screen_text:
        screen_text = store.read_artifact(screen_text)
    return {
        "index": step.get("index"),
        "action": _action(step),
        "screen": step.get("screen_title") or step.get("screen_ref") or "",
        "shot": shot,
        "text": screen_text[:900],
        "reasoning": step.get("reasoning") or "",
        "facts": [f.get("kind") for f in step.get("facts") or [] if isinstance(f, dict)],
        "video_offset": step.get("video_offset") or 0.0,
        "point": step.get("point"),
        "end_point": step.get("end_point"),
        "button": step.get("button"),
        "clicks": step.get("clicks"),
    }


def _action(step: dict[str, Any]) -> str:
    verb = str(step.get("action") or "acted")
    if verb == "click":
        if step.get("clicks") == 2:
            verb = "double-click"
        elif step.get("button") == "right":
            verb = "right-click"
    elif verb == "press" and step.get("keys"):
        verb = f"press {step['keys']}"
    elif verb == "drag" and step.get("end_point"):
        verb = f"drag {step.get('point')} to {step.get('end_point')}"
    label = step.get("believed_label") or ""
    return f"{verb} {label!r}" if label else verb


def _trim_finding(finding: dict[str, Any]) -> dict[str, Any]:
    evidence = finding.get("evidence") or {}
    return {
        "id": finding.get("id"),
        "summary": finding.get("summary"),
        "severity": finding.get("severity"),
        "severity_label": finding.get("severity_label"),
        "kind_label": finding.get("kind_label"),
        "category_label": finding.get("category_label"),
        "screen_title": finding.get("screen_title"),
        "recurrence": finding.get("recurrence"),
        "code_ref": finding.get("code_ref"),
        "attributability": finding.get("attributability_label"),
        "confidence": finding.get("attributability_confidence"),
        "impact": finding.get("impact"),
        "step": evidence.get("step_index"),
        "believed": evidence.get("believed_label"),
        "facts": [
            {"kind": f.get("kind"), "detail": f.get("detail")}
            for f in finding.get("facts") or []
            if isinstance(f, dict)
        ],
    }


def _scenario(scenario: str, store_root: str, slug: str) -> dict[str, Any]:
    store = TraceStore(ROOT / store_root)
    blob = run_blob(store, scenario)
    runs = blob.get("runs") or []
    primary = runs[0] if runs else {}
    steps = [
        _trim_step(step, slug, store)
        for step in primary.get("trace") or []
    ]
    analytic = blob.get("analytics") or {}
    routes = blob.get("routes") or {}
    scenario_meta = blob.get("scenario") or {}
    video = None
    video_ref = primary.get("video_ref")
    if video_ref:
        source = store.artifact_path(video_ref)
        if source.is_file():
            (OUT / "assets" / "video").mkdir(parents=True, exist_ok=True)
            name = f"{slug}.webm"
            shutil.copyfile(source, OUT / "assets" / "video" / name)
            video = f"assets/video/{name}"
    return {
        "id": scenario,
        "store": store_root,
        "slug": slug,
        "app": scenario_meta.get("app_name") or scenario,
        "goal": scenario_meta.get("goal") or scenario_meta.get("goal_text") or "",
        "success": scenario_meta.get("success_condition") or "",
        "agent": scenario_meta.get("agent_model") or "",
        "agent_version": scenario_meta.get("agent_version") or "",
        "substrate": scenario_meta.get("substrate") or "",
        "run_type": scenario_meta.get("run_type") or "comprehension",
        "objective": scenario_meta.get("objective_label") or "",
        "tenant": scenario_meta.get("tenant_id") or "",
        "repo": scenario_meta.get("repo_ref") or "",
        "caveat": blob.get("caveat") or "",
        "runs": [
            {
                "id": run.get("id"),
                "outcome": run.get("outcome"),
                "label": run.get("outcome_label"),
                "steps": run.get("steps"),
                "wall_clock": run.get("wall_clock"),
                "agent": run.get("agent_model"),
                "final_screen": run.get("final_screen"),
                "findings": _findings_for(run, blob),
            }
            for run in runs
        ],
        "findings": [_trim_finding(f) for f in blob.get("findings") or []],
        "analytics": {
            "runs": analytic.get("runs"),
            "finished": analytic.get("finished"),
            "floor": analytic.get("floor"),
            "hardest": analytic.get("hardest") or [],
            "screens": [
                {
                    key: screen.get(key)
                    for key in (
                        "screen",
                        "title",
                        "reached_by",
                        "visits",
                        "steps",
                        "no_progress",
                        "reversals",
                        "loops",
                        "failure_rate",
                        "rankable",
                    )
                }
                for screen in analytic.get("screens") or []
            ],
        },
        "routes": {
            "necessary": routes.get("necessary") or [],
            "necessary_screens": routes.get("necessary_screens") or [],
        },
        "episodes": [
            {
                "id": episode.get("id"),
                "first": episode.get("first_step"),
                "last": episode.get("last_step"),
                "summary": episode.get("summary"),
            }
            for episode in primary.get("episodes") or []
        ],
        "adversarial": blob.get("adversarial"),
        "video": video,
        "steps": steps,
    }


def _findings_for(run: dict[str, Any], blob: dict[str, Any]) -> int:
    return sum(
        1
        for finding in blob.get("findings") or []
        if str((finding.get("evidence") or {}).get("run_id") or "") == str(run.get("id"))
    )


def main() -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    scenarios = {
        scenario: _scenario(scenario, store, slug)
        for scenario, store, slug in SCENARIOS
    }
    projects = [
        {
            "name": "Northwind",
            "folder": "github.com/northwind/app",
            "scenario": "invite_and_upgrade",
            "kind": "comprehension",
            "runs": len(scenarios["invite_and_upgrade"]["runs"]),
            "findings": len(scenarios["invite_and_upgrade"]["findings"]),
            "outcome": "gave up",
            "preview": next(
                (s["shot"] for s in scenarios["invite_and_upgrade"]["steps"] if s["shot"]),
                "",
            ),
        },
        {
            "name": "Partner Portal",
            "folder": "fixtures/partner_portal",
            "scenario": "adversarial_access_control",
            "kind": "adversarial",
            "runs": len(scenarios["adversarial_access_control"]["runs"]),
            "findings": len(scenarios["adversarial_access_control"]["findings"]),
            "outcome": "objective reached",
            "preview": next(
                (s["shot"] for s in scenarios["adversarial_access_control"]["steps"] if s["shot"]),
                "",
            ),
        },
        {
            "name": "Clean Baseline",
            "folder": "fixtures/clean_baseline",
            "scenario": "clean_two_factor",
            "kind": "comprehension",
            "runs": len(scenarios["clean_two_factor"]["runs"]),
            "findings": len(scenarios["clean_two_factor"]["findings"]),
            "outcome": "goal reached",
            "preview": next(
                (s["shot"] for s in scenarios["clean_two_factor"]["steps"] if s["shot"]),
                "",
            ),
        },
        {
            "name": "Demo App",
            "folder": "fixtures/demo_app",
            "scenario": "explore-create-a-workspace",
            "kind": "comprehension",
            "runs": len(scenarios["explore-create-a-workspace"]["runs"]),
            "findings": len(scenarios["explore-create-a-workspace"]["findings"]),
            "outcome": "timeout",
            "preview": next(
                (s["shot"] for s in scenarios["explore-create-a-workspace"]["steps"] if s["shot"]),
                "",
            ),
        },
    ]
    for project in projects:
        if project["scenario"] not in scenarios:
            continue
        scenario = scenarios[project["scenario"]]
        scenario["title"] = project["name"]
        project["run_list"] = [
            {
                "scenario": project["scenario"],
                "goal": scenario["goal"],
                "outcome": scenario["runs"][0]["label"] if scenario["runs"] else "recorded",
                "findings": len(scenario["findings"]),
                "steps": len(scenario["steps"]),
                "kind": scenario["run_type"],
            }
        ]

    payload = {
        "generated": "2026-12-07",
        "projects": projects,
        "scenarios": scenarios,
    }
    (OUT / "js" / "data.js").write_text(
        "// Generated by tools/export_data.py from the trace stores named below.\n"
        "window.CT_DATA = "
        + json.dumps(payload, ensure_ascii=False, indent=1)
        + ";\n",
        encoding="utf-8",
    )
    print("wrote", OUT / "js" / "data.js")
    print("shots", len(list(SHOTS.glob("*.png"))))


if __name__ == "__main__":
    main()
