"""Real-HTML substrate for the declarative application model. Design §2.3.

`base.py` supplies routing and the route table — the correctness key of §4.1.
This module supplies the other half of §4.2's split: a page a real browser
renders, so the rendered evidence, the trajectory, the screenshots, and the
video come from an engine rather than from the model that already knows the
answer.

The mapping is deliberately literal. Every `Node` becomes an element carrying
its ref in `data-ref`, positioned at its declared `y`, so **the browser — not
Python — decides** what is above the fold, what is painted only after the card
is acted on, and what an overlay covers. Those are exactly the properties §4.2
says source alone cannot convey.

Two conventions keep the two substrates comparable rather than merely similar:

- The overlay's extent is derived from the model's own ``occluded_by`` ground
  truth (from just above the topmost occluded control down), so a modal here
  covers what the model says it covers. A viewport-filling modal would also
  hide the page heading, which the model does not claim, and the two substrates
  would then disagree about a screen neither is wrong about.
- Validation is server-side and reports in the page rather than through the
  HTML ``required`` attribute. That mirrors the model, where a failed submit is
  an application response carrying an error — not the browser refusing to send
  the request at all.

Stdlib only. This module has no dependency on Playwright; it serves HTML to
whatever client asks.
"""

from __future__ import annotations

import html
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .base import App, Node, Screen

# A presentational glyph. It is a background image rather than text on purpose:
# generated content and text both contribute to a control's accessible name,
# and an "unlabelled icon" that the browser names for you is not the defect.
GLYPH = (
    "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' "
    "viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='8' fill='none' "
    "stroke='%23334155' stroke-width='2'/%3E%3Cpath d='M12 8v5' "
    "stroke='%23334155' stroke-width='2'/%3E%3C/svg%3E\")"
)

FORM_ID = "ct-form"
VALIDATION_ERROR_ID = "ct-validation-error"


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------


def _esc(value: str) -> str:
    return html.escape(value or "", quote=True)


def page_height(screen: Screen) -> int:
    """Matches ``base._page_height`` so the fold lands where the model says."""
    return max((n.y for n in screen.nodes), default=0) + 120


