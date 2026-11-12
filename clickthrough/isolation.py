"""Where the browser runs, stated rather than assumed. Design §2.3.

The intended deployment puts each run's Chromium in a container: video, trace,
DOM, and network at a fraction of a VM's cost, with the application's data and
the run's network held away from the operator's machine. The desktop
application in this repository runs the browser as a local process, because it
is a single-user tool on one person's computer and there is no container to put
it in.

That difference is not a detail to bury. A run against somebody's production
application should be able to say which of the two it was, and a machine that
was told to require isolation should refuse rather than quietly proceed
un-isolated. This module is the check; it does not pretend to be the container.

``CLICKTHROUGH_CONTAINER`` may name a runtime explicitly (``docker``,
``podman``, or an absolute path). Without it, the two common runtimes are
looked up on PATH.
"""

from __future__ import annotations

import os
import shutil

ENV_RUNTIME = "CLICKTHROUGH_CONTAINER"

HOST = "host"
CONTAINER = "container"

CANDIDATES = ("docker", "podman")


def runtime() -> str | None:
    """The container runtime this machine can reach, or None."""
    named = os.environ.get(ENV_RUNTIME, "").strip()
    if named:
        found = shutil.which(named) or (named if os.path.isfile(named) else None)
        return found
    for candidate in CANDIDATES:
        found = shutil.which(candidate)
        if found:
            return found
    return None


def available() -> bool:
    return runtime() is not None


def describe() -> str:
    """One sentence a settings page or a run banner may print."""
    found = runtime()
    if found:
        return (
            f"a container runtime is available ({found}); this build still runs "
            "the browser as a local process, so a run is not isolated by it"
        )
    return (
        "the browser runs as a local process: no container runtime was found. "
        "That is the desktop application's mode, and it is not isolation"
    )


def refusal() -> str | None:
    """Why a run that requires isolation cannot start here, or None."""
    if available():
        return (
            "a container runtime exists, but this build does not yet launch the "
            "browser inside it; --require-isolation cannot be honoured"
        )
    return (
        "isolation was required but no container runtime was found. Install "
        "docker or podman, or set CLICKTHROUGH_CONTAINER to one, and run again. "
        "Nothing was started."
    )
