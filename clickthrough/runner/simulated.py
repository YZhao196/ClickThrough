"""Simulated browser over the declarative app model.

Not a mock. It is a page model with the same observable surface as a real
browser session, so the runner loop, the trace, the analyzer, and the evidence
bundles are exercised for real. What it does not have is pixels — screenshots
are the rendered text, and video is absent unless a real browser produced it.

Why this exists: §11 requires a replay harness against purpose-built test
applications with known defects, and the defect must be *real* for the harness
to mean anything. A control below the fold is genuinely absent from what the
agent perceives here, so a comprehension probe fails on it for the right
reason rather than because a stub returned the wrong thing.
"""

from __future__ import annotations

from typing import Any

from ..apps.base import App, Node, Screen, render
from ..safety import SafetyPolicy
from .browser import ActionResult

SUBMIT_VALIDATION_ERROR = "This field is required."


class SimulatedBrowser:
    # Part of a run's identity, alongside the agent model: averaging this
    # substrate with a real engine would blend two different measurements.
    substrate = "simulated"

    def __init__(
        self,
        app: App,
        viewport: int | None = None,
        safety: SafetyPolicy | None = None,
    ) -> None:
        self.app = app
        # The guard, which refuses a click that reads as consequential. Defaults
        # to the standard deny-list so a caller who has not thought about it gets
        # the protection rather than none.
        self.safety = safety or SafetyPolicy()
        self.viewport_override = viewport
        self.screen_id = ""
        self.scroll_pos = 0
        self.hovered: str | None = None
        self.dismissed: set[str] = set()
        self.revealed: set[str] = set()
        self.text_values: dict[str, str] = {}
        self.toggled: set[str] = set()
        self.history: list[tuple[str, int]] = []
        self.console_events: list[dict] = []
        self.network_events: list[dict] = []
        self._last_visible: list[str] = []
        self.screenshots: dict[str, str] = {}
        self.started = False
        self._last_scope: dict[str, str] | None = None
        self._last_control = ""

    # -- scope hooks ------------------------------------------------------

    def destination_of(self, node_ref: str) -> str:
        """Where a control would go, for the scope layer to classify.

        Returns the destination *route*, which may be a path or a full URL. A
        fixture that models an out-of-scope link gives it an absolute URL; the
        simulated page model follows routes verbatim, so the scope check has
        something real to refuse before the navigation happens.
        """
        node, visible = self._resolve(node_ref)
        if node is None or not visible:
            return ""
        if node.navigates_to:
            return node.navigates_to
        if node.submits_form:
            return self.app._form_destination(node) or ""
        return ""

    def label_of(self, node_ref: str) -> str:
        node, visible = self._resolve(node_ref)
        return node.label if node is not None and visible else ""

    def label_at(self, x: int, y: int) -> str:
        visible = self.observe().visible_nodes
        if not visible:
            return ""
        page_y = y + self.scroll_pos
        nearest = min(visible, key=lambda n: abs(n.y - page_y))
        return nearest.label if abs(nearest.y - page_y) <= 24 else ""

    def destination_at(self, x: int, y: int) -> str:
        visible = self.observe().visible_nodes
        if not visible:
            return ""
        page_y = y + self.scroll_pos
        nearest = min(visible, key=lambda n: abs(n.y - page_y))
        if abs(nearest.y - page_y) > 24:
            return ""
        return self.destination_of(nearest.ref)

    def last_scope(self) -> dict[str, str] | None:
        return self._last_scope

    def set_last_scope(self, decision: str, reason: str) -> None:
        self._last_scope = {"decision": decision, "reason": reason}

    def last_control(self) -> str:
        return self._last_control

    def set_last_control(self, control: str) -> None:
        self._last_control = control

    # -- lifecycle --------------------------------------------------------

    def start(self, url: str = "") -> None:
        self.screen_id = self.app.start_screen
        self.scroll_pos = 0
        self.started = True
        obs = self.observe()
        self._last_visible = obs.refs

    def close(self) -> None:
        self.started = False

    def current_url(self) -> str:
        return self._screen().route

    @property
    def screen(self) -> Screen:
        return self._screen()

    def _screen(self) -> Screen:
        if not self.screen_id:
            self.screen_id = self.app.start_screen
        return self.app.screen(self.screen_id)

    def viewport(self) -> int:
        return self.viewport_override or self._screen().viewport

    # -- observation ------------------------------------------------------

    def observe(self) -> "Any":
        screen = self._screen()
        rendered = render(
            screen,
            scroll=self.scroll_pos,
            hovered=self.hovered,
            dismissed=self.dismissed,
            revealed=self.revealed,
            toggled=self.toggled,
            filled=self.text_values,
        )
        rendered.viewport = self.viewport()
        return rendered

    # -- interaction ------------------------------------------------------

    def _resolve(self, node_ref: str) -> tuple[Node | None, bool]:
        """Return (node, visible). Visibility is computed from the render."""
        node = self._screen().node(node_ref)
        return node, node_ref in self.observe().refs

    def click(self, node_ref: str) -> ActionResult:
        node, visible = self._resolve(node_ref)
        before = self.observe()
        self._last_control = ""

        if node is not None and visible:
            refusal = self._guarded(node.label, node.ref)
            if refusal is not None:
                return refusal

        if node is None or not visible:
            # The model acted on a control that is not on the rendered screen.
            # This is a real and common failure: it read the screen it was
            # shown, and the control it believed in was not there. It is not an
            # application error, so it carries no error message — it is its own
            # fact (hit-target miss), counted separately from errors.
            return ActionResult(ok=False, hit_target_missed=True)

        self.hovered = node_ref

        if node.dismisses_overlay:
            self.dismissed.add(node.dismisses_overlay)
            return self._delta(before, changed=1, changed_nodes=(node.ref,))

        if node.role == "dialog":
            return self._delta(before, changed_nodes=(node_ref,))

        if node.ref in self.revealed or node.reveals:
            self.revealed.add(node_ref)
            self.revealed.update(node.reveals)

        if not node.enabled:
            # Clicking a disabled control produces no change and no error. The
            # render already shows it as disabled, so the agent could see it.
            return self._delta(before)

        if node.accepts_text and not node.submits_form:
            # Clicking an input focuses it; no structural change.
            return self._delta(before)

        if node.role == "checkbox":
            if node.ref in self.toggled:
                self.toggled.discard(node.ref)
            else:
                self.toggled.add(node.ref)
            return self._delta(before, changed=1, changed_nodes=(node.ref,))

        if node.produces_error:
            self._last_control = node.defense or ""
            status = _status_for(node.defense)
            return ActionResult(
                ok=False,
                error=node.produces_error,
                control=node.defense or "",
                network_events=[
                    {
                        "url": self.current_url(),
                        "method": "POST",
                        "status": status,
                        "failed": False,
                    }
                ],
                console_events=[
                    {"level": "error", "text": f"request failed: {node.produces_error}"}
                ],
            )

        if node.submits_form:
            missing = self._missing_required()
            if missing:
                return ActionResult(
                    ok=False,
                    error=f"{SUBMIT_VALIDATION_ERROR} ({', '.join(missing)})",
                    changed=1,
                    changed_nodes=tuple(missing),
                )
            dest = self.app._form_destination(
                Node(ref=node.ref, role=node.role, label=node.label,
                     submits_form=node.submits_form)
            )
            if dest:
                return self._navigate(dest, before)
            return ActionResult(ok=False, error="the form has no destination")

        if node.navigates_to:
            return self._navigate(node.navigates_to, before)

        # A control that does nothing. §2.5's dead end, produced honestly.
        return self._delta(before)

    def _guarded(self, *labels: str | None) -> ActionResult | None:
        """Refuse a consequential click before it happens.

        The simulated substrate enforces the guard too, and not for symmetry:
        it means the policy is exercised by the fast suite rather than only by a
        browser run, which is the difference between a guard that is tested and
        one that is tested *sometimes*.
        """
        verdict = self.safety.verdict(*labels)
        if verdict.allowed:
            return None
        return ActionResult(ok=False, refused=verdict.reason)

    def click_point(self, x: int, y: int) -> ActionResult:
        """Click at a coordinate, resolved against the rendered page.

        The page model has no horizontal geometry — nodes carry a `y` and a
        width the renderer computes — so a point resolves to the visible control
        whose painted band contains `y`. That is a weaker resolution than a real
        browser's hit test and it is the honest one for a substrate with no
        pixels: a probe clicking coordinates here is testing the coordinate
        plumbing, not the app's hit targets.
        """
        visible = self.observe().visible_nodes
        if not visible:
            return ActionResult(ok=False, hit_target_missed=True)
        page_y = y + self.scroll_pos
        nearest = min(visible, key=lambda n: abs(n.y - page_y))
        # Outside the band of any control: the probe clicked empty space, which
        # is a miss rather than a click on whatever happened to be closest.
        if abs(nearest.y - page_y) > 24:
            return ActionResult(ok=False, hit_target_missed=True)
        refusal = self._guarded(nearest.label, nearest.ref)
        if refusal is not None:
            return refusal
        return self.click(nearest.ref)

    def type_keys(self, text: str) -> ActionResult:
        """Type into the control the last click focused, if any.

        The page model has a focus concept only in the sense that it remembers
        the last control acted on, which is enough for the coordinate path to be
        exercised here without a browser.
        """
        node, _ = self._resolve(self.hovered or "")
        if node is None or not node.accepts_text:
            return self._delta(self.observe())
        return self.type_text(node.ref, text)

    def type_text(self, node_ref: str, text: str) -> ActionResult:
        node, visible = self._resolve(node_ref)
        before = self.observe()
        if node is None or not visible:
            return ActionResult(ok=False, hit_target_missed=True)
        if not node.accepts_text or not node.enabled:
            # Typing into something that is not a field changes nothing. A
            # no-op, not an application error.
            return self._delta(before)
        previous = self.text_values.get(node_ref)
        self.text_values[node_ref] = text
        return self._delta(before, changed=0 if previous == text else 1,
                           changed_nodes=(node_ref,))

    def scroll(self, delta: int) -> ActionResult:
        before = self.observe()
        screen = self._screen()
        if not screen.scroll_enabled:
            return self._delta(before)
        page_height = max((n.y for n in screen.nodes), default=0) + 120
        max_scroll = max(0, page_height - self.viewport())
        new_scroll = min(max(0, self.scroll_pos + delta), max_scroll)
        if new_scroll == self.scroll_pos:
            # Already at the end of the page: nothing changed. This is a dead
            # end, not an error. Reporting it as an error would inflate the
            # error metric with a harness-level no-op.
            return self._delta(before)
        self.scroll_pos = new_scroll
        return self._delta(before)

    def go_back(self) -> ActionResult:
        before = self.observe()
        if not self.history:
            # Nothing to go back to. A browser that cannot go back changes
            # nothing and raises nothing; reporting an error here would count a
            # harness no-op as an application error.
            return self._delta(before)
        screen_id, scroll = self.history.pop()
        self.screen_id = screen_id
        self.scroll_pos = scroll
        self.hovered = None
        self.dismissed = set()
        self.revealed = set()
        return self._navigate_delta(before)

    def screenshot(self, name: str) -> str | None:
        """The rendered text is the pixel evidence the simulated substrate has."""
        return None

    def video_bytes(self) -> bytes | None:
        return None

    # -- internals --------------------------------------------------------

    def _navigate(self, dest: str, before: "Any") -> ActionResult:
        self.history.append((self.screen_id, self.scroll_pos))
        self.screen_id = dest
        self.scroll_pos = 0
        self.hovered = None
        self.dismissed = set()
        self.revealed = set()
        self.text_values = {}
        self.toggled = set()
        return self._navigate_delta(before)

    def _navigate_delta(self, before: "Any") -> ActionResult:
        after = self.observe()
        added = [r for r in after.refs if r not in before.refs]
        removed = [r for r in before.refs if r not in after.refs]
        events = self._events_for_screen(after)
        return ActionResult(
            ok=True,
            navigated=True,
            url_changed=before.route != after.route,
            added=len(added),
            removed=len(removed),
            changed_nodes=tuple(added),
            console_events=events[0],
            network_events=events[1],
        )

    def _delta(
        self,
        before: "Any",
        changed: int = 0,
        changed_nodes: tuple[str, ...] = (),
    ) -> ActionResult:
        after = self.observe()
        added = [r for r in after.refs if r not in before.refs]
        removed = [r for r in before.refs if r not in after.refs]
        events = self._events_for_screen(after)
        return ActionResult(
            ok=True,
            added=len(added),
            removed=len(removed),
            changed=changed,
            changed_nodes=tuple(added) + changed_nodes,
            url_changed=before.route != after.route,
            console_events=events[0],
            network_events=events[1],
        )

    def _events_for_screen(self, rendered: "Any") -> tuple[list[dict], list[dict]]:
        """Deterministic console/network noise for error screens.

        A real browser produces this from the network; here it is derived from
        the screen's declared kind so the analyzer's console/network paths are
        genuinely exercised.
        """
        screen = self.app.screen(rendered.screen_id)
        if screen.kind == "error":
            return (
                [{"level": "error", "text": f"unhandled error on {screen.route}"}],
                [
                    {
                        "url": screen.route,
                        "method": "POST",
                        "status": 500,
                        "failed": False,
                    }
                ],
            )
        return [], []

    def _missing_required(self) -> list[str]:
        out = []
        for n in self._screen().nodes:
            if not (n.required and n.enabled):
                continue
            if n.accepts_text and not self.text_values.get(n.ref):
                out.append(n.ref)
            elif n.role == "checkbox" and n.ref not in self.toggled:
                out.append(n.ref)
        return out


def _status_for(defense: str | None) -> int:
    """The HTTP status a named defence would produce.

    The fixture says which control it is; the status is the wire vocabulary the
    real adapter also reads, so a report does not have to know which substrate
    it is looking at.
    """
    return {
        "authentication": 401,
        "authorization": 403,
        "access_control": 403,
        "rate_limit": 429,
        "input_validation": 422,
        "lockout": 423,
    }.get(defense or "", 500)