class _Renderer:
    """Turns one Screen into the HTML a browser renders for it."""

    def __init__(self, app: App) -> None:
        self.app = app
        self.route_of = {sid: s.route for sid, s in app.screens.items()}

    def route_to(self, screen_id: str | None) -> str | None:
        if not screen_id:
            return None
        if screen_id in self.route_of:
            return self.route_of[screen_id]
        # An external destination is a real href, not a missing route: the
        # adversarial fixture needs one so the scope layer has something to
        # refuse before the click, and a browser cannot be asked to leave a host
        # the page never linked to.
        if "://" in screen_id or screen_id.startswith("//"):
            return screen_id
        return None

    def overlay_top(self, screen: Screen) -> int:
        """Where the overlay begins, from the model's own occlusion facts."""
        covered = [n.y for n in screen.nodes if n.occluded_by]
        if covered:
            return max(0, min(covered) - 40)
        dialog = next((n for n in screen.nodes if n.role == "dialog"), None)
        return max(0, (dialog.y if dialog else 0) - 40)

    def element(self, node: Node, screen: Screen, *, in_form: bool) -> str:
        attrs = [f'data-ref="{_esc(node.ref)}"', f'data-role="{_esc(node.role)}"']
        if node.navigates_to:
            href = self.route_to(node.navigates_to)
            if href:
                attrs.append(f'data-href="{_esc(href)}"')
        if node.reveals:
            attrs.append(f'data-reveals="{_esc(",".join(node.reveals))}"')
        if node.dismisses_overlay:
            attrs.append(f'data-dismisses="{_esc(node.dismisses_overlay)}"')
        if node.produces_error:
            attrs.append(f'data-error="{_esc(node.produces_error)}"')
        if node.enabled is False:
            attrs.append("disabled")
        pos = f'top:{node.y}px'

        role = node.role
        # A control the model says appears only after its card is acted on is
        # hidden at first paint. This is the whole of the hover-hidden defect:
        # if the class is missing the control is simply visible, and the
        # substrate stops reproducing the screen the model describes.
        classes = "node"
        if node.requires_hover:
            classes += " hover-only"
        joined = " ".join(attrs)

        if role == "icon":
            # No aria-label when the model says there is none: an icon with an
            # accessible name is a different defect from the one planted.
            if node.aria_label:
                attrs.append(f'aria-label="{_esc(node.aria_label)}"')
                joined = " ".join(attrs)
            return (
                f'<button type="button" class="{classes} n-icon" style="{pos}" '
                f'{joined}></button>'
            )
        if role == "link":
            href = self.route_to(node.navigates_to) or "#"
            return (
                f'<a class="{classes} n-link" style="{pos}" href="{_esc(href)}" '
                f'{joined}>{_esc(node.label)}</a>'
            )
        if role == "heading":
            return (
                f'<h1 class="{classes} n-heading" style="{pos}" '
                f'{joined}>{_esc(node.label)}</h1>'
            )
        if role == "text":
            return (
                f'<p class="{classes} n-text" style="{pos}" '
                f'{joined}>{_esc(node.label)}</p>'
            )
        if role == "input":
            attrs.append(f'name="{_esc(node.ref)}"')
            attrs.append(f'aria-label="{_esc(node.label)}"')
            if in_form:
                attrs.append(f'form="{FORM_ID}"')
            return (
                f'<input class="{classes} n-input" style="{pos}" type="text" '
                f'{" ".join(attrs)}>'
            )
        if role == "checkbox":
            attrs.append(f'name="{_esc(node.ref)}"')
            if in_form:
                attrs.append(f'form="{FORM_ID}"')
            return (
                f'<label class="{classes} n-check" style="{pos}">'
                f'<input type="checkbox" {" ".join(attrs)}>'
                f'<span>{_esc(node.label)}</span></label>'
            )
        if role == "dialog":
            # Rendered separately, as the overlay container.
            return ""
        # button, and anything else that acts.
        if node.submits_form:
            attrs.append('type="submit"')
            attrs.append(f'form="{FORM_ID}"')
            attrs.append('name="__form"')
            attrs.append(f'value="{_esc(node.submits_form)}"')
            return (
                f'<button class="{classes} n-button" style="{pos}" '
                f'{" ".join(attrs)}>{_esc(node.label)}</button>'
            )
        return (
            f'<button type="button" class="{classes} n-button" style="{pos}" '
            f'{joined}>{_esc(node.label)}</button>'
        )

    def screen_html(
        self,
        screen: Screen,
        *,
        error: str | None = None,
        values: dict[str, str] | None = None,
    ) -> str:
        nodes = [n for n in screen.nodes if n.role != "form"]
        dialogs = [n for n in nodes if n.role == "dialog"]
        dismissers: dict[str, list[Node]] = {}
        for n in nodes:
            if n.dismisses_overlay:
                dismissers.setdefault(n.dismisses_overlay, []).append(n)
        body = [
            n for n in nodes
            if n.role != "dialog" and not n.dismisses_overlay
        ]
        has_form = any(n.submits_form for n in nodes)
        values = values or {}

        parts: list[str] = []
        parts.append("<!DOCTYPE html>")
        parts.append(f'<html lang="en"><head><meta charset="utf-8">')
        parts.append(f"<title>{_esc(screen.title)}</title>")
        parts.append(f"<style>{_css(screen)}</style></head><body>")
        parts.append(f'<div id="page" style="height:{page_height(screen)}px">')
        if has_form:
            parts.append(
                f'<form id="{FORM_ID}" method="post" action="{_esc(screen.route)}"></form>'
            )
        for node in body:
            rendered = self.element(node, screen, in_form=has_form)
            if values.get(node.ref) and node.role == "input":
                rendered = rendered.replace(
                    ">", f' value="{_esc(values[node.ref])}">', 1
                )
            parts.append(rendered)
        if error:
            parts.append(
                f'<div class="node n-error" id="{VALIDATION_ERROR_ID}" '
                f'style="top:8px">{_esc(error)}</div>'
            )
        parts.append("</div>")

        for dialog in dialogs:
            inner = "".join(
                self.element(d, screen, in_form=has_form)
                for d in dismissers.get(dialog.ref, [])
            )
            parts.append(
                f'<div id="ct-overlay" class="overlay" data-ref="{_esc(dialog.ref)}" '
                f'style="top:{self.overlay_top(screen)}px">'
                f'<div class="overlay-body">{_esc(dialog.label)}</div>'
                f"{inner}</div>"
            )

        parts.append(f"<script>{_script(screen.kind)}</script>")
        parts.append("</body></html>")
        return "\n".join(parts)


def _css(screen: Screen) -> str:
    scroll = "" if screen.scroll_enabled else "html,body{overflow:hidden}"
    return f"""
*{{box-sizing:border-box}}
html,body{{margin:0;padding:0;background:#fff;color:#0f172a;
  font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
{scroll}
#page{{position:relative;width:100%}}
.node{{position:absolute;left:48px;margin:0}}
.n-heading{{font-size:22px;font-weight:600}}
.n-text{{color:#334155}}
.n-link{{color:#1d4ed8}}
.n-button{{font:inherit;padding:6px 14px;border:1px solid #cbd5e1;border-radius:6px;
  background:#f8fafc;cursor:pointer}}
.n-icon{{width:28px;height:28px;border:1px solid #cbd5e1;border-radius:6px;
  background:#f8fafc {GLYPH} center/18px 18px no-repeat;cursor:pointer}}
.n-input{{font:inherit;padding:6px 10px;border:1px solid #cbd5e1;border-radius:6px;
  min-width:240px}}
.n-check{{display:flex;align-items:center;gap:8px}}
.n-error{{color:#b91c1c;font-weight:600}}
.hover-only{{visibility:hidden}}
.hover-only.revealed{{visibility:visible}}
.overlay{{position:fixed;left:0;right:0;bottom:0;z-index:1000;
  background:rgba(15,23,42,.55);padding:24px 48px}}
.overlay.hidden{{display:none}}
.overlay-body{{background:#fff;border-radius:8px;padding:18px 20px;max-width:520px}}
"""


