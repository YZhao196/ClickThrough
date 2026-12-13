"""Trace store. Design §2.4.

Normalises every run into one canonical trajectory format. The trace is the
single source of truth; video is a view onto it, indexed by offset so any
finding deep-links to the exact moment.

On-disk layout::

    <root>/
      index.json                      run history for §8.1 deltas and sparklines
      <run_id>/
        run.json                      canonical trajectory (Run + Steps)
        episodes.json                 deterministic segmentation result
        findings.json                 reviewer output for this run
        steps/0001.screen.txt         the rendered screen, as the agent saw it
        steps/0001.dom.json           DOM snapshot
        steps/0001.ax.json            accessibility-tree snapshot
        steps/0001.png                screenshot (if a real browser produced one)
        video/<run_id>.webm           local capture (optional)

Every evidence bundle is addressable, so a reviewer and a human can both go
straight to the step a finding cites.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Iterator

from .schema import (
    Bundle,
    Episode,
    Finding,
    Label,
    Run,
    Scenario,
    read_json,
    write_json,
)


def _restrict(path: Path, mode: int) -> None:
    """Apply a POSIX mode, doing nothing on Windows (N-03).

    The trace holds screenshots, video, page text and goals. On POSIX a typical
    umask leaves them world-readable, so the store is 0700 and its files 0600.
    Windows has no equivalent POSIX mode; its per-user ACLs already scope the
    profile directory, so the call is skipped rather than faked.
    """
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _is_simple_scenario_id(scenario_id: str) -> bool:
    """A scenario id that cannot escape ``<root>/scenarios`` when joined (F-03)."""
    name = str(scenario_id or "")
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name:
        return False
    if Path(name).is_absolute() or (len(name) > 1 and name[1] == ":"):
        return False
    return True


class TraceStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        _restrict(self.root, 0o700)
        # `_index_run` reads the whole index, appends to it, and writes it back.
        # That is safe while runs happen one at a time and loses entries the
        # moment two finish together, which is exactly what a swarm does. The
        # lock is per store instance, which is enough: one process writes one
        # store.
        self._index_lock = threading.Lock()

    # -- runs -------------------------------------------------------------

    def run_dir(self, run_id: str) -> Path:
        d = self.root / run_id
        d.mkdir(parents=True, exist_ok=True)
        _restrict(d, 0o700)
        return d

    def save_run(self, run: Run) -> Path:
        d = self.run_dir(run.id)
        path = d / "run.json"
        write_json(path, run.to_dict())
        self._index_run(run)
        return path

    def load_run(self, run_id: str) -> Run:
        return Run.from_dict(read_json(self.run_dir(run_id) / "run.json"))

    def run_exists(self, run_id: str) -> bool:
        return (self.root / run_id / "run.json").exists()

    def iter_runs(self, scenario_id: str | None = None) -> Iterator[Run]:
        for entry in self.history():
            if scenario_id and entry.get("scenario_id") != scenario_id:
                continue
            if not self.run_exists(entry["run_id"]):
                continue
            yield self.load_run(entry["run_id"])

    def runs_for(self, scenario_id: str) -> list[Run]:
        return list(self.iter_runs(scenario_id))

    # -- episodes ---------------------------------------------------------

    def save_episodes(self, run_id: str, episodes: list[Episode]) -> Path:
        path = self.run_dir(run_id) / "episodes.json"
        write_json(path, [e.to_dict() for e in episodes])
        return path

    def load_episodes(self, run_id: str) -> list[Episode]:
        path = self.run_dir(run_id) / "episodes.json"
        if not path.exists():
            return []
        return [Episode.from_dict(d) for d in read_json(path)]

    # -- findings ---------------------------------------------------------

    def save_findings(self, run_id: str, findings: list[Finding]) -> Path:
        path = self.run_dir(run_id) / "findings.json"
        write_json(path, [f.to_dict() for f in findings])
        return path

    def load_findings(self, run_id: str) -> list[Finding]:
        path = self.run_dir(run_id) / "findings.json"
        if not path.exists():
            return []
        return [Finding.from_dict(d) for d in read_json(path)]

    def find_finding(self, finding_id: str) -> Finding | None:
        for entry in self.history():
            run_id = entry["run_id"]
            if not self.run_exists(run_id):
                continue
            for f in self.load_findings(run_id):
                if f.id == finding_id:
                    return f
        return None

    # -- scenarios --------------------------------------------------------

    def save_scenario(self, scenario: Scenario) -> Path:
        if not _is_simple_scenario_id(scenario.id):
            raise ValueError(f"scenario id escapes the store: {scenario.id!r}")
        path = self.root / "scenarios" / f"{scenario.id}.json"
        write_json(path, scenario.to_dict())
        return path

    def load_scenario(self, scenario_id: str) -> Scenario:
        """Load a scenario by id, refusing one that would leave the store.

        The id can arrive from a report query string, so ``..``, a separator, or
        an absolute path is refused here as well as at the server and the
        application layer (F-03). The resolved path must be a direct child of
        ``<root>/scenarios`` and exist as a file.
        """
        if not _is_simple_scenario_id(scenario_id):
            raise ValueError(f"scenario id escapes the store: {scenario_id!r}")
        base = (self.root / "scenarios").resolve()
        path = (base / f"{scenario_id}.json").resolve()
        if path.parent != base:
            raise ValueError(f"scenario id escapes the store: {scenario_id!r}")
        return Scenario.from_dict(read_json(path))

    def list_scenarios(self) -> list[Scenario]:
        d = self.root / "scenarios"
        if not d.exists():
            return []
        return [Scenario.from_dict(read_json(p)) for p in sorted(d.glob("*.json"))]

    # -- evidence ---------------------------------------------------------

    def save_step_artifact(self, run_id: str, step_index: int, suffix: str, content: str | bytes) -> str:
        """Persist one piece of step evidence; returns a store-relative ref."""
        d = self.run_dir(run_id) / "steps"
        d.mkdir(parents=True, exist_ok=True)
        name = f"{step_index:04d}.{suffix}"
        p = d / name
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
        _restrict(p, 0o600)
        return f"{run_id}/steps/{name}"

    def artifact_path(self, ref: str) -> Path:
        """Resolve a store-relative ref, refusing anything that escapes the root.

        The trace is written by the harness, but a store can be shared or
        copied; a tampered ``run.json`` must not turn a report into a file-read.
        Refs are relative, may use either separator, and may not climb out.
        """
        normalised = str(ref).replace("\\", "/")
        if (
            not normalised
            or normalised.startswith("/")
            or normalised.startswith("~")
            or Path(normalised).is_absolute()
            or (len(normalised) > 1 and normalised[1] == ":")
            or any(part in ("", ".", "..") for part in normalised.split("/"))
        ):
            raise ValueError(f"artifact ref escapes the store: {ref!r}")
        root = self.root.resolve()
        try:
            target = (root / normalised).resolve()
        except OSError as exc:
            raise ValueError(f"artifact ref cannot be resolved: {ref!r}") from exc
        if target != root and root not in target.parents:
            raise ValueError(f"artifact ref escapes the store: {ref!r}")
        return target

    def read_artifact(self, ref: str, default: str = "") -> str:
        try:
            p = self.artifact_path(ref)
        except ValueError:
            return default
        if not p.exists():
            return default
        try:
            return p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return default

    def save_video(self, run_id: str, data: bytes) -> str:
        d = self.run_dir(run_id) / "video"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{run_id}.webm"
        p.write_bytes(data)
        _restrict(p, 0o600)
        return f"{run_id}/video/{run_id}.webm"

    # -- labels -----------------------------------------------------------

    def save_label(self, label: Label) -> Path:
        path = self.root / "labels.jsonl"
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        import json

        current += json.dumps(label.to_dict()) + "\n"
        path.write_text(current, encoding="utf-8")
        _restrict(path, 0o600)
        return path

    def load_labels(self, tenant_id: str | None = None) -> list[Label]:
        path = self.root / "labels.jsonl"
        if not path.exists():
            return []
        import json

        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            lab = Label.from_dict(json.loads(line))
            if tenant_id and lab.tenant_id != tenant_id:
                continue
            out.append(lab)
        return out

    # -- bundles ----------------------------------------------------------

    def bundles_path(self) -> Path:
        return self.root / "bundles.json"

    def load_bundles(self) -> list[Bundle]:
        """Every bundle, oldest first.

        Read whole rather than indexed: there are as many bundles as somebody
        has made by hand, which is tens rather than thousands, and an index here
        would be a second thing to keep in step with the file for no gain.
        """
        path = self.bundles_path()
        if not path.exists():
            return []
        try:
            raw = read_json(path)
        except (ValueError, OSError):
            # A hand-edited or truncated file is not a reason to fail to open
            # the tool. The bundles are a convenience; the traces are the work.
            return []
        rows = raw if isinstance(raw, list) else raw.get("bundles", [])
        return [Bundle.from_dict(b) for b in rows if isinstance(b, dict)]

    def save_bundle(self, bundle: Bundle) -> Path:
        """Write one bundle, replacing any bundle with the same id.

        Under the run-index lock, which is the store's only lock: a bundle is
        written because a page was submitted, and the same page may be writing a
        run's index entry at the same moment.
        """
        with self._index_lock:
            bundles = [b for b in self.load_bundles() if b.id != bundle.id]
            bundles.append(bundle)
            write_json(self.bundles_path(), [b.to_dict() for b in bundles])
        return self.bundles_path()

    def delete_bundle(self, bundle_id: str) -> bool:
        with self._index_lock:
            bundles = self.load_bundles()
            kept = [b for b in bundles if b.id != bundle_id]
            if len(kept) == len(bundles):
                return False
            write_json(self.bundles_path(), [b.to_dict() for b in kept])
        return True

    # -- history ----------------------------------------------------------

    def _index_path(self) -> Path:
        return self.root / "index.json"

    def history(self) -> list[dict[str, Any]]:
        p = self._index_path()
        if not p.exists():
            return []
        return read_json(p)

    def _index_run(self, run: Run) -> None:
        entry = {
            "run_id": run.id,
            "scenario_id": run.scenario_id,
            "agent_model": run.agent_model,
            "started_at": run.started_at,
            "outcome": run.outcome.value,
            "failure_class": run.failure_class.value if run.failure_class else None,
            "steps": run.step_count,
            "wall_clock": round(run.wall_clock, 3),
        }
        # Held across the whole read, append and write. Two runs finishing at
        # once would otherwise each read the index before the other wrote it,
        # and one of the two would vanish from the list while its trace sat on
        # disk — a run that happened and cannot be seen.
        with self._index_lock:
            hist = [h for h in self.history() if h.get("run_id") != run.id]
            hist.append(entry)
            write_json(self._index_path(), hist)


def default_store(base: str | Path | None = None) -> TraceStore:
    root = Path(base) if base else Path.cwd() / "runs"
    return TraceStore(root)
