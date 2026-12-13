"""Keeping the trace store from becoming an unmanaged copy of an application. §2.4.

A run records screenshots, DOM snapshots, and video of somebody's product. That
is the evidence the report is built on, and it is also the most sensitive thing
this tool produces. §2.4 does not say how long to keep it; this module makes the
answer a policy somebody can state and a command that applies it, rather than a
decision nobody made.

Two limits, because they answer different questions:

- **Age** — how long after a run its evidence may remain. A date is what a
  privacy review asks for.
- **Count** — how many runs to keep regardless of age. A busy week should not
  evict the baseline a delta is measured against, and an idle month should not
  keep everything forever.

Media can be removed without removing the trace: the run's steps, facts, and
findings stay, and the screenshots and video they point at are deleted. That is
the lighter of the two deletions and the one most likely to be wanted, because
the media is the bulk of the disk and the most identifying part.

Nothing here runs automatically. ``apply`` is called by the CLI after a person
has seen what it would remove; a tool that quietly deleted somebody's evidence
on startup would be one nobody could trust with it.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .schema import read_json, write_json

ENV_DAYS = "CLICKTHROUGH_RETENTION_DAYS"
ENV_RUNS = "CLICKTHROUGH_RETENTION_RUNS"


@dataclass(frozen=True)
class RetentionPolicy:
    """What may be kept, for how long, and how much."""

    days: int = 30
    max_runs: int = 200
    keep_media: bool = True

    def __post_init__(self) -> None:
        if self.days < 0:
            raise ValueError("retention days cannot be negative")
        if self.max_runs < 0:
            raise ValueError("retention max_runs cannot be negative")

    @classmethod
    def from_env(cls) -> "RetentionPolicy":
        """The environment's policy, falling back to the defaults.

        Read at call time rather than at import so a shell can set it for one
        command, the same convention the worker count uses.
        """
        def _int(name: str, default: int) -> int:
            raw = os.environ.get(name, "").strip()
            try:
                return max(0, int(raw)) if raw else default
            except ValueError:
                return default

        return cls(days=_int(ENV_DAYS, 30), max_runs=_int(ENV_RUNS, 200))

    def describe(self) -> str:
        media = "kept" if self.keep_media else "removed with the run"
        return (
            f"runs older than {self.days} day(s) are removed; at most "
            f"{self.max_runs} run(s) are kept; media {media}"
        )


@dataclass
class RetentionPlan:
    """What applying a policy would do, before anything is deleted."""

    remove_runs: list[str]
    strip_media: list[str]
    keep_runs: list[str]
    policy: RetentionPolicy

    @property
    def empty(self) -> bool:
        return not self.remove_runs and not self.strip_media

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy": {
                "days": self.policy.days,
                "max_runs": self.policy.max_runs,
                "keep_media": self.policy.keep_media,
            },
            "remove_runs": list(self.remove_runs),
            "strip_media": list(self.strip_media),
            "keep_runs": len(self.keep_runs),
        }


def _valid_run_id(run_id: str) -> bool:
    """A run id that cannot escape the store root when joined onto it (F-07)."""
    name = str(run_id or "")
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name:
        return False
    if Path(name).is_absolute() or (len(name) > 1 and name[1] == ":"):
        return False
    return True


def _contained_run_dir(store: Any, run_id: str) -> Path | None:
    """The run directory if it is a real child of the store and holds run.json.

    Both conditions are required before anything is deleted: the id must be a
    simple name, the resolved directory must be directly under the store root,
    and it must carry a ``run.json`` so a stray directory is not removed by a
    tampered index entry (F-07).
    """
    if not _valid_run_id(run_id):
        return None
    root = Path(store.root).resolve()
    try:
        target = (root / run_id).resolve()
    except OSError:
        return None
    if target.parent != root:
        return None
    if not (target / "run.json").is_file():
        return None
    return target


def _run_entries(store: Any) -> list[dict[str, Any]]:
    """Every run with an on-disk trace, newest first, with its date."""
    out: list[dict[str, Any]] = []
    for entry in store.history():
        run_id = str(entry.get("run_id") or "")
        # A tampered index can name ``..\\..\\victim``; it is not a run of this
        # store, so it is never planned for removal (F-07).
        if not _valid_run_id(run_id) or not store.run_exists(run_id):
            continue
        started = str(entry.get("started_at") or "")
        stamp = _parse_time(started)
        if stamp is None:
            run_file = store.root / run_id / "run.json"
            try:
                stamp = datetime.fromtimestamp(run_file.stat().st_mtime, tz=timezone.utc)
            except OSError:
                stamp = datetime.now(timezone.utc)
        out.append({"run_id": run_id, "started_at": stamp, "entry": entry})
    out.sort(key=lambda item: (item["started_at"], item["run_id"]), reverse=True)
    return out


def plan(store: Any, policy: RetentionPolicy | None = None, now: datetime | None = None) -> RetentionPlan:
    """Work out what the policy would remove. Reads only."""
    policy = policy or RetentionPolicy.from_env()
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=policy.days)
    entries = _run_entries(store)

    remove: list[str] = []
    keep: list[str] = []
    for index, item in enumerate(entries):
        too_old = item["started_at"] < cutoff
        over_count = policy.max_runs > 0 and index >= policy.max_runs
        if too_old or over_count:
            remove.append(item["run_id"])
        else:
            keep.append(item["run_id"])

    strip: list[str] = []
    if not policy.keep_media:
        for run_id in keep:
            if _media_for(store, run_id):
                strip.append(run_id)
    return RetentionPlan(remove_runs=remove, strip_media=strip, keep_runs=keep, policy=policy)


def apply(
    store: Any,
    policy: RetentionPolicy | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply the plan. Deletion is by run directory, and the index is rebuilt.

    Order matters: the run directories go first, then the index entry, then a
    history snapshot that names a removed run. A crash between the first and
    second leaves an index entry for a missing run, which every reader already
    tolerates; the reverse order would leave a trace nothing can see, which is
    the failure this module exists to avoid.
    """
    chosen = plan(store, policy, now)
    removed: list[str] = []
    for run_id in chosen.remove_runs:
        # Re-checked at the sink, not only in the plan: deletion is the one
        # irreversible thing here, and a crafted `index.json` must not turn a
        # simple-name plan entry into an out-of-store rmtree (F-07).
        path = _contained_run_dir(store, run_id)
        if path is None:
            continue
        try:
            shutil.rmtree(path)
            removed.append(run_id)
        except OSError:
            continue

    if removed:
        _prune_index(store, set(removed))
        _prune_history(store, set(removed))

    stripped: list[str] = []
    for run_id in chosen.strip_media:
        if _strip_media(store, run_id):
            stripped.append(run_id)

    return {
        "removed_runs": removed,
        "stripped_media": stripped,
        "kept_runs": len(chosen.keep_runs) - len(stripped),
        "policy": {
            "days": chosen.policy.days,
            "max_runs": chosen.policy.max_runs,
            "keep_media": chosen.policy.keep_media,
        },
    }


