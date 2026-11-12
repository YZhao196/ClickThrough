"""Every purpose-built application the tool knows, by id.

Two suites, kept separate in the modules that own them because they are
different measurements: the comprehension defect suite is the regression harness
for §11, and the adversarial twins are the positive/negative control for §16.
The report server needs one lookup across both, which is what this is.
"""

from __future__ import annotations

from .adversarial_suite import hardened_portal, vulnerable_portal
from .base import App
from .defect_suite import APPS as DEFECT_APPS

ADVERSARIAL_APPS = {
    "vulnerable_portal": vulnerable_portal,
    "hardened_portal": hardened_portal,
}

ALL_APPS = {**DEFECT_APPS, **ADVERSARIAL_APPS}


def get_app(app_id: str) -> App:
    if app_id not in ALL_APPS:
        raise KeyError(f"unknown app {app_id!r}; known: {sorted(ALL_APPS)}")
    return ALL_APPS[app_id]()