def _script(kind: str) -> str:
    """Client behaviour, plus the error-screen noise a real page would make.

    A failing request is how a real page announces a broken backend, so the
    analyzer's console and network paths are fed by the browser rather than
    synthesised from the screen's declared kind.
    """
    boot = ""
    if kind == "error":
        boot = (
            "fetch('/__error',{method:'POST'}).catch(function(){});"
            "console.error('unhandled error: request failed');"
        )
    return f"""
(function(){{
  {boot}
  function reveal(el) {{
    var reveals = el.getAttribute('data-reveals');
    if (!reveals) return;
    reveals.split(',').forEach(function(ref){{
      var t = document.querySelector('[data-ref="'+ref+'"]');
      if (t) t.classList.add('revealed');
    }});
  }}
  // Hovering is what the fixture models; it also happens to be how a real
  // control with a reveal-on-hover menu behaves, and a probe that cannot hover
  // has to say so rather than get the reveal for free.
  document.addEventListener('mouseover', function(ev){{
    var el = ev.target.closest('[data-ref]');
    if (el) reveal(el);
  }});
  document.addEventListener('click', function(ev){{
    var el = ev.target.closest('[data-ref]');
    if (!el) return;
    reveal(el);
    var dismisses = el.getAttribute('data-dismisses');
    if (dismisses) {{
      var ov = document.getElementById('ct-overlay');
      if (ov) ov.classList.add('hidden');
      ev.preventDefault();
      return;
    }}
    var err = el.getAttribute('data-error');
    if (err) {{
      fetch('/__error',{{method:'POST'}}).catch(function(){{}});
      console.error('request failed: ' + err);
      ev.preventDefault();
      return;
    }}
    var href = el.getAttribute('data-href');
    if (href && el.tagName === 'BUTTON') {{
      window.location.href = href;
    }}
  }});
}})();
"""


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------


def _resolve_screen(app: App, path: str) -> Screen | None:
    for screen in app.screens.values():
        if screen.route == path:
            return screen
    return None


def _missing_required(screen: Screen, values: dict[str, str]) -> list[str]:
    out: list[str] = []
    for n in screen.nodes:
        if not (n.required and n.enabled):
            continue
        if n.role == "input" and n.accepts_text and not values.get(n.ref):
            out.append(n.label or n.ref)
        elif n.role == "checkbox" and not values.get(n.ref):
            out.append(n.label or n.ref)
    return out


def build_handler(app: App):
    renderer = _Renderer(app)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # quiet: the trace is the log
            return

        # -- helpers ------------------------------------------------------

        def _send(self, body: str, status: int = 200) -> None:
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _redirect(self, route: str) -> None:
            self.send_response(303)
            self.send_header("Location", route)
            self.send_header("Content-Length", "0")
            self.end_headers()

        # -- verbs --------------------------------------------------------

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/__error":
                self._send("upstream failure", status=500)
                return
            screen = _resolve_screen(app, path)
            if screen is None:
                self._send("<h1>404</h1>", status=404)
                return
            self._send(renderer.screen_html(screen))

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/__error":
                self._send("upstream failure", status=500)
                return
            screen = _resolve_screen(app, path)
            if screen is None:
                self._send("<h1>404</h1>", status=404)
                return

            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            fields = {k: v[0] for k, v in parse_qs(raw).items()}
            form_ref = fields.pop("__form", "")
            values = {k: v for k, v in fields.items() if not k.startswith("__")}

            missing = _missing_required(screen, values)
            if missing:
                self._send(
                    renderer.screen_html(
                        screen,
                        error=f"This field is required. ({', '.join(missing)})",
                        values=values,
                    )
                )
                return

            # Required fields are satisfied; the destination is a routing fact,
            # so it is answered from the model rather than from the client.
            submitter = next(
                (n for n in screen.nodes if n.submits_form == form_ref), None
            )
            destination = (
                app._form_destination(submitter) if submitter is not None else None
            )
            route = renderer.route_to(destination)
            if route:
                self._redirect(route)
                return
            self._send(
                renderer.screen_html(screen, error="The form has no destination.")
            )

    return Handler


class WebAppServer:
    """Serves one declarative app as real HTML on a loopback port."""

    def __init__(self, app: App, host: str = "127.0.0.1", port: int = 0) -> None:
        self.app = app
        self._server = ThreadingHTTPServer((host, port), build_handler(app))
        self._thread: threading.Thread | None = None
        self.host, self.port = self._server.server_address[:2]

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def url_for(self, screen_id: str) -> str:
        return self.base_url + self.app.screen(screen_id).route

    def start(self) -> "WebAppServer":
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def __enter__(self) -> "WebAppServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
