"""Live view of a run in progress. Design §2.4, §8.

A run writes each step's evidence into the trace store as it goes and writes
``run.json`` only once it has finished (``store.save_run``). A run being written
is therefore *visible* as a directory that has steps and no ``run.json`` — the
store's own write order is the signal, and it needs no lock, no heartbeat, and
no second file to keep in step with the first (§2.4).

That same write order bounds what a live view can honestly show. Before
``run.json`` exists the step's action is not on disk: the probes that leave an
account of it write ``probe.json``. The live view reads whichever is present and
says plainly when neither is, rather than inferring an action the trace does not
hold (§8.1).
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..store import TraceStore

# Finished runs are shown too, but only the most recent few: the live page is
# about what is happening now, not a second run history.
RECENT_FINISHED = 12


# --------------------------------------------------------------------------
# Finding runs
# --------------------------------------------------------------------------


def _run_directories(store: TraceStore) -> list[Path]:
    """Top-level directories that are runs: they carry steps or a run.json.

    ``scenarios/`` and a directory a run created but never wrote to carry
    neither marker, so neither is listed.
    """
    try:
        entries = sorted(store.root.iterdir())
    except OSError:
        return []
    out: list[Path] = []
    for p in entries:
        if not p.is_dir():
            continue
        try:
            if (p / "run.json").exists() or (p / "steps").is_dir():
                out.append(p)
        except OSError:
            continue
    return out


def _step_indices(run_dir: Path) -> list[int]:
    """The step numbers that have left any artifact behind, oldest first."""
    steps = run_dir / "steps"
    try:
        names = [p.name for p in steps.iterdir() if p.is_file()]
    except OSError:
        return []
    seen: set[int] = set()
    for name in names:
        stem, dot, _ = name.partition(".")
        if dot and len(stem) == 4 and stem.isdigit():
            seen.add(int(stem))
    return sorted(seen)


# --------------------------------------------------------------------------
# Reading the store
# --------------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _newest_epoch(run_dir: Path) -> float:
    steps = run_dir / "steps"
    latest = 0.0
    try:
        for p in steps.iterdir():
            try:
                latest = max(latest, p.stat().st_mtime)
            except OSError:
                pass
    except OSError:
        pass
    return latest


def _iso(epoch: float) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


def _age(epoch: float) -> int | None:
    if not epoch:
        return None
    return max(0, int(time.time() - epoch))


def _watch_url(run_id: str) -> str:
    return "/watch?run=" + quote(run_id, safe="")


def _step_from_artifacts(run_id: str, index: int, run_dir: Path) -> dict[str, Any]:
    steps = run_dir / "steps"
    stem = f"{index:04d}"
    png = steps / f"{stem}.png"
    screen_txt = steps / f"{stem}.screen.txt"
    dom = steps / f"{stem}.dom.json"
    probe = steps / f"{stem}.probe.json"

    out: dict[str, Any] = {
        "index": index,
        "screenshot_ref": f"{run_id}/steps/{stem}.png" if png.is_file() else None,
        "screen_text_ref": (
            f"{run_id}/steps/{stem}.screen.txt" if screen_txt.is_file() else None
        ),
        "screen_id": "",
        "route": "",
        "action": None,
        "action_source": "none",
        "believed_label": None,
        "error": None,
    }
    dom_data = _read_json(dom)
    if isinstance(dom_data, dict):
        out["screen_id"] = str(dom_data.get("screen_id") or "")
        out["route"] = str(dom_data.get("route") or "")
    probe_data = _read_json(probe)
    if isinstance(probe_data, dict) and probe_data.get("action"):
        out["action"] = str(probe_data["action"])
        out["action_source"] = "probe"
    return out


def _step_from_run(run_id: str, step_dict: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    """A finished run's step, where the action has finally been written."""
    index = int(step_dict.get("index", 0))
    out = _step_from_artifacts(run_id, index, run_dir)
    action = step_dict.get("action") or {}
    if action.get("kind"):
        out["action"] = str(action["kind"])
        out["action_source"] = "run"
        out["believed_label"] = action.get("believed_label")
    if step_dict.get("screenshot_png"):
        out["screenshot_ref"] = step_dict["screenshot_png"]
    out["error"] = step_dict.get("error_message")
    return out


def _newest_step(
    run_dir: Path, indices: list[int], run: dict[str, Any] | None
) -> dict[str, Any] | None:
    if not indices:
        return None
    run_id = run_dir.name
    if run is not None:
        run_steps = run.get("steps") or []
        if run_steps:
            return _step_from_run(run_id, run_steps[-1], run_dir)
    return _step_from_artifacts(run_id, indices[-1], run_dir)


# --------------------------------------------------------------------------
# Payloads
# --------------------------------------------------------------------------


def live_payload(store: TraceStore, run_id: str) -> dict[str, Any] | None:
    """One run's live state, or None when the store holds no such run."""
    if not _is_simple_name(run_id):
        return None
    run_dir = store.root / run_id
    if not run_dir.is_dir():
        return None

    run_json = run_dir / "run.json"
    indices = _step_indices(run_dir)
    finished = run_json.exists()
    if not finished and not indices:
        return None

    run = _read_json(run_json) if finished else None
    if not isinstance(run, dict):
        run = None

    epoch = _newest_epoch(run_dir)
    step = _newest_step(run_dir, indices, run)

    payload: dict[str, Any] = {
        "run_id": run_id,
        "url": _watch_url(run_id),
        "finished": finished,
        "in_progress": not finished,
        "steps": len((run or {}).get("steps") or []) if run else len(indices),
        "step": step,
        "outcome": (run or {}).get("outcome"),
        "scenario_id": (run or {}).get("scenario_id"),
        "agent_model": (run or {}).get("agent_model"),
        "substrate": (run or {}).get("substrate"),
        "last_step_at": _iso(epoch),
        "age_seconds": _age(epoch),
        "report_url": None,
    }
    scenario_id = payload["scenario_id"]
    if scenario_id:
        payload["report_url"] = "/report?scenario=" + quote(str(scenario_id), safe="")
    return payload