# --------------------------------------------------------------------------
# Internals
# --------------------------------------------------------------------------


def _parse_time(value: str) -> datetime | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _media_for(store: Any, run_id: str) -> list[Path]:
    run_dir = store.root / run_id
    out = list((run_dir / "steps").glob("*.png")) if (run_dir / "steps").exists() else []
    video = run_dir / "video"
    if video.exists():
        out.extend(p for p in video.iterdir() if p.is_file())
    return out


def _strip_media(store: Any, run_id: str) -> bool:
    files = _media_for(store, run_id)
    if not files:
        return False
    for path in files:
        try:
            path.unlink()
        except OSError:
            pass
    # The trace keeps the step and its text evidence; only the pointers to
    # pixels are cleared, so a report does not render a broken image and claim
    # the screenshot existed.
    try:
        from .schema import Run

        run = store.load_run(run_id)
        changed = False
        for step in run.steps:
            if step.screenshot_png is not None:
                step.screenshot_png = None
                changed = True
            if step.video_offset is not None:
                step.video_offset = None
                changed = True
        if run.video_ref:
            run.video_ref = None
            changed = True
        if changed:
            write_json(store.root / run_id / "run.json", run.to_dict())
    except (OSError, ValueError, KeyError):
        pass
    return True


def _prune_index(store: Any, removed: set[str]) -> None:
    path = store.root / "index.json"
    if not path.exists():
        return
    try:
        history = read_json(path)
    except (OSError, json.JSONDecodeError):
        return
    kept = [entry for entry in history if entry.get("run_id") not in removed]
    write_json(path, kept)


def _prune_history(store: Any, removed: set[str]) -> None:
    """Drop removed runs from the snapshot entries that name them.

    A snapshot with no runs left is removed entirely. One with some runs left
    keeps the entry but replaces its `run_ids`, so the delta it describes is
    not computed over runs that no longer exist.
    """
    history_dir = store.root / "history"
    if not history_dir.exists():
        return
    for path in history_dir.glob("*.json"):
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(entries, list):
            continue
        kept = []
        for entry in entries:
            ids = entry.get("run_ids") or []
            remaining = [r for r in ids if r not in removed]
            if ids and not remaining:
                continue
            entry["run_ids"] = remaining
            kept.append(entry)
        write_json(path, kept)
