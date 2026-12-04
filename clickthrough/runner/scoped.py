"""A browser session that cannot act outside its declared scope. §16.1.

The wrapper is deliberate rather than a flag inside each substrate. Scope is a
property of *this run*, not of Chromium or of the page model; putting the check
in one place means a new substrate cannot forget it, and means the same refusal
vocabulary reaches the trace whichever engine produced the screen.

Every method that can change the application routes through
:class:`clickthrough.scope.ScopeGuard` before it delegates. A refused action
returns the same ``ActionResult`` shape as the safety guard's refusals, so the
runner and analyzer need no adversarial special case: the harness declined, the
application did not fail (§2.2).
"""

from __future__ import annotations

from typing import Any

from ..scope import ScopeGuard, ScopeViolation, control_from_events
from ..schema import ScopeDecision
from .browser import ActionResult, BrowserSession


class ScopedBrowser:
    """Enforces one scope around any ``BrowserSession``.

    Delegation is used for everything that cannot act — observation, evidence,
    lifecycle — so a substrate keeps its own behaviour and only the six action
    methods are mediated.
    """

    def __init__(self, inner: BrowserSession, guard: ScopeGuard) -> None:
        self.inner = inner
        self.guard = guard
        guard.validate()

    # -- lifecycle --------------------------------------------------------

    def start(self, url: str = "") -> None:
        allowed, reason = self.guard.check("navigate", destination=url)
        if allowed is ScopeDecision.BLOCKED:
            # Before the browser is on the page there is nothing to record a
            # refusal against, and an attack run pointed at the wrong host is a
            # configuration fault rather than a finding.
            raise ScopeViolation(reason)
        # Starting is not an action the agent chose, so it does not consume the
        # rate budget. Counting it would make a limit of N mean N-1 clicks.
        self.inner.start(url)
        self._check_landing()

    def close(self) -> None:
        self.inner.close()

    # -- actions ----------------------------------------------------------

    def click(
        self, node_ref: str, *, button: str = "left", clicks: int = 1
    ) -> ActionResult:
        label = self._label_of(node_ref)
        destination = self._destination_of(node_ref)
        blocked = self._refuse("click", label=label, destination=destination)
        if blocked is not None:
            return blocked
        result = self.inner.click(node_ref, button=button, clicks=clicks)
        self._after(result)
        return result

    def click_point(
        self, x: int, y: int, *, button: str = "left", clicks: int = 1
    ) -> ActionResult:
        label = self._label_at(x, y)
        destination = self._destination_at(x, y)
        blocked = self._refuse("click", label=label, destination=destination)
        if blocked is not None:
            return blocked
        result = self.inner.click_point(x, y, button=button, clicks=clicks)
        self._after(result)
        return result

    def hover(self, node_ref: str) -> ActionResult:
        # Hovering consumes no rate budget: it changes nothing on the server,
        # and charging a limiter for looking would let a page's length decide
        # when an attack stopped.
        blocked = self._refuse(
            "hover", label=self._label_of(node_ref), count=False
        )
        if blocked is not None:
            return blocked
        result = self.inner.hover(node_ref)
        self._after(result)
        return result

    def hover_point(self, x: int, y: int) -> ActionResult:
        blocked = self._refuse("hover", label=self._label_at(x, y), count=False)
        if blocked is not None:
            return blocked
        result = self.inner.hover_point(x, y)
        self._after(result)
        return result

    def drag_point(
        self, start_x: int, start_y: int, end_x: int, end_y: int
    ) -> ActionResult:
        # Both ends are judged: a drag can pick something up on a harmless
        # control and drop it on a destructive one.
        labels = " ".join(
            part
            for part in (
                self._label_at(start_x, start_y),
                self._label_at(end_x, end_y),
            )
            if part
        )
        blocked = self._refuse("drag", label=labels)
        if blocked is not None:
            return blocked
        result = self.inner.drag_point(start_x, start_y, end_x, end_y)
        self._after(result)
        return result

    def press(self, keys: str) -> ActionResult:
        # A key chord can submit a form or confirm a dialog, so it is
        # consequential and counted like a click.
        blocked = self._refuse("press")
        if blocked is not None:
            return blocked
        result = self.inner.press(keys)
        self._after(result)
        return result

    def type_text(self, node_ref: str, text: str) -> ActionResult:
        blocked = self._refuse("type", label=self._label_of(node_ref))
        if blocked is not None:
            return blocked
        result = self.inner.type_text(node_ref, text)
        self._after(result)
        return result

    def type_keys(self, text: str) -> ActionResult:
        blocked = self._refuse("type")
        if blocked is not None:
            return blocked
        result = self.inner.type_keys(text)
        self._after(result)
        return result

    def scroll(self, delta: int) -> ActionResult:
        result = self.inner.scroll(delta)
        self._after(result)
        return result

    def go_back(self) -> ActionResult:
        result = self.inner.go_back()
        self._after(result)
        return result

    # -- observation and evidence ----------------------------------------

    def observe(self):
        return self.inner.observe()

    def current_url(self) -> str:
        return self.inner.current_url()

    def screenshot(self, name: str):
        return self.inner.screenshot(name)

    def video_bytes(self):
        return self.inner.video_bytes()

    def __getattr__(self, name: str) -> Any:
        # Everything else — begin_run, capture_report, elapsed_seconds, the
        # optional evidence hooks — belongs to the substrate. Delegating by
        # attribute rather than re-declaring each one keeps this wrapper from
        # becoming a second, subtly stale copy of the browser protocol.
        if name in {"inner", "guard"}:
            raise AttributeError(name)
        return getattr(self.inner, name)

    @property
    def substrate(self) -> str:
        return getattr(self.inner, "substrate", type(self.inner).__name__)

    @property
    def provides_pixels(self) -> bool:
        return bool(getattr(self.inner, "provides_pixels", False))

    @property
    def safety(self):
        return getattr(self.inner, "safety", None)

    # -- scope bookkeeping -----------------------------------------------

    def last_scope(self) -> dict[str, str] | None:
        return getattr(self.inner, "last_scope", lambda: None)()

    def last_control(self) -> str:
        control = getattr(self.inner, "last_control", lambda: "")()
        return control or ""

    def _refuse(
        self,
        kind: str,
        *,
        label: str = "",
        destination: str = "",
        count: bool = True,
    ) -> ActionResult | None:
        decision, reason = self.guard.check(kind, label=label, destination=destination)
        if decision is ScopeDecision.BLOCKED:
            self._set_scope(decision, reason)
            return ActionResult(ok=False, refused=reason)
        if count:
            self.guard.record_allowed()
        self._set_scope(decision, "")
        return None

    def _after(self, result: ActionResult) -> None:
        """Record the control a response named, and catch an escaped redirect.

        A click can navigate somewhere the pre-check could not see: the link is
        resolved server-side, or the application redirects after the request.
        The landing URL is checked here, which is the earliest point at which
        the destination exists. It cannot undo the request; the report says a
        violation occurred rather than pretending the scope held.
        """
        control = result.control or control_from_events(result.network_events)
        setter = getattr(self.inner, "set_last_control", None)
        if callable(setter):
            setter(control)
        self._check_landing()

    def _check_landing(self) -> None:
        try:
            url = self.inner.current_url()
        except Exception:  # noqa: BLE001 — a substrate without an address
            return
        if url and not self.guard.scope.allows_host(url):
            self._set_scope(
                ScopeDecision.BLOCKED,
                f"the application redirected to {url!r}, outside the allowed hosts",
            )

    def _set_scope(self, decision: ScopeDecision, reason: str) -> None:
        setter = getattr(self.inner, "set_last_scope", None)
        if callable(setter):
            setter(decision.value, reason)

    # -- optional destination/label hooks --------------------------------

    def _destination_of(self, node_ref: str) -> str:
        reader = getattr(self.inner, "destination_of", None)
        if not callable(reader):
            return ""
        try:
            return str(reader(node_ref) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _label_of(self, node_ref: str) -> str:
        reader = getattr(self.inner, "label_of", None)
        if not callable(reader):
            return ""
        try:
            return str(reader(node_ref) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _destination_at(self, x: int, y: int) -> str:
        reader = getattr(self.inner, "destination_at", None)
        if not callable(reader):
            return ""
        try:
            return str(reader(x, y) or "")
        except Exception:  # noqa: BLE001
            return ""

    def _label_at(self, x: int, y: int) -> str:
        reader = getattr(self.inner, "label_at", None)
        if not callable(reader):
            return ""
        try:
            return str(reader(x, y) or "")
        except Exception:  # noqa: BLE001
            return ""