def watch_payload(store: TraceStore) -> dict[str, Any]:
    """Runs in progress and the runs that finished most recently."""
    in_progress: list[dict[str, Any]] = []
    finished_dirs: list[tuple[float, Path]] = []

    for run_dir in _run_directories(store):
        run_json = run_dir / "run.json"
        try:
            if run_json.exists():
                finished_dirs.append((run_json.stat().st_mtime, run_dir))
                continue
        except OSError:
            continue
        indices = _step_indices(run_dir)
        if indices:
            in_progress.append(_in_progress_entry(run_dir, indices))

    finished_dirs.sort(key=lambda pair: pair[0], reverse=True)
    recent = [
        entry
        for _, run_dir in finished_dirs[:RECENT_FINISHED]
        if (entry := _finished_entry(run_dir)) is not None
    ]
    in_progress.sort(key=lambda e: e["last_step_epoch"] or 0.0, reverse=True)
    return {"in_progress": in_progress, "recent": recent, "watching": len(in_progress)}


def newest_screenshot_ref(store: TraceStore, run_id: str) -> str:
    """The store-relative ref of a run's newest screen, or "".

    ``run.json`` names it, and that is the path that matters: it is one small
    read, where falling back to a scan of ``steps/`` is proportional to the
    length of the run. A long run's ``steps/`` directory is not small, and this
    is called once per row on a list page.

    The fallback walks back to the newest step that actually has a screenshot,
    rather than assuming the newest step does — a step whose capture failed has
    no PNG, and a broken image is a worse answer than an older one.
    """
    if not _is_simple_name(run_id):
        return ""
    run_dir = store.root / run_id
    if not run_dir.is_dir():
        return ""
    run = _read_json(run_dir / "run.json")
    if isinstance(run, dict):
        steps = run.get("steps") or []
        if steps:
            ref = (steps[-1] or {}).get("screenshot_png")
            if ref:
                return str(ref)
    for index in sorted(_step_indices(run_dir), reverse=True):
        if (run_dir / "steps" / f"{index:04d}.png").is_file():
            return f"{run_id}/steps/{index:04d}.png"
    return ""


def _in_progress_entry(run_dir: Path, indices: list[int]) -> dict[str, Any]:
    index = indices[-1]
    step = _step_from_artifacts(run_dir.name, index, run_dir)
    epoch = _newest_epoch(run_dir)
    return {
        "run_id": run_dir.name,
        "url": _watch_url(run_dir.name),
        "steps": len(indices),
        "newest_step": index,
        # Carried on the bulk payload so a page of previews needs one request
        # per tick rather than one per preview. The step is already computed
        # here; it was simply not passed on.
        "screenshot_ref": step.get("screenshot_ref") or "",
        "screen_text_ref": step.get("screen_text_ref") or "",
        "screen_id": step.get("screen_id") or "",
        "route": step.get("route") or "",
        "action": step.get("action"),
        "action_source": step.get("action_source", "none"),
        "last_step_at": _iso(epoch),
        "last_step_epoch": epoch,
        "age_seconds": _age(epoch),
    }


def _finished_entry(run_dir: Path) -> dict[str, Any] | None:
    run = _read_json(run_dir / "run.json")
    if not isinstance(run, dict):
        # run.json exists but is unreadable: the run is no longer in progress,
        # and there is nothing more to say about it here.
        return {
            "run_id": run_dir.name,
            "url": _watch_url(run_dir.name),
            "scenario_id": None,
            "agent_model": "",
            "outcome": "finishing",
            "steps": 0,
            "wall_clock": None,
            "report_url": None,
            "finished_at": "",
            "finished_epoch": 0.0,
        }
    try:
        epoch = (run_dir / "run.json").stat().st_mtime
    except OSError:
        epoch = 0.0
    scenario_id = run.get("scenario_id")
    return {
        "run_id": run_dir.name,
        "url": _watch_url(run_dir.name),
        "scenario_id": scenario_id,
        "agent_model": run.get("agent_model") or "",
        "outcome": run.get("outcome") or "",
        "steps": len(run.get("steps") or []),
        "wall_clock": _wall_clock(run),
        "report_url": (
            "/report?scenario=" + quote(str(scenario_id), safe="") if scenario_id else None
        ),
        "finished_at": _iso(epoch),
        "finished_epoch": epoch,
    }


def _wall_clock(run: dict[str, Any]) -> float | None:
    steps = run.get("steps") or []
    if not steps:
        return None
    last = steps[-1] or {}
    timestamp = last.get("timestamp")
    return round(float(timestamp), 3) if isinstance(timestamp, (int, float)) else None


def _is_simple_name(name: str) -> bool:
    """A run id that cannot escape the store root when joined onto it.

    The run id arrives from a query string, so ``../`` and drive-absolute forms
    are refused here as well as at the artifact guard in the server.
    """
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name:
        return False
    if Path(name).is_absolute() or (len(name) > 1 and name[1] == ":"):
        return False
    return True


def in_progress_run_ids(store: TraceStore) -> list[str]:
    """Run ids currently being written, newest step first."""
    return [entry["run_id"] for entry in watch_payload(store)["in_progress"]]
