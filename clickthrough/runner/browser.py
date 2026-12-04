"""Browser session interface. Design §2.3.

One containerised Chromium per run, driven by Playwright, in the intended
deployment. This module defines the seam so the runner loop is written once and
the substrate is swappable: a simulated page model for the defect suite, a real
Chromium for a pilot.

Containerised browsers are the choice, not virtual machines: they give video,
trace, DOM, and network at a fraction of VM cost and cold-start time. VMs are
warranted only for desktop applications, which are out of scope for v1.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ..apps.base import RenderedScreen


@dataclass
class ActionResult:
    """What one interaction produced. Feeds the Step's state delta."""

    ok: bool = True
    error: str | None = None
    navigated: bool = False
    hit_target_missed: bool = False
    # Set when the safety guard declined to take the action. Distinct from an
    # application error and from an agent error: this is the harness refusing,
    # and counting it as either would report our own guard as the interface
    # failing (§2.2, `safety.py`).
    refused: str = ""
    # The defensive control that stopped this action, when the application
    # named one (401/403/429, a validation error, a lockout). Empty when
    # nothing stopped it. §16.2's control-hold rate is built on this.
    control: str = ""
    added: int = 0
    removed: int = 0
    changed: int = 0
    changed_nodes: tuple[str, ...] = ()
    url_changed: bool = False
    console_events: list[dict] = field(default_factory=list)
    network_events: list[dict] = field(default_factory=list)


@runtime_checkable
class BrowserSession(Protocol):
    """The substrate the runner drives."""

    def start(self, url: str = "") -> None: ...

    def close(self) -> None: ...

    def observe(self) -> RenderedScreen:
        """The current rendered screen, as the agent perceives it."""

    def click(
        self, node_ref: str, *, button: str = "left", clicks: int = 1
    ) -> ActionResult: ...

    def click_point(
        self, x: int, y: int, *, button: str = "left", clicks: int = 1
    ) -> ActionResult:
        """Click at a viewport coordinate. §2.3.

        The action a real computer-use probe produces, and the only one
        available when the application under test is somebody else's: an
        arbitrary app has no element names to address, and requiring them would
        mean requiring the customer to prepare their code for us. A substrate
        that can only click by ref should still answer this, resolving the
        point as best it can, rather than refuse — a probe that cannot act
        cannot be measured.

        ``button`` and ``clicks`` carry right-click and double-click; both land
        on the same control as a plain click and none of the safeguards change.
        """

    def hover(self, node_ref: str) -> ActionResult: ...

    def hover_point(self, x: int, y: int) -> ActionResult:
        """Move the pointer over a coordinate without pressing a button.

        Some controls are painted only while hovered; a probe that cannot hover
        cannot discover them, and that failure is a fact about the interface.
        """

    def drag_point(
        self, start_x: int, start_y: int, end_x: int, end_y: int
    ) -> ActionResult:
        """Press at one coordinate, move to another, and release.

        Sliders, sortable lists, canvas tools, and map panning are reachable no
        other way. The safety guard reads the control under both ends, because
        a drag can drop something somewhere consequential.
        """

    def press(self, keys: str) -> ActionResult:
        """Press a key or chord, such as Enter, Tab, Escape, or Control+z."""

    def type_text(self, node_ref: str, text: str) -> ActionResult: ...

    def type_keys(self, text: str) -> ActionResult:
        """Type into whatever currently has focus. §2.3.

        The companion to a coordinate click, and for the same reason: a probe
        that clicked a field by address has no name for the field to type into.
        """

    def scroll(self, delta: int) -> ActionResult: ...

    def go_back(self) -> ActionResult: ...

    def screenshot(self, name: str) -> str | None:
        """Persist a screenshot; returns a store-relative ref, or None."""

    def video_bytes(self) -> bytes | None:
        """The local capture, offset-indexed against the trace. Optional."""

    def current_url(self) -> str: ...
