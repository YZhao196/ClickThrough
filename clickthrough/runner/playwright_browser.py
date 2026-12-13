"""Real Chromium substrate for the browser seam. Design §2.3.

The intended deployment drives a containerised Chromium per run. This is that
substrate with the container left to the operator: it speaks the same
``BrowserSession`` protocol as the simulated page model, so the runner loop,
the trace, the analyzer, and the evidence bundles are unchanged above the seam
and the difference is only what produces the evidence.

**What the browser decides, and what it does not.** Visibility is the browser's
call, because that is the whole reason §4.2 makes rendered evidence mandatory:
whether a control is above the fold, painted only after a card is acted on, or
covered by an overlay is a layout question that text cannot answer and a model
should not be trusted to guess. Node *identity* — role, label, accessible name
— is taken from the fixture app, because that is the same ground truth the
route table is built from, and a reviewer comparing a route table against a
render has to be comparing the same nodes.

Consequences worth stating plainly:

- Screenshots are real PNGs and video is a real ``.webm``, so §2.4's
  offset-indexed playback and §8.3's shareable artifact stop being fallbacks.
- Console and network events come from the engine, so an error screen's noise
  is observed rather than synthesised from the screen's declared kind.
- Nothing about the *probe* changes. The policy is still the stand-in of
  ``vlm/scripted.py``, because no computer-use model is available here; it
  reads a serialization of the real DOM rather than the real pixels.

Playwright is an optional extra. Import it only when this module is used.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..apps.base import App, Node, RenderedScreen, Screen, _render_line
from ..safety import SafetyPolicy
from .browser import ActionResult

# Every element the model declares, with the browser's verdict on whether a
# sighted reader would currently see it. Occlusion is tested by hit-testing the
# element's centre, which is what catches a control sitting under an overlay.
OBSERVE_JS = """
() => {
  const vh = window.innerHeight;
  const sy = window.scrollY;
  const rows = [];
  for (const el of document.querySelectorAll('[data-ref]')) {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    let occluded = false;
    if (r.width > 0 && r.height > 0) {
      const hit = document.elementFromPoint(cx, cy);
      occluded = !(hit === el || el.contains(hit) || (hit && hit.contains(el)));
    }
    const boxed = r.width > 0 && r.height > 0
      && cs.visibility !== 'hidden' && cs.display !== 'none';
    const inBand = r.top >= sy - 1 && r.top < sy + vh;
    rows.push({
      ref: el.dataset.ref,
      role: el.dataset.role,
      y: Math.round(r.top + sy),
      on_screen: boxed && inBand && !occluded,
      occluded: occluded,
      value: (el.value !== undefined && el.type !== 'checkbox') ? el.value : null,
      checked: el.type === 'checkbox' ? el.checked : null,
      disabled: el.disabled === true,
    });
  }
  const ov = document.getElementById('ct-overlay');
  const overlayVisible = !!ov && !ov.classList.contains('hidden');
  let overlayRef = null;
  if (overlayVisible) {
    const inner = ov.querySelector('[data-ref]');
    overlayRef = ov.getAttribute('data-ref') || (inner ? inner.dataset.ref : null);
  }
  const err = document.getElementById('ct-validation-error');
  return {
    path: window.location.pathname,
    scroll: Math.round(sy),
    viewport: vh,
    rows: rows,
    overlay_ref: overlayVisible ? overlayRef : null,
    error: err ? err.textContent.trim() : null,
  };
}
"""


class PlaywrightBrowser:
    """BrowserSession over a real Chromium, driving a served app."""

    substrate = "chromium"
    # This substrate claims to produce pixels, which is what makes a failed
    # capture a fault rather than the normal state of affairs. A substrate that
    # has no pixels to offer says so by leaving this False.
    provides_pixels = True

    # How long to wait for a click to *begin* a navigation. Long enough that a
    # click which navigates is seen, short enough that one which does not is not
    # punished for it. A navigation the browser is going to make starts within
    # milliseconds; this is generous for that and small enough to pay.
    NAVIGATION_START_MS = 700

    def __init__(
        self,
        app: App | None,
        base_url: str,
        *,
        store: Any = None,
        headless: bool = True,
        record_video: bool = True,
        video_dir: str | Path | None = None,
        action_timeout_ms: int = 5000,
        navigation_timeout_ms: int = 30_000,
        viewport_width: int = 1000,
        viewport_height: int = 800,
        safety: SafetyPolicy | None = None,
    ) -> None:
        self.app = app
        # The guard. Defaulted rather than optional-by-omission: a caller who
        # has not thought about it should get the protection, not none.
        self.safety = safety or SafetyPolicy()
        self.base_url = base_url.rstrip("/")
        self.store = store
        self.headless = headless
        # Fixed for an application we have no model of: there is no screen to
        # ask, and the screenshot's own dimensions are what the probe answers in
        # coordinates against, so the two must agree.
        self.viewport_width = viewport_width
        self.viewport_height = viewport_height
        self.record_video = record_video
        self.video_dir = Path(video_dir) if video_dir else None
        self.action_timeout_ms = action_timeout_ms
        # Loading a page and clicking a control are not the same operation and
        # do not deserve the same budget. Five seconds is generous for a click
        # and far too short for a real application: aiming a run at notion.so
        # ended it at the first `goto` with a TimeoutError, classified as
        # infrastructure — honest, and useless. Every site this had been pointed
        # at before was small enough to load inside the click budget, which is
        # why nothing surfaced it until one was not.
        self.navigation_timeout_ms = navigation_timeout_ms

        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._run_id = ""
        self._screen_id = app.start_screen if app is not None else "/"
        self._console: list[dict] = []
        self._network: list[dict] = []
        self._started_at = 0.0
        self._video_finalised = False
        self._temp_video_dir: Path | None = None
        self._captures = 0
        self._capture_faults: list[str] = []
        self._last_png: bytes | None = None
        self._last_hit: dict[str, Any] | None = None
        # Set by ScopedBrowser. When present, a page.route interceptor aborts any
        # http(s) request whose URL the guard refuses, and records it (F-02).
        self._request_guard: Any = None
        self._blocked_requests: list[str] = []

    # -- lifecycle --------------------------------------------------------

    def begin_run(self, run_id: str) -> None:
        """Optional hook: bind the session to a run id so evidence is addressable.

        The protocol's ``screenshot`` persists and returns a store-relative ref,
        which means the substrate has to know where the store is and which run
        it is writing for. This is that binding.
        """
        self._run_id = run_id

    def start(self, url: str = "") -> None:
        import time

        route = url or self._default_entry()
        destination = self._absolute(route)
        if self._page is not None:
            # Already running: re-home the existing session rather than opening
            # a second engine. A full load also discards page state — revealed
            # controls, a dismissed overlay — so a re-home is a clean start.
            self._page.goto(
                destination, wait_until="load", timeout=self.navigation_timeout_ms
            )
            return

        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        # Headed when the operator asked to watch. Nothing else differs: the
        # same loop, the same evidence, the same wall — a run that is watched
        # must not become a different measurement from one that is not.
        self._browser = self._pw.chromium.launch(headless=self.headless)
        kwargs: dict[str, Any] = {
            "viewport": {"width": self.viewport_width, "height": self._viewport_height()}
        }
        if self.record_video:
            # A staging directory, not a destination. Playwright writes the
            # capture here and the runner copies the bytes into the trace store
            # under the run's own id; leaving the staging copy behind would
            # duplicate every recording under a name nothing can address.
            if self.video_dir is None:
                import tempfile

                self.video_dir = Path(tempfile.mkdtemp(prefix="clickthrough-video-"))
                self._temp_video_dir = self.video_dir
            self.video_dir.mkdir(parents=True, exist_ok=True)
            kwargs["record_video_dir"] = str(self.video_dir)
            kwargs["record_video_size"] = {"width": 1000, "height": 800}
        self._context = self._browser.new_context(**kwargs)
        self._page = self._context.new_page()
        self._page.set_default_timeout(self.action_timeout_ms)
        if self._request_guard is not None:
            self._install_route()
        self._page.on("console", self._on_console)
        self._page.on("requestfailed", self._on_request_failed)
        self._page.on("response", self._on_response)
        self._started_at = time.monotonic()
        self._page.goto(
            destination, wait_until="load", timeout=self.navigation_timeout_ms
        )

    def _default_entry(self) -> str:
        """Where to start when the caller names no URL."""
        if self.app is not None:
            return self.app.screen(self.app.start_screen).route
        return ""

    def _absolute(self, route: str) -> str:
        """A URL for a route, whether the route is a path or already absolute."""
        if route.startswith(("http://", "https://")):
            return route
        return self.base_url + (route or "/")

    def _viewport_height(self) -> int:
        if self.app is None:
            return self.viewport_height
        return self.app.screen(self._screen_id).viewport

    def elapsed_seconds(self) -> float:
        """Seconds since the session opened, for §2.4's per-step video offset."""
        if not self._started_at:
            return 0.0
        import time

        return round(time.monotonic() - self._started_at, 3)

    def close(self) -> None:
        try:
            if self._context is not None:
                self._context.close()
        except Exception:  # noqa: BLE001 — closing a dead engine is not a failure
            pass
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:  # noqa: BLE001
            pass
        self._context = self._browser = self._page = self._pw = None
        self._discard_staging()

    def current_url(self) -> str:
        """The absolute URL, scheme and host included.

        The scope layer needs the host, not just the path: a cross-host redirect
        caught here is what F-02 was about. Callers that want to match a route
        on the declared page model use :meth:`current_path`.
        """
        return self._page.url if self._page else ""

    def current_path(self) -> str:
        """The path of the current URL, for matching a declared screen route."""
        from urllib.parse import urlparse

        return urlparse(self._page.url).path if self._page else ""

    # -- observation ------------------------------------------------------

    def observe(self) -> RenderedScreen:
        if self.app is None:
            return self._observe_unmodelled()

        raw = self._evaluate(OBSERVE_JS)
        screen = self._screen()
        self._screen_id = screen.id
        rows = {r["ref"]: r for r in raw["rows"]}

        visible: list[Node] = []
        offscreen: list[Node] = []
        filled: dict[str, str] = {}
        for node in screen.nodes:
            if node.role == "form":
                continue
            row = rows.get(node.ref)
            if row is None:
                continue
            if row["value"]:
                filled[node.ref] = row["value"]
            (visible if row["on_screen"] else offscreen).append(node)

        overlay_ref = raw["overlay_ref"]
        lines: list[str] = []
        if overlay_ref:
            dialog = screen.node(overlay_ref)
            if dialog is not None:
                lines.append(f"[overlay] {dialog.label}")
                lines.append(
                    "--- the page behind the overlay is partially covered ---"
                )
        lines.append(f"{screen.title}   ({screen.route})")
        lines.append("")
        for node in visible:
            lines.append(_render_line(node, False, filled.get(node.ref)))
        if offscreen and raw["scroll"] + raw["viewport"] < _page_height(screen):
            lines.append("")
            lines.append("  (page continues below)")

        return RenderedScreen(
            screen_id=screen.id,
            title=screen.title,
            route=screen.route,
            scroll=raw["scroll"],
            viewport=raw["viewport"],
            visible_nodes=visible,
            text="\n".join(lines),
            ax={
                "title": screen.title,
                "route": screen.route,
                "role": "document",
                "children": [
                    {"ref": n.ref, "role": n.role, "name": n.label}
                    for n in visible
                ],
                "overlay": overlay_ref,
            },
            overlay_ref=overlay_ref,
            offscreen=offscreen,
        )

    # -- interaction ------------------------------------------------------

    def click(
        self, node_ref: str, *, button: str = "left", clicks: int = 1
    ) -> ActionResult:
        before = self._snapshot()
        node = self._screen().node(node_ref)
        locator = self._page.locator(f'[data-ref="{node_ref}"]')
        try:
            row = self._row(node_ref)
        except KeyError:
            return ActionResult(ok=False, hit_target_missed=True)

        if node is None or not row["on_screen"]:
            # The probe acted on a control that is not on the rendered screen.
            # Not an application error: its own fact, counted separately.
            return ActionResult(ok=False, hit_target_missed=True)

        if node is not None:
            refusal = self.safety.verdict(node.label, node.ref)
            if refusal.refused:
                return ActionResult(ok=False, refused=refusal.reason)

        self._drain_events()  # discard anything from before the action
        if row["disabled"]:
            # Clicking a disabled control changes nothing and raises nothing,
            # and the render already showed it as disabled — so the probe could
            # see it. Not an error, and not worth a round trip to the engine.
            # An *occluded* control never reaches here: occlusion is part of
            # what "on screen" means, so it was already a hit-target miss.
            return self._result(before, changed=0)

        locator.click(
            timeout=self.action_timeout_ms, button=button, click_count=clicks
        )
        self._settle()

        node = self._screen().node(node_ref) or node
        if node.produces_error:
            events = self._drain_events()
            return ActionResult(
                ok=False,
                error=node.produces_error,
                console_events=events[0],
                network_events=events[1],
            )

        after = self._snapshot()
        if after["error"]:
            events = self._drain_events()
            return ActionResult(
                ok=False,
                error=after["error"],
                changed=1,
                changed_nodes=(node_ref,),
                console_events=events[0],
                network_events=events[1],
            )

        changed = 1 if node.role in ("checkbox",) else 0
        return self._result(before, changed=changed, changed_nodes=(node_ref,))

    def click_point(
        self, x: int, y: int, *, button: str = "left", clicks: int = 1
    ) -> ActionResult:
        """Click at a viewport coordinate, as a computer-use probe does.

        The page is never modified to make this work: the click is a real mouse
        event at a real address, and what it hit is read back afterwards. That
        read is evidence, not a mechanism — the trace should be able to say what
        the agent's click landed on so a human can check whether the interface
        communicated what it was, and reading the DOM does not change it.
        """
        before = self._snapshot()
        # What would be clicked, read *before* clicking. This is the guard's
        # strongest signal — it reads the control at those coordinates rather
        # than the description the model gave of them — and it has to run here,
        # because afterwards the page may have changed and the question is gone.
        intended = self._hit_test(x, y)
        verdict = self.safety.verdict(
            intended.get("text"), intended.get("ref"), intended.get("href")
        )
        if verdict.refused:
            self._last_hit = intended
            return ActionResult(ok=False, refused=verdict.reason)

        self._drain_events()
        try:
            # A click that navigates has to be waited for, and nothing else
            # does it. `mouse.click` is the raw input event and has no
            # navigation to auto-wait on, and `wait_for_load_state` sees the
            # document that is *already* loaded and returns at once — so the
            # page after the click was still the page before it. Every step
            # after a navigating click recorded the old screen and an empty
            # delta, the agent was told its click had done nothing, and it
            # clicked again: exactly what a real run was seen to do on a real
            # site. The window below is what telling the two apart costs, and it
            # is paid only by clicks that navigate nowhere.
            with self._page.expect_navigation(
                wait_until="commit", timeout=self.NAVIGATION_START_MS
            ):
                self._page.mouse.click(x, y, button=button, click_count=clicks)
        except Exception as exc:  # noqa: BLE001 — two different things land here
            if "Timeout" not in type(exc).__name__:
                # The click itself was refused. A click that merely navigated
                # nowhere times out above and is the ordinary case.
                return ActionResult(
                    ok=False,
                    hit_target_missed=True,
                    error=f"the engine refused the click: {type(exc).__name__}",
                )
        self._settle()

        hit = self._hit_test(x, y)
        result = self._result(
            before, changed=0, changed_nodes=(hit["ref"],) if hit["ref"] else ()
        )
        result.hit_target_missed = hit["nothing"] or not hit["in_viewport"]
        # Recorded on the result rather than inferred later: by the next step the
        # page may have changed, and "what was under that click" is then
        # unanswerable.
        self._last_hit = hit
        if hit["dismisses"]:
            return result
        return result

    def hover(self, node_ref: str) -> ActionResult:
        before = self._snapshot()
        node = self._screen().node(node_ref)
        try:
            row = self._row(node_ref)
        except KeyError:
            return ActionResult(ok=False, hit_target_missed=True)
        if node is None or not row["on_screen"]:
            return ActionResult(ok=False, hit_target_missed=True)
        self._drain_events()
        self._page.locator(f'[data-ref="{node_ref}"]').hover(
            timeout=self.action_timeout_ms
        )
        self._settle()
        return self._result(before, changed=0, changed_nodes=(node_ref,))

    def hover_point(self, x: int, y: int) -> ActionResult:
        """Move the pointer over a coordinate, pressing nothing.

        Hovering empty space is a miss, not an action: the probe moved the mouse
        somewhere no control is, and calling that a hover would credit it with
        an attempt it did not make on anything.
        """
        before = self._snapshot()
        intended = self._hit_test(x, y)
        self._drain_events()
        self._page.mouse.move(x, y)
        self._settle()
        hit = self._hit_test(x, y)
        self._last_hit = hit
        result = self._result(
            before, changed=0, changed_nodes=(hit["ref"],) if hit["ref"] else ()
        )
        result.hit_target_missed = (
            intended.get("nothing")
            or not intended.get("in_viewport")
            or hit.get("nothing")
            or not hit.get("in_viewport")
        )
        return result

    def drag_point(
        self, start_x: int, start_y: int, end_x: int, end_y: int
    ) -> ActionResult:
        """Press at the start, move to the end, release.

        Both ends are hit-tested before the button goes down: the guard has to
        read the control at the start *and* what the drag would drop onto, and
        neither can be read after the page has moved.
        """
        before = self._snapshot()
        start = self._hit_test(start_x, start_y)
        end = self._hit_test(end_x, end_y)
        verdict = self.safety.verdict(
            start.get("text"),
            start.get("ref"),
            start.get("href"),
            end.get("text"),
            end.get("ref"),
            end.get("href"),
        )
        if verdict.refused:
            self._last_hit = start
            return ActionResult(ok=False, refused=verdict.reason)

        self._drain_events()
        try:
            self._page.mouse.move(start_x, start_y)
            self._page.mouse.down()
            self._page.mouse.move(end_x, end_y, steps=10)
            self._page.mouse.up()
        except Exception as exc:  # noqa: BLE001
            # A half-finished drag leaves the button down; release it before
            # returning, or every later action in the run is a drag.
            try:
                self._page.mouse.up()
            except Exception:  # noqa: BLE001
                pass
            return ActionResult(
                ok=False,
                hit_target_missed=True,
                error=f"the engine refused the drag: {type(exc).__name__}",
            )
        self._settle()
        self._last_hit = start
        result = self._result(
            before,
            changed=0,
            changed_nodes=(start["ref"],) if start.get("ref") else (),
        )
        result.hit_target_missed = bool(
            start.get("nothing") or not start.get("in_viewport")
        )
        return result

    def press(self, keys: str) -> ActionResult:
        if self.safety.dry_run:
            return ActionResult(ok=False, refused="dry run: nothing is sent")
        # A key chord can submit a form or confirm a dialog. Judge the control
        # that has focus, exactly as a coordinate click judges what is under the
        # point, so a keyboard route to a destructive control is refused too
        # (F-06).
        refusal = self.safety.verdict(self.focused_label())
        if refusal.refused:
            return ActionResult(ok=False, refused=refusal.reason)
        before = self._snapshot()
        self._drain_events()
        try:
            self._page.keyboard.press(keys)
        except Exception as exc:  # noqa: BLE001 — an unsupported key is a probe fault
            return ActionResult(
                ok=False,
                error=f"the engine refused the key {keys!r}: {type(exc).__name__}",
            )
        self._settle()
        return self._result(before, changed=1)

    def last_hit(self) -> dict[str, Any] | None:
        """What the most recent coordinate action landed on, for the trace."""
        return self._last_hit

    # -- request interception (F-02) -------------------------------------

    def set_request_guard(self, guard: Any) -> None:
        """Give the substrate a ``url -> bool`` predicate to enforce at the wire.

        ``ScopedBrowser`` installs this before the session starts. A refused
        request is aborted and recorded, so an out-of-scope redirect, form post,
        image or script never leaves the machine even when the pre-action checks
        could not see it.
        """
        self._request_guard = guard
        if self._page is not None and guard is not None:
            self._install_route()

    def blocked_requests(self) -> list[str]:
        """URLs the interceptor refused, oldest first."""
        return list(self._blocked_requests)

    def _install_route(self) -> None:
        try:
            self._page.route("**/*", self._route_request)
        except Exception:  # noqa: BLE001 — an engine without routing is not fatal
            pass

    def _route_request(self, route: Any, request: Any) -> None:
        url = str(getattr(request, "url", "") or "")
        scheme = url.split("://", 1)[0].lower() if "://" in url else ""
        if scheme in ("http", "https") and self._request_guard is not None:
            try:
                allowed = bool(self._request_guard(url))
            except Exception:  # noqa: BLE001 — a broken guard refuses, not allows
                allowed = False
            if not allowed:
                self._blocked_requests.append(url)
                try:
                    route.abort()
                except Exception:  # noqa: BLE001
                    pass
                return
        try:
            route.continue_()
        except Exception:  # noqa: BLE001
            pass

    # -- focused control (F-06) ------------------------------------------

    def focused_label(self) -> str:
        """The accessible text of whatever currently has focus.

        Keyboard actions act on the focused element, so the safety deny-list and
        the scope's forbidden labels have to judge *that* element, not nothing.
        """
        try:
            return str(self._evaluate(FOCUSED_JS) or "")
        except Exception:  # noqa: BLE001 — no focus readable is not a failure
            return ""

    def navigation_targets(self) -> list[str]:
        """Where the page is now, plus any pending meta-refresh destination.

        A meta refresh navigates without an action, so the post-action landing
        check reads it here as well as the current absolute URL (F-02).
        """
        targets: list[str] = []
        try:
            current = self.current_url()
        except Exception:  # noqa: BLE001
            current = ""
        if current:
            targets.append(current)
        try:
            meta = self._evaluate(META_REFRESH_JS)
        except Exception:  # noqa: BLE001
            meta = ""
        if isinstance(meta, str) and meta:
            targets.append(self._absolute(meta))
        return targets

    # -- scope hooks (§16.1) ---------------------------------------------

    def last_scope(self) -> dict[str, str] | None:
        return getattr(self, "_last_scope", None)

    def set_last_scope(self, decision: str, reason: str) -> None:
        self._last_scope = {"decision": decision, "reason": reason}

    def last_control(self) -> str:
        return str(getattr(self, "_last_control", "") or "")

    def set_last_control(self, control: str) -> None:
        self._last_control = control

    def destination_of(self, node_ref: str) -> str:
        """Where a control would navigate, before it is clicked.

        Read from the live element rather than the page model: this adapter is
        used against applications nobody has a model of, so an anchor's href is
        the only destination there is. A control that is not an anchor and does
        not contain one returns empty, which the scope layer treats as an
        unknown destination — the post-click landing check is then the guard.
        """
        try:
            locator = self._page.locator(f'[data-ref="{node_ref}"]')
            return str(
                locator.evaluate(
                    "el => (el.closest('a') && el.closest('a').href) "
                    "|| (el.form && el.form.action) "
                    "|| (el.closest('form') && el.closest('form').action) "
                    "|| (el.getAttribute && el.getAttribute('href')) || ''"
                )
                or ""
            )
        except Exception:  # noqa: BLE001 — an unreadable destination is not a run fault
            return ""

    def label_of(self, node_ref: str) -> str:
        try:
            node = self._screen().node(node_ref)
        except Exception:  # noqa: BLE001
            return ""
        return node.label if node is not None else ""

    def label_at(self, x: int, y: int) -> str:
        try:
            return str(self._hit_test(x, y).get("text") or "")
        except Exception:  # noqa: BLE001
            return ""

    def destination_at(self, x: int, y: int) -> str:
        try:
            return str(self._hit_test(x, y).get("href") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _hit_test(self, x: int, y: int) -> dict[str, Any]:
        return self._evaluate(HIT_TEST_JS, {"x": x, "y": y})

    def type_text(self, node_ref: str, text: str) -> ActionResult:
        before = self._snapshot()
        node = self._screen().node(node_ref)
        try:
            row = self._row(node_ref)
        except KeyError:
            return ActionResult(ok=False, hit_target_missed=True)
        if node is None or not row["on_screen"]:
            return ActionResult(ok=False, hit_target_missed=True)
        if not node.accepts_text or row["disabled"]:
            return self._result(before, changed=0)
        # Typing into a control is judged by that control's label, the same as a
        # click on it (F-06).
        refusal = self.safety.verdict(node.label, node.ref)
        if refusal.refused:
            return ActionResult(ok=False, refused=refusal.reason)
        previous = row["value"]
        self._drain_events()
        self._page.fill(f'[data-ref="{node_ref}"]', text, timeout=self.action_timeout_ms)
        return self._result(
            before, changed=0 if previous == text else 1, changed_nodes=(node_ref,)
        )

    def type_keys(self, text: str) -> ActionResult:
        """Type into whatever currently has focus.

        The companion to a coordinate click: a computer-use probe clicks a field
        and then types, and it has no element name to type *into* any more than
        it had one to click. Typing goes where the focus already is, which is
        what a person at a keyboard would get too.
        """
        if self.safety.dry_run:
            return ActionResult(ok=False, refused="dry run: nothing is sent")
        # The focused control is the only thing a keystroke can act on, so its
        # label is judged before anything is typed (F-06).
        refusal = self.safety.verdict(self.focused_label())
        if refusal.refused:
            return ActionResult(ok=False, refused=refusal.reason)
        before = self._snapshot()
        self._drain_events()
        self._page.keyboard.type(text)
        return self._result(before, changed=1)

    def scroll(self, delta: int) -> ActionResult:
        before = self._snapshot()
        self._drain_events()
        self._evaluate(f"window.scrollBy(0, {int(delta)})")
        self._settle()
        return self._result(before, changed=0)

    def go_back(self) -> ActionResult:
        before = self._snapshot()
        self._drain_events()
        try:
            self._page.go_back(timeout=self.action_timeout_ms)
            self._settle()
        except Exception:  # noqa: BLE001 — no history is a no-op, not an error
            return self._result(before, changed=0)
        return self._result(before, changed=0)

    # -- evidence ---------------------------------------------------------

    def screenshot(self, name: str) -> str | None:
        """Persist a real PNG and return its store-relative ref.

        A capture that fails, or that produces something which is not a usable
        image, is recorded as a fault rather than swallowed. §15 q5 names the
        hazard: a systematically broken screenshot pipeline looks like a harder
        interface, because every screen arrives with its evidence quietly
        missing and nothing in the analysis says so.
        """
        if self.store is None or not self._run_id or self._page is None:
            return None
        try:
            data = self._page.screenshot(type="png")
        except Exception as exc:  # noqa: BLE001 — a failed capture is a fault
            self._capture_faults.append(f"capture raised {type(exc).__name__}: {exc}")
            return None
        reason = _reject_reason(data)
        if reason:
            self._capture_faults.append(reason)
            return None
        self._captures += 1
        self._last_png = data
        index = int(name) if str(name).isdigit() else 0
        return self.store.save_step_artifact(self._run_id, index, "png", data)

    def last_screenshot(self) -> bytes | None:
        """The pixels most recently captured, for a policy that reads them."""
        return self._last_png

    @property
    def capture_report(self) -> dict[str, Any]:
        """What the screenshot pipeline managed, for the runner to classify."""
        return {"captured": self._captures, "faults": list(self._capture_faults)}

    def video_bytes(self) -> bytes | None:
        """Finalise the capture and return it. Closes the context to do so."""
        if self._page is None or self._video_finalised:
            return None
        self._video_finalised = True
        try:
            video = self._page.video
        except Exception:  # noqa: BLE001
            self.close()
            return None
        if video is None:
            self.close()
            return None
        try:
            self._context.close()
            self._context = None
            data = Path(video.path()).read_bytes()
        except Exception:  # noqa: BLE001
            return None
        finally:
            self._discard_staging()
        return data

    def _discard_staging(self) -> None:
        """Drop the capture the runner has already copied into the store."""
        if self._temp_video_dir is None:
            return
        import shutil

        shutil.rmtree(self._temp_video_dir, ignore_errors=True)
        self._temp_video_dir = None

    # -- internals --------------------------------------------------------

    def _observe_unmodelled(self) -> RenderedScreen:
        """The current screen of an application we have no model of.

        Everything here is read from the running page, because there is nothing
        else to read: no declared screens, no node refs, no route table. The
        screen *id* is the URL path, which is the only stable name an arbitrary
        application gives us.

        The rendered text and the outline are captured as **evidence** — for the
        trace, and for a reviewer reading later. They are not given to the probe:
        the probe gets the screenshot, and a probe handed a pre-segmented text
        rendering of the same page is being handed a cleaner view than any agent
        gets (§3).
        """
        raw = self._evaluate(PAGE_JS)
        path = self.current_path() or "/"
        self._screen_id = path
        return RenderedScreen(
            screen_id=path,
            title=raw.get("title") or path,
            route=path,
            scroll=int(raw.get("scroll") or 0),
            viewport=int(raw.get("viewport") or self.viewport_height),
            visible_nodes=[],
            text=raw.get("text") or "",
            ax={
                "title": raw.get("title") or path,
                "route": path,
                "role": "document",
                "children": raw.get("outline") or [],
                "overlay": None,
            },
            overlay_ref=None,
            offscreen=[],
        )

    def _screen(self) -> Screen:
        path = self.current_path()
        if self.app is None:
            # No declared screens to match against. A synthetic screen named by
            # its URL is the honest description of where we are.
            return Screen(id=path or "/", title=path or "/", route=path or "/")
        for screen in self.app.screens.values():
            if screen.route == path:
                self._screen_id = screen.id
                return screen
        return self.app.screen(self._screen_id or self.app.start_screen)

    def _row(self, ref: str) -> dict:
        for row in self._evaluate(OBSERVE_JS)["rows"]:
            if row["ref"] == ref:
                return row
        raise KeyError(ref)

    def _evaluate(self, script: str, arg: Any = None) -> Any:
        """Read the page, surviving a navigation that lands mid-read.

        A heavy application navigates while a read is in flight, and Playwright
        raises `Execution context was destroyed` rather than returning half a
        page. That is neither an application fault nor a harness one — it is a
        read that arrived at the wrong moment — and the right answer is to let
        the page finish and read the result. Aiming a run at notion.so ended it
        here, on the click that goes to the login page; every application this
        had been pointed at before either navigated fast enough or, being a
        single page, not at all.

        Retried once, not in a loop. If the page is navigating again by the time
        the retry runs, the honest outcome is a failed run rather than a spin.
        """
        try:
            return (
                self._page.evaluate(script)
                if arg is None
                else self._page.evaluate(script, arg)
            )
        except Exception as exc:  # noqa: BLE001 — narrowed on the next line
            if "Execution context was destroyed" not in str(exc):
                raise
        self._settle()
        return (
            self._page.evaluate(script)
            if arg is None
            else self._page.evaluate(script, arg)
        )

    def _settle(self) -> None:
        """Let a click that navigates finish before anything reads the page.

        The budget here is the *navigation* one, not the click one, because
        that is what is being waited for. Waiting on the click budget and then
        giving up meant the snapshot ran while the page was still tearing its
        execution context down, and Playwright raises rather than returning a
        half-read page: aiming at notion.so, clicking "Log in" ended the run
        with `Execution context was destroyed, most likely because of a
        navigation`.

        It still swallows a timeout — a page that never finishes loading is a
        slow page, not a broken harness — but it now gives a navigation the
        same patience it would get as a `goto`, which is the operation it is.
        """
        try:
            self._page.wait_for_load_state("load", timeout=self.navigation_timeout_ms)
        except Exception:  # noqa: BLE001 — a slow load is not a harness failure
            pass
        self._page.wait_for_timeout(15)

    def _snapshot(self) -> dict:
        """The page as it stands, in whatever shape the page can offer.

        A **modelled** application carries `data-ref` attributes because our own
        renderer put them there, and comparing those refs is precise. An
        arbitrary one carries none — and comparing them anyway reported every
        step of every real run as having changed nothing, which is this
        product's central measure, inverted, on the very path the product exists
        for.

        What an arbitrary page does have is its text and the names of its
        controls, and those are what is compared instead. They are coarser than
        a set of stable identifiers, and they are what exists.
        """
        if self.app is None:
            raw = self._evaluate(PAGE_JS) or {}
            return {
                "path": self.current_path(),
                "names": [
                    str((control or {}).get("name") or "")
                    for control in (raw.get("outline") or [])
                    if control
                ],
                "text": str(raw.get("text") or ""),
            }
        return self._evaluate(OBSERVE_JS)

    def _result(
        self,
        before: dict,
        *,
        changed: int = 0,
        changed_nodes: tuple[str, ...] = (),
    ) -> ActionResult:
        after = self._snapshot()
        events = self._drain_events()
        navigated = before["path"] != after["path"]

        if self.app is None:
            # The unmodelled case. A control that appeared or disappeared is
            # the same event a ref appearing or disappearing is in a modelled
            # one, and the page's text changing is what a view change looks
            # like when there are no identifiers to track.
            names_before, names_after = set(before["names"]), set(after["names"])
            added = sorted(names_after - names_before)
            removed = sorted(names_before - names_after)
            return ActionResult(
                ok=True,
                navigated=navigated,
                url_changed=navigated,
                added=len(added),
                removed=len(removed),
                changed=0 if before["text"] == after["text"] else 1,
                changed_nodes=tuple(added) + tuple(removed),
                console_events=events[0],
                network_events=events[1],
            )

        visible_before = {r["ref"] for r in before["rows"] if r["on_screen"]}
        visible_after = {r["ref"] for r in after["rows"] if r["on_screen"]}
        added = sorted(visible_after - visible_before)
        removed = sorted(visible_before - visible_after)
        return ActionResult(
            ok=True,
            navigated=navigated,
            url_changed=navigated,
            added=len(added),
            removed=len(removed),
            changed=changed,
            changed_nodes=tuple(added) + changed_nodes,
            console_events=events[0],
            network_events=events[1],
        )

    def _drain_events(self) -> tuple[list[dict], list[dict]]:
        console, network = self._console, self._network
        self._console, self._network = [], []
        return console, network

    def _on_console(self, message: Any) -> None:
        if message.type in ("error", "warning"):
            self._console.append({"level": message.type, "text": message.text})

    def _on_request_failed(self, request: Any) -> None:
        self._network.append(
            {
                "url": request.url,
                "method": request.method,
                "status": None,
                "failed": True,
                "failure": (request.failure or ""),
            }
        )

    def _on_response(self, response: Any) -> None:
        if response.status >= 400:
            self._network.append(
                {
                    "url": response.url,
                    "method": response.request.method,
                    "status": response.status,
                    "failed": False,
                }
            )


# What an application we have no model of looks like, as evidence. Read-only:
# nothing here is injected into the page or used to address a control.
PAGE_JS = """
() => {
  const iv = el => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden'
           && cs.display !== 'none';
  };
  const outline = [];
  document.querySelectorAll('a, button, input, select, textarea, h1, h2')
    .forEach(el => {
      if (!iv(el) || outline.length >= 60) return;
      outline.push({
        role: el.tagName.toLowerCase(),
        name: (el.getAttribute('aria-label') || el.textContent || el.placeholder || '')
                .trim().slice(0, 80),
      });
    });
  return {
    title: document.title,
    scroll: Math.round(window.scrollY),
    viewport: window.innerHeight,
    text: (document.body ? document.body.innerText : '').slice(0, 20000),
    outline: outline,
  };
}
"""


# What a coordinate click landed on. Read *after* the click, from the engine's
# own hit test, so the trace can say what the agent hit rather than what we hoped
# it hit. Nothing here changes the page.
HIT_TEST_JS = """
({x, y}) => {
  const el = document.elementFromPoint(x, y);
  if (!el) return {nothing: true, in_viewport: true, ref: null, tag: null,
                   text: '', href: null, role: null, dismisses: false};
  const closest = el.closest('[data-ref]');
  const anchor = el.closest('a');
  // The element's own words, not its subtree's. `textContent` on a page
  // container carries every label on the page, and a guard reading that
  // refused a drag because "delete" appeared somewhere else on the screen.
  const aria = (el.getAttribute('aria-label') || '').trim();
  const own = Array.from(el.childNodes)
    .filter(function (n) { return n.nodeType === 3; })
    .map(function (n) { return n.textContent; })
    .join(' ')
    .trim();
  const interactive = el.matches(
    'a,button,input,select,textarea,summary,label,option,[role]'
  );
  const label = aria || own || (interactive ? (el.textContent || '').trim() : '');
  const form = el.form || el.closest('form');
  return {
    nothing: el === document.documentElement || el === document.body,
    in_viewport: x >= 0 && y >= 0
                 && x <= window.innerWidth && y <= window.innerHeight,
    ref: closest ? closest.dataset.ref : null,
    tag: el.tagName.toLowerCase(),
    text: label.slice(0, 120),
    // A submit control's destination is its form's action, which is what the
    // pre-click scope check has to see (F-02).
    href: anchor ? anchor.getAttribute('href')
                 : (form ? form.getAttribute('action') : null),
    role: el.getAttribute('role') || el.tagName.toLowerCase(),
    dismisses: !!(closest && closest.dataset.dismisses),
  };
}
"""


# The focused control, for keyboard actions. `press`/`type` act on whatever has
# focus, so this is the label the safety and scope checks must judge (F-06).
FOCUSED_JS = """
() => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) return '';
  const aria = (el.getAttribute && el.getAttribute('aria-label') || '').trim();
  const text = (el.textContent || '').trim();
  const hint = (el.getAttribute
    && (el.getAttribute('placeholder') || el.getAttribute('name')) || '').trim();
  const href = el.closest && el.closest('a') ? el.closest('a').getAttribute('href') : null;
  return ((aria || text || hint) + (href ? ' ' + href : '')).slice(0, 160);
}
"""


# A pending meta refresh navigates without an action; read its target so the
# landing check can see where the page is about to go (F-02).
META_REFRESH_JS = """
() => {
  const node = document.querySelector('meta[http-equiv="refresh" i]');
  if (!node) return '';
  const content = node.getAttribute('content') || '';
  const match = content.match(/url\\s*=\\s*['"]?([^'"]+)['"]?/i);
  return match ? match[1].trim() : '';
}
"""


def _page_height(screen: Screen) -> int:
    return max((n.y for n in screen.nodes), default=0) + 120


# A PNG that is not this is not evidence of anything. Deliberately coarse: it
# catches an empty or truncated write, not a subtly wrong render, and saying so
# is more honest than implying it validates a screenshot's contents.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MIN_SCREENSHOT_BYTES = 1024


def _reject_reason(data: bytes) -> str | None:
    """Why this capture is not usable, or None if it is."""
    if not data:
        return "capture produced no bytes"
    if not data.startswith(PNG_SIGNATURE):
        return "capture is not a PNG"
    if len(data) < MIN_SCREENSHOT_BYTES:
        return f"capture is {len(data)} bytes, below the {MIN_SCREENSHOT_BYTES}-byte floor"
    return None


def available() -> bool:
    """Whether the optional substrate can run here."""
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def app_route_map(app: App) -> dict[str, str]:
    """route -> screen id, for callers that need to address a served app."""
    return {s.route: s.id for s in app.screens.values()}


def explain_unavailable() -> str:
    local = local_interpreter()
    where = f" (a working one is at {local})" if local else ""
    return (
        "the playwright substrate needs the optional extra: "
        "pip install playwright && playwright install chromium" + where
    )


def local_interpreter() -> str | None:
    """A project-local interpreter that has the extra, if there is one.

    Worth telling the operator about: the extra is installed per interpreter, so
    a `.venv` beside the project can have it while the interpreter on PATH does
    not, and the failure otherwise looks like the dependency is missing.
    """
    candidate = Path(__file__).resolve().parent.parent.parent / ".venv"
    for name in ("Scripts/python.exe", "bin/python"):
        if (candidate / name).exists():
            return str(candidate / name)
    return None
