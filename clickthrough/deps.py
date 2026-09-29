"""Optional extras and where they live. Design §12.

The package is stdlib-only by choice: it runs anywhere with no install, and the
deterministic spine is verifiable without a network. Two capabilities are worth
an install if you want them — a real browser and a real model — and both are
optional, lazily imported, and reported as absent rather than crashed on.

The one thing worth doing properly here is the *message*. An extra is installed
per interpreter, so a `.venv` beside the project can have it while the `python`
on PATH does not, and the failure then reads like a missing dependency when the
real answer is "you are running the wrong interpreter". Naming the local one
turns a confusing error into a one-line fix.
"""

from __future__ import annotations

from pathlib import Path


def local_interpreter() -> str | None:
    """A project-local interpreter, if there is one.

    Reported rather than used: the caller is a library and must not silently
    re-exec onto another interpreter.
    """
    candidate = Path(__file__).resolve().parent.parent / ".venv"
    for name in ("Scripts/python.exe", "bin/python"):
        if (candidate / name).exists():
            return str(candidate / name)
    return None


def missing_extra(extra: str, install: str) -> str:
    """The message for an optional extra that is not installed."""
    local = local_interpreter()
    where = f" (a working one is at {local})" if local else ""
    return f"{extra} needs an optional extra: {install}{where}"
