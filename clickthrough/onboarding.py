"""Whether this person has been shown the way in yet. §2.10.

One fact, kept in one file beside the credentials: has the guided first run been
finished or dismissed. It is deliberately not stored in the trace store, because
it is about the person and not about their runs — pointing the tool at a
different store, which is a normal thing to do, must not show the welcome again.

The flow is offered rather than enforced. A route that refuses to serve anything
until three steps are done would be a worse product than one that lets somebody
find their own way, so every step is a link into the real page that does the
work and the whole thing can be dismissed in one press.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .credentials import home

FILE_NAME = "onboarding.json"


def state_path(override: str | os.PathLike[str] | None = None) -> Path:
    base = Path(override).expanduser() if override else home()
    return base / FILE_NAME


def state(override: str | os.PathLike[str] | None = None) -> dict:
    """What is recorded, or nothing. A missing file is not an error."""
    path = state_path(override)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # An unreadable file means "show it", which is the safe direction: the
        # worst outcome is one screen somebody has already seen.
        return {}
    return raw if isinstance(raw, dict) else {}


def is_done(override: str | os.PathLike[str] | None = None) -> bool:
    return bool(state(override).get("completed_at"))


def mark_done(stamp: str, *, override: str | os.PathLike[str] | None = None) -> Path:
    """Record that the flow has been seen, whether finished or dismissed."""
    path = state_path(override)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"completed_at": stamp}, indent=2) + "\n", encoding="utf-8"
    )
    return path


def reset(override: str | os.PathLike[str] | None = None) -> bool:
    """Make the flow appear again. Returns whether there was anything to clear."""
    path = state_path(override)
    if not path.exists():
        return False
    path.unlink()
    return True
