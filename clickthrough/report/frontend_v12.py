"""Live data for the v1.2 desktop interface. Design §8.

The static prototype in ``Frontend v1.2`` reads ``window.CT_DATA``. This module
builds that same shape from the live trace store, with artifact and video refs
pointing at the server's existing ``/artifact`` route rather than at copied
files. The interface therefore needs no separate API: the server serves the
files, the data script, and the evidence from one origin.
"""

from __future__ import annotations

import json
import time
import urllib.parse
from typing import Any

from ..store import TraceStore
from .app import projects, run_blob, setup_info

# Rebuilding every project's analysis on every poll is wasteful; a two-second
# cache still follows a run being written closely enough for a local tool.
_CACHE_SECONDS = 2.0
_cache: dict[str, Any] = {"key": None, "at": 0.0, "payload": None}


def data_js(store: TraceStore, jobs: Any = None) -> str:
    payload = snapshot(store, jobs)
    return "window.CT_DATA = " + json.dumps(payload, ensure_ascii=False) + ";\n"


def invalidate() -> None:
    """Drop the cached snapshot after a settings write."""
    _cache.update(key=None, at=0.0, payload=None)


def snapshot(store: TraceStore, jobs: Any = None) -> dict[str, Any]:
    key = (str(store.root), len(store.history()), id(jobs))
    now = time.monotonic()
    if (
        _cache["payload"] is not None
        and _cache["key"] == key
        and now - _cache["at"] < _CACHE_SECONDS
    ):
        return _cache["payload"]

    out_projects = []
    scenarios: dict[str, Any] = {}
    for project in projects(store, jobs):
        entries = []
        for row in project.runs or []:
            scenario_id = str(row.get("id") or "")
            if not scenario_id:
                continue
            if scenario_id not in scenarios:
                try:
                    blob = run_blob(store, scenario_id)
                except Exception:  # noqa: BLE001 — one unreadable batch must not hide the rest
                    continue
                trimmed = _scenario(store, blob, scenario_id)
                trimmed["title"] = project.name
                scenarios[scenario_id] = trimmed
            scenario = scenarios[scenario_id]
            entries.append(
                {
                    "scenario": scenario_id,
                    "goal": row.get("goal") or scenario["goal"],
                    "outcome": scenario["runs"][0]["label"] if scenario["runs"] else "recorded",
                    "findings": len(scenario["findings"]),
                    "steps": len(scenario["steps"]),
                    "kind": scenario["run_type"],
                }
            )
        if not entries:
            continue
        out_projects.append(_project(project, entries, scenarios))

    from ..runapp import browser_available, model_configured

    payload = {
        "generated": time.strftime("%Y-%m-%d"),
        "live": True,
        # What the launcher needs to say before somebody fills in a form: a
        # run cannot start without a model and a browser, and finding that out
        # after the form is submitted is the wrong end of the run.
        "ready": {
            "model": model_configured(),
            "browser": browser_available(),
        },
        "settings": setup_info(),
        "projects": out_projects,
        "scenarios": scenarios,
    }
    _cache.update(key=key, at=now, payload=payload)
    return payload


def _artifact(ref: str | None) -> str | None:
    if not ref:
        return None
    return "/artifact?ref=" + urllib.parse.quote(ref, safe="")


def _project(
    project: Any, entries: list[dict[str, Any]], scenarios: dict[str, Any]
) -> dict[str, Any]:
    primary = entries[0]
    scenario = scenarios[primary["scenario"]]
    preview = next((step["shot"] for step in scenario["steps"] if step.get("shot")), None)
    if not preview:
        preview = _artifact(str((project.runs or [{}])[0].get("preview_ref") or ""))
    return {
        "name": project.name,
        "folder": project.folder or project.url,
        "scenario": primary["scenario"],
        "kind": primary["kind"],
        "runs": len(entries),
        "findings": sum(entry["findings"] for entry in entries),
        "outcome": primary["outcome"],
        "preview": preview,
        "run_list": entries,
    }


def _scenario(store: TraceStore, blob: dict[str, Any], scenario_id: str) -> dict[str, Any]:
    runs = blob.get("runs") or []
    primary = runs[0] if runs else {}
    scenario_meta = blob.get("scenario") or {}
    analytic = blob.get("analytics") or {}
    routes = blob.get("routes") or {}
    video = _artifact(primary.get("video_ref"))

    steps = [
        _step(store, step)
        for step in primary.get("trace") or []
    ]
    return {
        "id": scenario_id,
        "app": scenario_meta.get("app_name") or scenario_id,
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
                "findings": 0,
            }
            for run in runs
        ],
        "findings": [_finding(finding) for finding in blob.get("findings") or []],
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


def _step(store: TraceStore, step: dict[str, Any]) -> dict[str, Any]:
    text_ref = str(step.get("screen_text") or "")
    text = store.read_artifact(text_ref) if "/" in text_ref else text_ref
    return {
        "index": step.get("index"),
        "action": _action(step),
        "screen": step.get("screen_title") or step.get("screen_ref") or "",
        "shot": _artifact(step.get("screenshot_png")),
        "text": text[:900],
        "reasoning": step.get("reasoning") or "",
        "facts": [
            fact.get("kind")
            for fact in step.get("facts") or []
            if isinstance(fact, dict)
        ],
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


def _finding(finding: dict[str, Any]) -> dict[str, Any]:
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
            {"kind": fact.get("kind"), "detail": fact.get("detail")}
            for fact in finding.get("facts") or []
            if isinstance(fact, dict)
        ],
    }
