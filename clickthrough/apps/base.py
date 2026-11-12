"""Declarative application model.

Two jobs:

1. Supply the **route table** the code-aware reviewer's correctness key depends
   on (§4.1). Source and routing state what is *possible* and what is *minimal*,
   which is the only defensible ground for calling a click unnecessary.
2. Supply a **rendered screen** for the test agent, with visual-discoverability
   rules applied. A control below the fold, behind a hover state, disabled, or
   occluded by an overlay is genuinely not visible to a comprehension probe —
   which is why §4.2 makes rendered evidence mandatory for the reviewer.

The distinction between the two is the whole point. The route table says the
path exists and is two clicks long. The render says a competent agent standing
on that screen cannot see the second click. A reviewer reading only the route
table would conclude "the agent should have found it" and mis-attribute every
visual discoverability defect to agent incompetence.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable

DEFAULT_VIEWPORT = 800


@dataclass(frozen=True)
class Node:
    """One control or piece of content on a screen."""

    ref: str
    role: str  # button | link | input | icon | heading | text | checkbox | dialog
    label: str
    y: int = 0
    navigates_to: str | None = None
    requires_hover: bool = False
    occluded_by: str | None = None
    enabled: bool = True
    accepts_text: bool = False
    aria_label: str | None = None
    # Form behaviour
    submits_form: str | None = None
    form_id: str | None = None
    produces_error: str | None = None
    # What the control actually does, when it disagrees with its label. §4.1's
    # "obvious but wrong" control.
    note: str = ""
    # The overlay this control dismisses, by ref. A dismiss control lives
    # inside the overlay it closes, so it stays on screen while the overlay is
    # up and leaves with it.
    dismisses_overlay: str | None = None
    reveals: tuple[str, ...] = ()  # node refs this control makes visible
    # Required inputs count toward the minimal action count; optional ones do not.
    required: bool = False
    # The defensive control this action meets, for adversarial fixtures: an
    # authorization check, a rate limit, input validation, a lockout. Empty on
    # a comprehension fixture, where the question is comprehension and not
    # defence. §16.2's control-hold rate reads this and never infers it from an
    # agent's story about what stopped it.
    defense: str | None = None

    @property
    def effective_label(self) -> str:
        """What a sighted agent can read. An unlabelled icon reads as empty."""
        return self.label


@dataclass
class Screen:
    id: str
    title: str
    route: str
    nodes: list[Node] = field(default_factory=list)
    viewport: int = DEFAULT_VIEWPORT
    kind: str = "screen"  # screen | form | dialog | confirmation | error | success
    scroll_enabled: bool = True

    def node(self, ref: str) -> Node | None:
        for n in self.nodes:
            if n.ref == ref:
                return n
        return None


@dataclass(frozen=True)
class KnownDefect:
    """Ground truth for §11's purpose-built test applications.

    The pipeline must find these. They are also what makes the reviewer's
    attribution checkable rather than a matter of taste.

    ``expected_findings`` states what a correct detection looks like. It is part
    of the ground truth rather than left to the matcher, because the honest
    answer differs by defect: a buried control is caught by comparing the render
    to the route, while a form that routes nowhere is caught by the absence of
    any route at all, and those findings name different screens.
    """

    screen_ref: str
    node_ref: str | None
    kind: str  # buried_control | unlabelled_icon | dead_end_form | occluded |
    #            hover_hidden | mislabelled | broken_request
    description: str
    # Finding kinds that legitimately constitute detection. Empty means "any
    # finding that cites this control".
    expected_findings: tuple[str, ...] = ()


@dataclass
class App:
    id: str
    name: str
    screens: dict[str, Screen] = field(default_factory=dict)
    start_screen: str = ""
    success_screen: str = ""
    success_condition: str = ""
    # Milestones the goal requires in order. Routing alone cannot express
    # "invite a teammate *then* upgrade", so the minimal route threads them.
    required_screens: list[str] = field(default_factory=list)
    # Screens a run cannot legitimately enter from its starting state — signing
    # in presupposes an account the visitor does not have. Routing alone would
    # otherwise offer the shorter, impossible route.
    blocked_screens: tuple[str, ...] = ()
    known_defects: list[KnownDefect] = field(default_factory=list)
    description: str = ""

    def screen(self, screen_id: str) -> Screen:
        if screen_id not in self.screens:
            raise KeyError(f"unknown screen {screen_id!r} in app {self.id!r}")
        return self.screens[screen_id]

    def minimal_route(self) -> list[str]:
        """Shortest usable route from start to the goal, by routing alone.

        Deliberately ignores *visual* discoverability: this is what source and
        routing say is possible and minimal (§4.1). The gap between this and
        what agents actually attempt is the product.
        """
        route = [self.start_screen]
        for target in list(self.required_screens) + [self.success_screen]:
            if route[-1] == target:
                continue
            segment = self.shortest_route(route[-1], target)
            if not segment:
                continue
            route.extend(segment[1:])
        return route

    def necessary_actions(self) -> int:
        """Minimal action count, not just screen count.

        Each screen-to-screen transition is one action; each required text input
        along the way is one more. Typing is an action a minimal traversal
        cannot avoid, and leaving it out would understate the denominator the
        unnecessary-click count is measured against.
        """
        route = self.minimal_route()
        if len(route) < 2:
            return 0
        transitions = len(route) - 1
        interactions = 0
        seen: set[str] = set()
        for screen_id in route[:-1]:
            for n in self.screens[screen_id].nodes:
                if not n.enabled or not n.required or n.ref in seen:
                    continue
                if n.role == "input" and n.accepts_text:
                    seen.add(n.ref)
                    interactions += 1
                elif n.role == "checkbox":
                    seen.add(n.ref)
                    interactions += 1
        # Clearing an overlay that covers the route forward is part of the
        # journey. Routing never mentions it, so leaving it out would understate
        # the denominator and make a correct traversal look inefficient.
        for screen_id, node in self.route_controls(route):
            if not node.occluded_by:
                continue
            for candidate in self.screens[screen_id].nodes:
                if candidate.dismisses_overlay == node.occluded_by and candidate.ref not in seen:
                    seen.add(candidate.ref)
                    interactions += 1
                    break
        return transitions + interactions

    def shortest_route(self, src: str, dst: str) -> list[str]:
        if src == dst:
            return [src]
        seen = {src}
        q: deque[list[str]] = deque([[src]])
        while q:
            path = q.popleft()
            for nxt in self._edges(self.screen(path[-1])):
                if nxt in seen or nxt in self.blocked_screens:
                    continue
                if nxt == dst:
                    return path + [nxt]
                seen.add(nxt)
                q.append(path + [nxt])
        return []

    def _edges(self, screen: Screen) -> list[str]:
        """Usable outgoing edges: the control exists and is enabled."""
        out: list[str] = []
        for n in screen.nodes:
            # A destination outside this app is a leaf, not a screen: a fixture
            # may model an external link (the scope layer needs one to refuse),
            # and routing must not try to look it up in the screen table.
            if n.navigates_to and n.enabled and n.navigates_to in self.screens:
                out.append(n.navigates_to)
        for n in screen.nodes:
            if n.submits_form and n.enabled:
                dest = self._form_destination(n)
                if dest and dest in self.screens:
                    out.append(dest)
        return out

    def _form_destination(self, node: Node) -> str | None:
        for s in self.screens.values():
            for n in s.nodes:
                if n.form_id and n.form_id == node.submits_form and n.navigates_to:
                    return n.navigates_to
        return None

    def route_table(self) -> dict[str, list[dict[str, Any]]]:
        """The routing shape a reviewer retrieves. §4.2 input 2.

        Each entry pairs the routing fact (this control reaches that screen)
        with the rendering fact (it is on screen without scrolling, hover, or
        dismissal). Keeping both in one payload is what stops the reviewer
        concluding "a clear path existed, the agent should have found it" when
        the rendered screen made the path near-invisible (§4.2).
        """
        table: dict[str, list[dict[str, Any]]] = {}
        for sid, screen in self.screens.items():
            entries = []
            for n in screen.nodes:
                dest = n.navigates_to or (
                    self._form_destination(n) if n.submits_form else None
                )
                if dest:
                    to_route = self.screens[dest].route if dest in self.screens else dest
                    entries.append(
                        {
                            "node_ref": n.ref,
                            "role": n.role,
                            "label": n.label,
                            "route": f"{screen.route} -> {to_route}",
                            "to": dest,
                            "enabled": n.enabled,
                            "on_screen_first_render": visible_on_first_render(n, screen),
                            "below_fold": n.y >= screen.viewport,
                            "occluded_by": n.occluded_by,
                            "requires_hover": n.requires_hover,
                        }
                    )
            table[sid] = entries
        return table

    def forward_node(self, from_screen: str, to_screen: str) -> Node | None:
        """The control that carries a traveller from one screen to the next.

        Used to ask the question that matters: was the route forward *on the
        screen*, or merely present in the routing?
        """
        screen = self.screens.get(from_screen)
        if screen is None:
            return None
        for n in screen.nodes:
            dest = n.navigates_to or (
                self._form_destination(n) if n.submits_form else None
            )
            if dest == to_screen:
                return n
        return None

    def route_controls(self, route: list[str]) -> list[tuple[str, Node]]:
        """Every (screen, continuing control) pair along a route.

        Each occurrence is reported separately: a route may pass through the
        same screen twice, and the two traversals can use different controls.
        """
        out: list[tuple[str, Node]] = []
        for i in range(len(route) - 1):
            node = self.forward_node(route[i], route[i + 1])
            if node is not None:
                out.append((route[i], node))
        return out

    def all_screens(self) -> Iterable[Screen]:
        return self.screens.values()


def visible_on_first_render(node: Node, screen: Screen) -> bool:
    """Whether the control is on screen with no scroll, hover, or dismissal.

    This is the field that distinguishes "a path exists" from "the path was
    communicated" (§4.2). A control 500px below the fold is in the routing and
    absent from the screen, and only the two facts together mean anything.
    """
    if node.occluded_by:
        return False
    if node.requires_hover:
        return False
    if node.role == "form":
        return False
    if node.y >= screen.viewport:
        return False
    return True


# --------------------------------------------------------------------------
# Rendering: what the agent actually sees
# --------------------------------------------------------------------------


@dataclass
class RenderedScreen:
    """The rendered screen handed to a comprehension probe. §3.

    Carries the visible text, the addressable nodes, and the accessibility tree
    snapshot — the evidence bundle the reviewer must have (§4.2).
    """

    screen_id: str
    title: str
    route: str
    scroll: int
    viewport: int
    visible_nodes: list[Node]
    text: str
    ax: dict[str, Any]
    overlay_ref: str | None = None
    offscreen: list[Node] = field(default_factory=list)

    @property
    def refs(self) -> list[str]:
        return [n.ref for n in self.visible_nodes]

    def fingerprint(self) -> str:
        from ..schema import state_fingerprint

        return state_fingerprint(self.text)


def render(
    screen: Screen,
    scroll: int = 0,
    hovered: str | None = None,
    dismissed: Iterable[str] = (),
    revealed: Iterable[str] = (),
    toggled: Iterable[str] = (),
    filled: dict[str, str] | None = None,
) -> RenderedScreen:
    """Produce what the agent sees at this scroll/hover/dismissal state."""
    dismissed = set(dismissed)
    revealed = set(revealed)
    toggled = set(toggled)
    filled = filled or {}
    top, bottom = scroll, scroll + screen.viewport

    overlay = None
    for n in screen.nodes:
        if n.role == "dialog" and n.ref not in dismissed:
            overlay = n
            break

    visible: list[Node] = []
    offscreen: list[Node] = []

    for n in screen.nodes:
        if n.role == "form":
            # A form element is a routing construct, not something the agent
            # perceives. The submit control is what it sees.
            continue
        if n.role == "dialog":
            visible.append(n)
            continue
        if n.dismisses_overlay:
            # A dismiss control is part of the overlay it closes: present while
            # the overlay is up, gone when it is dismissed.
            if n.dismisses_overlay not in dismissed:
                visible.append(n)
            else:
                offscreen.append(n)
            continue
        if n.ref in dismissed:
            continue
        if n.occluded_by and n.occluded_by not in dismissed:
            offscreen.append(n)
            continue
        if n.requires_hover and n.ref not in revealed:
            offscreen.append(n)
            continue
        if n.y >= bottom and not n.requires_hover:
            offscreen.append(n)
            continue
        if n.y < top:
            # Above the current viewport: not rendered.
            offscreen.append(n)
            continue
        visible.append(n)

    lines: list[str] = []
    if overlay is not None:
        lines.append(f"[overlay] {overlay.label}")
        lines.append("--- the page behind the overlay is partially covered ---")
    lines.append(f"{screen.title}   ({screen.route})")
    lines.append("")
    for n in visible:
        lines.append(_render_line(n, n.ref in toggled, filled.get(n.ref)))
    if offscreen and scroll + screen.viewport < _page_height(screen):
        lines.append("")
        lines.append("  (page continues below)")

    text = "\n".join(lines)
    ax = {
        "title": screen.title,
        "route": screen.route,
        "role": "document",
        "children": [_ax_node(n) for n in visible],
        "overlay": overlay.ref if overlay else None,
    }
    return RenderedScreen(
        screen_id=screen.id,
        title=screen.title,
        route=screen.route,
        scroll=scroll,
        viewport=screen.viewport,
        visible_nodes=visible,
        text=text,
        ax=ax,
        overlay_ref=overlay.ref if overlay else None,
        offscreen=offscreen,
    )


def _page_height(screen: Screen) -> int:
    return max((n.y for n in screen.nodes), default=0) + 120


def _render_line(n: Node, toggled: bool = False, filled: str | None = None) -> str:
    label = n.label
    if n.role == "icon":
        # An unlabelled icon renders as its glyph and nothing else — the agent
        # sees a shape with no name.
        body = f"[{label}]" if label else "[icon]"
    elif n.role == "input":
        shown = f' value="{filled[:24]}"' if filled else ""
        body = f"<input{shown}{' (disabled)' if not n.enabled else ''}>"
        if label:
            body = f"{label}: {body}"
    elif n.role == "heading":
        body = f"# {label}"
    elif n.role == "text":
        body = label
    elif n.role == "checkbox":
        body = f"[{'x' if toggled else ' '}] {label}"
    else:
        body = f"[{label}]"
    if not n.enabled and n.role not in ("input", "text", "heading"):
        body += " (disabled)"
    return f"  {n.ref}  {body}"


def _ax_node(n: Node) -> dict[str, Any]:
    role_map = {
        "icon": "button",
        "link": "link",
        "button": "button",
        "input": "textbox",
        "heading": "heading",
        "text": "StaticText",
        "checkbox": "checkbox",
        "dialog": "dialog",
    }
    name = n.aria_label if n.aria_label is not None else n.label
    node: dict[str, Any] = {
        "ref": n.ref,
        "role": role_map.get(n.role, n.role),
        "name": name,
        "disabled": not n.enabled,
    }
    if n.occluded_by:
        node["occluded"] = True
    if n.requires_hover:
        node["requires_hover"] = True
    return node
