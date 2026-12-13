"""Local workspace server for the report UI. Design §8.

Stdlib only: ``http.server`` over ``socketserver``. It is one person's workspace
for the runs they have made: the applications they have been pointed at, a form
that starts a new one, five screens per run, the live view of a run being
written, and the configuration a run depends on.

    /                       the applications run against, newest activity first
    /runs                   every run, newest first — the same runs by time
    /new                    start one (POST-only — see :meth:`_Handler._create_run`)
    /run/<id>               a run's overview, and its live state
    /run/<id>/<screen>      that run's findings, playback, swimlane or routes
    /run/<id>/replay.zip    a portable replay: slideshow, trace, recording
    /run/<id>/replay.gif    that recording as an animated GIF, where possible
    /project/<id>           one application, and every run pointed at it
    /bundle/<id>            a named set of runs somebody chose
    /watch                  runs being written now
    /welcome                the introduction, offered once
    /settings[/<screen>]    the key, the model, the browser, the commands
    /calibration            what the labels say about the model's confidence

``/setup`` still resolves, redirecting to ``/settings``: the page was called
Setup until the header was given tabs somebody could read, and a bookmarked
address should not stop working because a word changed.

It exists so a reviewer can open a run, scrub the annotated playback, and
confirm or dismiss findings; those confirmations are the labelling stream the
calibration store refits from (§7), which is the reason the review UI is not
optional. The live view is read-only and polls ``/watch.json``; the poll stops
when the run finishes.

**Security note.** This is a local tool with a single user and no accounts. It
is bound to ``127.0.0.1`` only and must not be bound to a public interface. Three
guards matter because one route starts a process:

- **A per-launch token.** The server generates an unguessable token at start-up
  and prints it with the ``READY`` line. Every state-changing request and every
  data/artifact route must present it (``X-ClickThrough-Token`` header or the
  same-site ``ct_token`` cookie the server sets when a page is first opened with
  ``?token=``). A request with no token is refused, which closes the classic
  loopback problem: "bound to 127.0.0.1" is not a user boundary, so any local
  process could otherwise drive the launcher or redirect the model key.
- **POST-only state changes.** ``/new`` runs a shell command, so it is POST-only
  and never reads that command from a query string. ``/settings`` (the key and
  base URL, N-02) and the labelling routes are POST-only for the same reason.
- **Same-origin and path checks.** Every request must carry this server's own
  ``Host`` and every state-changing request a same-origin ``Origin``/``Referer``;
  ``/artifact`` and ``/report`` refuse path traversal and serve only passive
  content. The token is the primary gate; the origin checks remain as
  defence-in-depth (N-01/N-02 are covered because the token binds them).
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import __version__, onboarding
from ..runapp import RunJobs, clear_model_settings, model_configured, save_model_settings
from ..schema import Label, utc_now
from ..store import TraceStore
from .app import (
    RunNotFound,
    build_live,
    bundle_view,
    bundles_for,
    calibration_info,
    create_bundle,
    projects,
    resolve_scenario_id,
    run_blob,
    run_meta,
    runs_index,
    setup_info,
    welcome_info,
)
from .html import (
    RUN_SCREENS,
    render_bundle,
    render_calibration,
    SCREEN_SECTIONS,
    esc,
    render_live,
    render_new,
    render_project,
    render_projects,
    render_report,
    render_run,
    render_runs,
    render_setup,
    render_watch,
    render_welcome,
)
from .live import _is_simple_name, live_payload, watch_payload
from .projects import find

ALLOWED_VERDICTS = ("confirmed", "dismissed")

# A form body larger than this is refused rather than read: the fields are one
# folder, one goal and a command, and an unbounded read is the only way a
# request body could exhaust memory here.
MAX_FORM_BYTES = 64 * 1024

# Inline **style** is allowed because the rendered pages use `style="…"`
# attributes, which a hash cannot cover. Inline **script** is not: every
# server-rendered `<script>` is stamped with this response's nonce, so
# `'unsafe-inline'` is gone from script-src (F-05). The legacy inline bootstrap
# and the generated report scripts still run because the nonce matches; nothing
# that arrives from a trace store can, which is the point.
# frame-ancestors is the CSP half of X-Frame-Options.
_CSP_TEMPLATE = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "media-src 'self'; "
    "font-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'nonce-{nonce}'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)
# High enough for a swarm. Each agent is an independent attempt at one goal and
# costs one browser's worth of memory while it runs, so the ceiling here is a
# sanity bound rather than a recommendation.
MAX_AGENTS = 64

# The header a command-line or Electron client can use instead of the cookie.
TOKEN_HEADER = "X-ClickThrough-Token"
TOKEN_COOKIE = "ct_token"

# Routes that read the store, render a large page, or read whole files. They are
# gated on the token (F-03/F-05 delivery) and also rate-limited, because a
# browser left polling them is cheap to start and expensive to serve (N-04).
API_PREFIXES = (
    "/report",
    "/data.json",
    "/analysis.md",
    "/artifact",
    "/watch.json",
    "/js/data.js",
    "/update.json",
)

# A replay bundle carries the complete trace evidence — steps, screenshots and
# the recording — so both forms are store reads in every interface (R-02).
REPLAY_SCREENS = ("replay.zip", "replay.gif")

# A generous ceiling: the v1.2 page polls /js/data.js every couple of seconds,
# so this rides over normal use while bounding a client that spins.
EXPENSIVE_LIMIT = 120
EXPENSIVE_WINDOW = 10.0

# The access log is a copy of the request line, and the first navigation carries
# the launch token as ``?token=``. Strip the value so the only credential is not
# written to stdout (R-04) while the request itself is still logged.
_TOKEN_IN_LOG = re.compile(r"([?&]token=)[^&\s]*", re.IGNORECASE)

# An operator can pin the launch commands the form may run (F-01 "allowlist if
# practical"). When set — newline- or ``;;``-separated, matched as a substring or
# a regular expression — a `start` command must match one entry. Unset leaves the
# single-user behaviour: any command, now only reachable with the launch token.
ENV_START_ALLOWLIST = "CLICKTHROUGH_START_ALLOWLIST"

# The only artifact types served inline. Anything else — HTML, SVG, XML, a
# script — is sent as a download, so a crafted trace store cannot execute in
# the review origin (F-05). `image/svg+xml` is deliberately absent: an SVG can
# carry script.
SAFE_ARTIFACT_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "video/webm",
        "video/mp4",
        "text/plain",
        "application/json",
    }
)


def _csv(value: str) -> list[str]:
    """A comma- or newline-separated form field as a list of non-empty parts."""
    return [
        part.strip()
        for part in re.split(r"[,\n]", value or "")
        if part.strip()
    ]


def _start_command_allowed(command: str) -> bool:
    """Whether a launcher start command matches the operator's allowlist.

    Unset means no allowlist (the historical single-user default); set means a
    command must be a substring of, or match the regular expression of, one
    entry. The token is the real gate (F-01); this is the "if practical"
    narrow-the-blast-radius option for a shared host.
    """
    raw = os.environ.get(ENV_START_ALLOWLIST, "").strip()
    if not raw:
        return True
    entries = [e.strip() for e in re.split(r"\n|;;", raw) if e.strip()]
    if not entries:
        return True
    target = command.strip()
    for entry in entries:
        if entry in target:
            return True
        try:
            if re.search(entry, target):
                return True
        except re.error:
            continue
    return False


class _ReviewServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address,
        handler,
        store: TraceStore,
        default_scenario,
        frontend: str = "v1",
        token: str | None = None,
    ):
        self.store = store
        self.default_scenario = default_scenario
        # The per-launch credential (F-01). Generated when not supplied so a
        # test can pin one; `serve()` always generates and prints it.
        self.auth_token = token or secrets.token_urlsafe(24)
        # A sliding window over the gated GET routes (N-04). Guarded because a
        # threaded server serves concurrent requests.
        self._expensive_lock = threading.Lock()
        self._expensive_times: deque[float] = deque()
        # ``v1`` is the server-rendered interface the tests exercise. The CLI and
        # the desktop shell ask for ``v1.2``, the Programs · Desktop interface in
        # ``Frontend v1.2``; the legacy implementation stays in ``Frontend v1``.
        self.frontend = frontend
        # Runs started from the form take minutes, so they run on background
        # threads behind this registry and never inside a request. It lives on
        # the server because it is per-process state, and it is the only way the
        # page can know a run that has not written a trace yet exists at all.
        self.jobs = RunJobs()
        self.ready_timeout = 90.0
        # Finding ids the server has actually served, mapped to their tenant.
        # ``store.find_finding`` covers run-level findings; a merged cross-run
        # finding is assembled in memory by the pipeline, so this index is what
        # lets a label for one resolve to the right tenant.
        self.findings_index: dict[str, str] = {}
        super().__init__(address, handler)

    def allow_expensive(self) -> bool:
        """Whether one of the store-reading routes may run right now (N-04)."""
        now = time.monotonic()
        cutoff = now - EXPENSIVE_WINDOW
        with self._expensive_lock:
            while self._expensive_times and self._expensive_times[0] < cutoff:
                self._expensive_times.popleft()
            if len(self._expensive_times) >= EXPENSIVE_LIMIT:
                return False
            self._expensive_times.append(now)
            return True


class _Handler(BaseHTTPRequestHandler):
    server_version = f"AgenticUXTester/{__version__}"
    protocol_version = "HTTP/1.1"

    # -- request guards ---------------------------------------------------

    def _discard_body(self) -> None:
        """Read and drop a refused request's body before closing.

        A refused POST that leaves its body unread makes the socket close with
        data still queued, which on Windows sends a reset and can discard the
        error response the client was supposed to read. Bounded so a huge
        declared length is not read whole.
        """
        if self.command not in ("POST", "PUT", "PATCH", "DELETE"):
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return
        remaining = min(max(length, 0), MAX_FORM_BYTES)
        while remaining > 0:
            try:
                chunk = self.rfile.read(min(remaining, 65536))
            except OSError:
                return
            if not chunk:
                return
            remaining -= len(chunk)

    def _request_allowed(self) -> bool:
        """Refuse a request that did not come from this server's own origin.

        Bound to loopback is not enough. A page on any site can POST a form to
        127.0.0.1, and a hostile name can be rebound to 127.0.0.1 after the
        browser resolves it. The Host header defeats the second; the Origin
        (or, when a browser omits it, Referer) header defeats the first. A
        command-line client sends neither, which is why their absence is
        allowed — CSRF is a browser behaviour.
        """
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in hosts:
            self._discard_body()
            self.close_connection = True
            self._json(
                HTTPStatus.MISDIRECTED_REQUEST,
                {"error": "unexpected Host header"},
            )
            return False
        if self.command not in ("POST", "PUT", "PATCH", "DELETE"):
            return True
        allowed = {f"http://{name}" for name in hosts}
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            if origin.rstrip("/").lower() not in allowed:
                self._discard_body()
                self.close_connection = True
                self._json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "cross-origin request refused"},
                )
                return False
            return True
        referer = (self.headers.get("Referer") or "").strip()
        if referer:
            parts = urllib.parse.urlsplit(referer)
            if f"{parts.scheme}://{parts.netloc}".lower() not in allowed:
                self._discard_body()
                self.close_connection = True
                self._json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "cross-origin request refused"},
                )
                return False
        return True

    # -- token (F-01) -----------------------------------------------------

    def _csp_nonce(self) -> str:
        """This response's CSP nonce, generated once and reused."""
        nonce = getattr(self, "_nonce_value", None)
        if nonce is None:
            nonce = secrets.token_urlsafe(16)
            self._nonce_value = nonce
        return nonce

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == TOKEN_COOKIE:
                return value
        return ""

    def _presented_token(self) -> tuple[str, str]:
        """The token a request carries, and where it came from.

        Header first (a command-line or Electron client), then the query string
        (the one-time entry that sets the cookie), then the cookie the server
        issued to the browser after that entry.
        """
        header = (self.headers.get(TOKEN_HEADER) or "").strip()
        if header:
            return header, "header"
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        values = query.get("token")
        if values and values[0]:
            return values[0], "query"
        cookie = self._cookie_token()
        if cookie:
            return cookie, "cookie"
        return "", ""

    def _accept_token(self) -> bool:
        """Whether this request presents the launch token.

        A valid token in the query string is also recorded so the browser gets a
        same-site, HttpOnly cookie: the first navigation opened with ``?token=``
        then authorises every asset and form post that follows, with no change to
        the page scripts. ``hmac.compare_digest`` avoids a timing oracle.
        """
        token, source = self._presented_token()
        valid = bool(token) and hmac.compare_digest(token, self.server.auth_token)
        if valid and source == "query" and self._cookie_token() != self.server.auth_token:
            self._issue_token_cookie = True
        return valid

    def _require_token(self) -> bool:
        """Refuse a gated request that did not present the token."""
        if self._accept_token():
            return True
        self._discard_body()
        self.close_connection = True
        self._json(
            HTTPStatus.UNAUTHORIZED,
            {"error": "a launch token is required; open the URL printed with READY"},
        )
        return False

    def _gated_get(self, path: str) -> bool:
        """Whether this GET reads the store or serves a data artifact.

        Beyond the data/artifact prefixes, every ``/run/...`` path reads the
        store: the legacy screens render a trace, the v1.2 redirect resolves the
        run id against it, and ``replay.zip``/``replay.gif`` carry the whole
        evidence bundle (R-02). Gating the whole prefix closes the replay gap in
        the default interface and the legacy run pages in one place.
        """
        if any(
            path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?")
            for prefix in API_PREFIXES
        ):
            return True
        return path == "/run" or path.startswith("/run/")

    def _gated_v1_page(self, path: str) -> bool:
        """Whether a legacy v1 page renders store or configuration data (R-01).

        With ``--frontend v1`` these pages are built server-side from the store
        or the model configuration, so they are data routes just as much as
        ``/data.json``. The v1.2 interface serves static shells for the same
        addresses (and fetches its data through the gated routes), so this only
        applies when the legacy frontend is selected.
        """
        if self.server.frontend != "v1":
            return False
        if path in (
            "/",
            "/runs",
            "/new",
            "/welcome",
            "/calibration",
            "/settings",
            "/setup",
            "/watch",
        ):
            return True
        return (
            path.startswith("/settings/")
            or path.startswith("/project/")
            or path.startswith("/bundle/")
        )

    def end_headers(self) -> None:  # noqa: N802 (http.server API)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        # ``no-referrer`` makes Chromium send ``Origin: null`` on same-origin
        # form posts, which the CSRF guard rightly refuses. ``same-origin``
        # still sends nothing to other sites.
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            _CSP_TEMPLATE.format(nonce=self._csp_nonce()),
        )
        if getattr(self, "_issue_token_cookie", False):
            self.send_header(
                "Set-Cookie",
                f"{TOKEN_COOKIE}={self.server.auth_token}; Path=/; HttpOnly; SameSite=Strict",
            )
        super().end_headers()

    # -- verbs ------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        # A keep-alive connection serves several requests on one handler, so the
        # per-response nonce and cookie flag are reset at the start of each.
        self._nonce_value = None
        self._issue_token_cookie = False
        if not self._request_allowed():
            return
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        path = parsed.path.rstrip("/") or "/"

        if self._gated_get(path) or self._gated_v1_page(path):
            # Data, artifact, replay and legacy store-rendering routes need the
            # launch token, and are rate limited so a hostile page cannot burn
            # CPU on store walks (N-04, R-01, R-02). The first navigation's
            # ``?token=`` is accepted here too, so it still bootstraps the
            # cookie every later request carries.
            if not self._require_token():
                return
            if not self.server.allow_expensive():
                self.close_connection = True
                self._json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {"error": "too many requests; slow down"},
                )
                return
        else:
            # A normal page GET still honours a ``?token=`` so the very first
            # navigation sets the cookie the gated routes then accept.
            self._accept_token()

        if self.server.frontend == "v1.2" and self._v12(path, query):
            return

        if path == "/":
            # ``serve --scenario X`` is a convenience for opening one report;
            # everything else lands on the workspace.
            if self.server.default_scenario:
                self._redirect("/run/" + urllib.parse.quote(self.server.default_scenario, safe=""))
                return
            # Offered once, and only to somebody who has nothing to look at. A
            # returning person with runs in front of them is past this, and a
            # redirect they cannot get out of is how a first-run flow becomes a
            # nuisance.
            if self._should_welcome():
                self._redirect("/welcome")
                return
            self._projects()
            return
        if path == "/runs":
            # The flat list, kept reachable: it is the same runs without the
            # grouping, and it was the home page until projects existed.
            self._runs()
            return
        if path.startswith("/project/"):
            self._project(urllib.parse.unquote(path[len("/project/") :]), query)
            return
        if path == "/new":
            self._new()
            return
        if path == "/welcome":
            self._welcome()
            return
        if path.startswith("/bundle/"):
            self._bundle(urllib.parse.unquote(path[len("/bundle/") :]))
            return
        if path == "/calibration":
            self._calibration()
            return
        if path == "/settings" or path.startswith("/settings/"):
            parts = path.split("/")
            self._settings(query, parts[2] if len(parts) > 2 and parts[2] else "key")
            return
        if path == "/setup":
            # Kept working: the page was called Setup until the header was
            # given tabs somebody could read, and a bookmarked address should
            # not stop working because a word changed.
            self._redirect("/settings" + ("?" + parsed.query if parsed.query else ""))
            return
        if path.startswith("/run/"):
            # `/run/<id>` is the overview and `/run/<id>/<screen>` the rest of
            # them. Split before unquoting, so a percent-encoded slash inside an
            # id cannot be read as a screen boundary.
            parts = path[len("/run/") :].split("/")
            target = urllib.parse.unquote(parts[0])
            screen = urllib.parse.unquote(parts[1]) if len(parts) > 1 and parts[1] else "overview"
            if screen in REPLAY_SCREENS:
                self._replay(target, screen)
                return
            if screen not in SCREEN_SECTIONS:
                self._error_page(
                    HTTPStatus.NOT_FOUND,
                    "No such screen",
                    f"{screen!r} is not a screen of a run. Try one of "
                    + ", ".join(label for _, label, _ in RUN_SCREENS)
                    + ".",
                )
                return
            self._run(target, screen)
            return
        if path == "/report":
            self._report(self._scenario_arg(query))
            return
        if path == "/data.json":
            self._data(self._scenario_arg(query))
            return
        if path == "/analysis.md":
            self._analysis(query)
            return
        if path == "/artifact":
            self._artifact((query.get("ref") or [""])[0])
            return
        if path.startswith("/fonts/"):
            self._font(path[len("/fonts/") :])
            return
        if path == "/watch":
            self._watch((query.get("run") or [""])[0])
            return
        if path == "/watch.json":
            self._watch_data((query.get("run") or [""])[0])
            return
        if path == "/health":
            self._json(HTTPStatus.OK, {"ok": True})
            return
        self._error_page(HTTPStatus.NOT_FOUND, "No such route", f"Nothing is served at {path!r}.")

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        self._nonce_value = None
        self._issue_token_cookie = False
        if not self._request_allowed():
            return
        # Every state change — the launcher, the settings/key write (N-01/N-02),
        # labels, bundles — is bound to the launch token. A local process or a
        # rebound page with no token cannot reach any of them.
        if not self._require_token():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/label":
            self._label()
            return
        if path == "/welcome":
            self._leave_welcome()
            return
        if path == "/bundle":
            self._create_bundle()
            return
        if path.startswith("/bundle/"):
            self._change_bundle(urllib.parse.unquote(path[len("/bundle/") :]))
            return
        if path == "/new":
            self._create_run()
            return
        if path in ("/settings", "/setup"):
            self._save_setup()
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "no such route"})

    # -- routes -----------------------------------------------------------

    def _scenario_arg(self, query: dict[str, list[str]]) -> str | None:
        """The scenario a report route names, validated before it is joined.

        The value arrives from the query string, so ``..``, a separator, or a
        drive-absolute path is refused here as well as in the store and the
        application layer (F-03). An invalid id is treated as "no scenario",
        which the callers answer with a 400 rather than a file read.
        """
        values = query.get("scenario")
        if values and values[0]:
            candidate = values[0]
            return candidate if _is_simple_name(candidate) else None
        return self.server.default_scenario

    def _analysis(self, query: dict[str, list[str]]) -> None:
        """One run's analysis as Markdown, for a person or for another agent.

        Served, not only written to the store, because the whole point of it is
        to be pasted into a coding session — and fetching it is how the copy
        button on a page gets hold of the text.

        ``run`` picks one agent of a batch; without it the first is described,
        which is what a single-agent run has anyway. The body is the same
        whichever tool reads it.
        """
        from .markdown import prompt as render_prompt

        scenario_id = self._scenario_arg(query) or (query.get("run") or [None])[0]
        if not scenario_id:
            self._error_page(
                HTTPStatus.BAD_REQUEST,
                "No run given",
                "Pass ?run=<scenario id> to say which run to write up.",
            )
            return
        try:
            blob = run_blob(self.server.store, scenario_id)
        except RunNotFound:
            self._error_page(
                HTTPStatus.NOT_FOUND,
                "No such run",
                f"Nothing in the trace store answers to {scenario_id}.",
            )
            return
        wanted = (query.get("runid") or [""])[0]
        chosen = next(
            (r for r in blob.get("runs") or [] if r.get("id") == wanted), None
        )
        text = render_prompt(
            blob,
            chosen,
            screens=lambda ref: self.server.store.read_artifact(ref, ""),
        )
        self._markdown(HTTPStatus.OK, text)

    def _projects(self) -> None:
        """Every application that has been run against, most recently active first."""
        watching = watch_payload(self.server.store)["watching"]
        grouped = projects(self.server.store, self.server.jobs)
        self._html(HTTPStatus.OK, render_projects(grouped, watching=watching))

    def _project(self, project_id: str, query: dict | None = None) -> None:
        """One application and its runs.

        The id is derived from the target, so it is not a name anything can
        look up — it is recomputed from the runs that exist and matched. An id
        that matches nothing is a 404, not an empty page: a page that looks
        like a project and holds no runs is a worse answer than saying so.
        """
        if not _is_simple_name(project_id):
            self._error_page(
                HTTPStatus.NOT_FOUND, "No such project", f"{project_id} is not a project id."
            )
            return
        found = find(projects(self.server.store, self.server.jobs), project_id)
        if found is None:
            self._error_page(
                HTTPStatus.NOT_FOUND,
                "No such project",
                "No run has been pointed at that application.",
            )
            return
        watching = watch_payload(self.server.store)["watching"]
        query = query or {}
        notice = ""
        if query.get("bundled"):
            notice = "The bundle was saved."
        elif query.get("bundle_error") == "name":
            notice = "A bundle needs a name."
        elif query.get("bundle_error") == "none":
            notice = "Tick at least one run before bundling."
        self._html(
            HTTPStatus.OK,
            render_project(
                found,
                watching=watching,
                bundles=bundles_for(self.server.store, found.key),
                notice=notice,
            ),
        )

    def _runs(self) -> None:
        rows = runs_index(self.server.store, self.server.jobs)
        watching = watch_payload(self.server.store)["watching"]
        self._html(HTTPStatus.OK, render_runs(rows, watching=watching))

    def _new(self) -> None:
        self._html(HTTPStatus.OK, render_new(extras=self._extras()))

    def _should_welcome(self) -> bool:
        """Whether to send the projects route to the welcome instead.

        Two conditions, both required: the flow has not been seen, and there is
        nothing to look at yet. Either one on its own is wrong — the first alone
        would hide somebody's own work behind a welcome screen, and the second
        alone would announce a first run to a person who has forty.
        """
        if onboarding.is_done():
            return False
        # The index, not `runs_index`: the question is only whether anything is
        # here, and `runs_index` resolves a thumbnail per row by walking each
        # run's steps. Asking it here would do that work twice on every landing
        # page, since the projects route asks it again a line later.
        return not self.server.store.history()

    def _welcome(self) -> None:
        """The way in, for somebody who has not been shown it. §2.10."""
        self._html(
            HTTPStatus.OK,
            render_welcome(welcome_info(self.server.store)),
        )

    def _leave_welcome(self) -> None:
        """Record the flow as seen, or ask for it again.

        Two actions, one endpoint: both are about whether the introduction has
        been seen, and a second route for the second one would be a second place
        for the same fact to be written.
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_FORM_BYTES:
            self.close_connection = True
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "form too large"})
            return
        raw = self.rfile.read(length) if length else b""
        form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
        if (form.get("action") or [""])[0] == "reset":
            onboarding.reset()
            self._redirect("/welcome")
            return
        onboarding.mark_done(utc_now())
        self._redirect("/")

    def _calibration(self) -> None:
        """What the labels say about the model's confidence. §7."""
        self._html(HTTPStatus.OK, render_calibration(calibration_info(self.server.store)))

    # -- bundles ----------------------------------------------------------

    def _bundle(self, bundle_id: str) -> None:
        store = self.server.store
        wanted = next((b for b in store.load_bundles() if b.id == bundle_id), None)
        if wanted is None:
            self._error_page(
                HTTPStatus.NOT_FOUND,
                "No such bundle",
                f"{bundle_id!r} is not a bundle in the store.",
            )
            return
        project = next(
            (p for p in projects(store, self.server.jobs) if p.key == wanted.project_key),
            None,
        )
        self._html(
            HTTPStatus.OK,
            render_bundle(bundle_view(store, wanted), project),
        )

    def _create_bundle(self) -> None:
        """Make a bundle from the ticked runs of one application.

        POST rather than GET for the same reason the launcher is: it writes to
        the store, and a link that does that can be fired by anything that can
        put an image on a page.
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_FORM_BYTES:
            self.close_connection = True
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "form too large"})
            return
        raw = self.rfile.read(length) if length else b""
        # Read from the body, never the query string: this writes to the store,
        # and a GET that does that can be fired by an image tag on any page.
        form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
        name = str((form.get("name") or [""])[0]).strip()
        project_id = str((form.get("project_id") or [""])[0])
        run_ids = [str(v) for v in form.get("run") or []]

        # The key is looked up rather than posted: it is a folder path, and a
        # path in a form field is a path this module would have had to render.
        project = find(projects(self.server.store, self.server.jobs), project_id)
        if project is None:
            self._error_page(
                HTTPStatus.NOT_FOUND,
                "No such project",
                "No run has been pointed at that application.",
            )
            return

        if not name:
            self._redirect(f"/project/{project_id}?bundle_error=name")
            return
        if not run_ids:
            self._redirect(f"/project/{project_id}?bundle_error=none")
            return

        create_bundle(
            self.server.store,
            name=name,
            project_key=project.key,
            run_ids=run_ids,
        )
        self._redirect(f"/project/{project_id}?bundled=1")

    def _change_bundle(self, rest: str) -> None:
        bundle_id, _, action = rest.partition("/")
        if action != "delete":
            self._json(HTTPStatus.NOT_FOUND, {"error": "no such route"})
            return
        store = self.server.store
        wanted = next((b for b in store.load_bundles() if b.id == bundle_id), None)
        if wanted is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": f"unknown bundle {bundle_id!r}"})
            return
        store.delete_bundle(bundle_id)
        project = next(
            (p for p in projects(store, self.server.jobs) if p.key == wanted.project_key),
            None,
        )
        self._redirect(f"/project/{project.id}" if project else "/")

    def _settings(
        self, query: dict[str, list[str]] | None = None, screen: str = "key"
    ) -> None:
        query = query or {}
        # Calibration is a tab here and a page elsewhere. A direct address for
        # it under /settings would be a second URL for one screen, so it goes
        # to the one that exists.
        if screen == "calibration":
            self._redirect("/calibration")
            return
        notice = ""
        if query.get("saved"):
            notice = "Your settings are stored and took effect immediately."
        elif query.get("cleared"):
            notice = (
                "The stored key has been removed. An exported environment "
                "variable, if there is one, is untouched and still in use."
            )
        self._html(
            HTTPStatus.OK, render_setup(setup_info(), notice=notice, screen=screen)
        )

    # -- v1.2 desktop interface -------------------------------------------

    def _v12(self, path: str, query: dict[str, list[str]]) -> bool:
        """Serve the Programs · Desktop interface, or hand back to the old routes."""
        if path == "/update.json":
            from ..updates import status

            self._json(HTTPStatus.OK, status())
            return True
        if path in ("/", "/index.html"):
            self._static("index.html")
            return True
        if path in ("/run.html", "/settings.html", "/license.html", "/new.html"):
            self._static(path.lstrip("/"))
            return True
        if path == "/license":
            self._redirect("/license.html")
            return True
        if path == "/new":
            self._redirect("/new.html")
            return True
        if path == "/js/data.js":
            from .frontend_v12 import data_js

            try:
                body = data_js(self.server.store, self.server.jobs).encode("utf-8")
            except Exception as exc:  # noqa: BLE001 — an empty workspace beats a dead app
                print(f"v1.2 data failed: {type(exc).__name__}: {exc}")
                body = b"window.CT_DATA = {projects: [], scenarios: {}};\n"
            self._bytes(body, "application/javascript; charset=utf-8")
            return True
        if path == "/js/app.js" or path.startswith("/assets/"):
            self._static(path.lstrip("/"))
            return True
        if path in ("/settings", "/setup"):
            suffix = (
                "?" + urllib.parse.urlencode(query, doseq=True) if query else ""
            )
            self._redirect("/settings.html" + suffix)
            return True
        if path == "/runs":
            self._redirect("/index.html#runs")
            return True
        if path.endswith("/replay.zip") or path.endswith("/replay.gif"):
            # The replay bundle belongs to the old /run handler; do not treat it
            # as a run page and redirect it away.
            return False
        if path == "/run" or path.startswith("/run/"):
            parts = path[len("/run/") :].split("/") if path.startswith("/run/") else []
            target = urllib.parse.unquote(parts[0]) if parts else ""
            if not target:
                self._redirect("/index.html")
                return True
            try:
                scenario_id = resolve_scenario_id(
                    self.server.store, target, self.server.jobs
                )
            except RunNotFound:
                self._error_page(
                    HTTPStatus.NOT_FOUND,
                    "No such run",
                    f"{target!r} is not a run in the store.",
                )
                return True
            screen = urllib.parse.unquote(parts[1]) if len(parts) > 1 and parts[1] else ""
            suffix = "#" + screen if screen in ("overview", "findings", "playback", "attacks") else ""
            self._redirect(
                "/run.html?scenario=" + urllib.parse.quote(scenario_id, safe="") + suffix
            )
            return True
        if path.startswith("/project/") or path in ("/welcome", "/watch", "/calibration") or path.startswith("/bundle/"):
            self._redirect("/index.html")
            return True
        return False

    def _static(self, relative: str) -> None:
        root = frontend_dir().resolve()
        normalised = relative.replace("\\", "/")
        if normalised.startswith("/") or ".." in normalised.split("/"):
            self._error_page(HTTPStatus.BAD_REQUEST, "Refused", "The path escapes the front end.")
            return
        try:
            target = (root / normalised).resolve()
        except (OSError, ValueError):
            self._error_page(HTTPStatus.NOT_FOUND, "Not found", relative)
            return
        if (target != root and root not in target.parents) or not target.is_file():
            self._error_page(HTTPStatus.NOT_FOUND, "Not found", relative)
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        self._bytes(target.read_bytes(), content_type)

    def _bytes(self, body: bytes, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _replay(self, run_id: str, what: str) -> None:
        """A replay of one run, as a portable zip or an animated GIF."""
        from ..replay import ReplayUnavailable, build_gif, build_zip

        try:
            scenario_id = resolve_scenario_id(self.server.store, run_id, self.server.jobs)
        except RunNotFound:
            self._error_page(
                HTTPStatus.NOT_FOUND,
                "No such run",
                f"{run_id!r} is not a run in the store.",
            )
            return
        try:
            if what == "replay.zip":
                data, name = build_zip(self.server.store, scenario_id)
                self._download(data, name, "application/zip")
            else:
                data, name = build_gif(self.server.store, scenario_id)
                self._download(data, name, "image/gif")
        except ReplayUnavailable as exc:
            self._error_page(HTTPStatus.CONFLICT, "No replay", str(exc))

    def _run(self, run_id: str, screen: str = "overview") -> None:
        """One screen of one run batch, and its state right now."""
        store = self.server.store
        jobs = self.server.jobs
        try:
            scenario_id = run_id if jobs.get(run_id) is not None else resolve_scenario_id(
                store, run_id, jobs
            )
        except RunNotFound:
            self._error_page(
                HTTPStatus.NOT_FOUND, "No such run", f"{run_id!r} is not a run in the store."
            )
            return

        job = jobs.get(scenario_id)
        live = build_live(store, scenario_id)
        try:
            blob = run_blob(store, scenario_id)
        except RunNotFound:
            # A run that failed to start wrote no scenario and no trace. The job
            # is the only record of it, and it is enough to say what happened.
            if job is None:
                self._error_page(
                    HTTPStatus.NOT_FOUND,
                    "No such run",
                    f"{scenario_id!r} is not a run in the store.",
                )
                return
            self._html(
                HTTPStatus.OK,
                render_run(
                    None,
                    {"id": scenario_id, "goal": job.goal, "folder": job.folder},
                    live=live,
                    job=job.snapshot(),
                    screen=screen,
                ),
            )
            return
        except Exception as exc:  # noqa: BLE001 — surfaced rather than crashing
            self._error_page(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "This run could not be rendered",
                f"{type(exc).__name__}: {exc}",
            )
            return

        meta = self._row_meta(scenario_id)
        tenant = (blob.get("scenario") or {}).get("tenant_id", "")
        for finding in blob.get("findings") or []:
            self.server.findings_index[str(finding.get("id"))] = tenant
        try:
            self._html(
                HTTPStatus.OK,
                render_run(
                    blob,
                    meta,
                    live=live,
                    job=(job.snapshot() if job else None),
                    screen=screen,
                ),
            )
        except Exception as exc:  # noqa: BLE001 — a render fault is shown, not fatal
            self._error_page(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "This run could not be rendered",
                f"{type(exc).__name__}: {exc}",
            )

    def _row_meta(self, scenario_id: str) -> dict[str, Any]:
        try:
            return run_meta(self.server.store, scenario_id, self.server.jobs)
        except RunNotFound:
            return {"id": scenario_id}

    def _extras(self) -> dict[str, bool]:
        from ..model.config import available as model_available
        from ..runapp import browser_available

        return {
            "browser_present": browser_available(),
            "model_present": model_available(),
            "key_configured": model_configured(),
        }

    def _save_setup(self) -> None:
        """Store a key, or forget the stored one. POST-only, never in a query.

        A key in a URL would end up in a log and in the browser's history, which
        is the one place a credential must never be, so this is a form body and
        nothing else. The page never receives the key back: it is re-rendered
        from the stored settings, which exposes a fingerprint and a source.
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_FORM_BYTES:
            self.close_connection = True
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "form too large"})
            return
        raw = self.rfile.read(length) if length else b""
        form = urllib.parse.parse_qs(
            raw.decode("utf-8", "replace"), keep_blank_values=True
        )

        def field(name: str) -> str:
            values = form.get(name)
            return values[0].strip() if values and values[0].strip() else ""

        def offered(name: str) -> str | None:
            """The field's value, or None when the form did not carry it.

            A settings page offers one field and the store can hold four; the
            three it does not ask about must survive the one it does.
            """
            values = form.get(name)
            return values[0].strip() if values else None

        if field("action") == "clear":
            clear_model_settings()
            from .frontend_v12 import invalidate

            invalidate()
            self._redirect("/settings?cleared=1")
            return

        error = save_model_settings(
            key=field("key"),
            model=offered("model"),
            effort=offered("effort"),
            base_url=offered("base_url"),
            provider=offered("provider"),
        )
        if error:
            if field("ui") == "v1.2":
                self._redirect(
                    "/settings.html?error=" + urllib.parse.quote(error, safe="")
                )
                return
            self._html(
                HTTPStatus.BAD_REQUEST,
                render_setup(setup_info(), error=error),
            )
            return
        from .frontend_v12 import invalidate

        invalidate()
        self._redirect("/settings?saved=1")

    def _create_run(self) -> None:
        """Start a run from the launcher form.

        The start command is a shell command run on this machine, so it is read
        from the request **body** and never from the query string: a GET that
        started a process could be fired by an image tag or a link on any page
        the browser loads, and this server has no authentication to stop it. For
        the same reason there is nothing here that runs anything which is not a
        run — the only thing this endpoint can start is the folder-and-goal path
        (§2.1).
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_FORM_BYTES:
            self.close_connection = True
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "form too large"})
            return
        raw = self.rfile.read(length) if length else b""
        form = urllib.parse.parse_qs(
            raw.decode("utf-8", "replace"), keep_blank_values=True
        )

        def field(name: str, default: str = "") -> str:
            values = form.get(name)
            return values[0].strip() if values and values[0].strip() else default

        folder = field("folder")
        goal = field("goal")
        start = field("start") or None
        label = field("label", "local")
        watch = bool(form.get("watch"))
        dry_run = bool(form.get("dry_run"))
        # One declaration per line. Blank lines are dropped rather than passed
        # on, because an empty declaration would name the root screen.
        sanctioned = [
            line.strip()
            for line in (field("sanctioned") or "").splitlines()
            if line.strip()
        ]
        try:
            agents = int(field("agents", "3"))
        except ValueError:
            agents = 3
        agents = max(1, min(agents, MAX_AGENTS))
        run_type = field("run_type", "comprehension")
        objective_class = field("objective_class")
        allowed_hosts = _csv(field("allowed_hosts"))
        forbidden_actions = _csv(field("forbidden_actions"))
        try:
            rate_limit = max(0, int(field("rate_limit", "0")))
        except ValueError:
            rate_limit = 0
        knowledge_mode = field("knowledge_mode", "black")
        success_text = field("success_text")
        attest = field("attest")
        attest_statement = field("attest_statement")
        credentials_ref = field("credentials_ref")
        production = bool(form.get("production"))
        values = {
            "folder": folder,
            "goal": goal,
            "start": field("start"),
            "label": label,
            "agents": agents,
            "watch": watch,
            "dry_run": dry_run,
            "sanctioned": field("sanctioned"),
            "run_type": run_type,
            "objective_class": objective_class,
            "allowed_hosts": field("allowed_hosts"),
            "forbidden_actions": field("forbidden_actions"),
            "rate_limit": rate_limit,
            "knowledge_mode": knowledge_mode,
            "success_text": success_text,
            "attest": attest,
            "attest_statement": attest_statement,
            "credentials_ref": credentials_ref,
            "production": production,
        }

        error = self._validate(folder, goal, start)
        if not error and start and not _start_command_allowed(start):
            error = (
                "That start command is not on this server's allowlist "
                f"({ENV_START_ALLOWLIST}). Nothing was started."
            )
        if not error and run_type == "adversarial":
            # Refused here rather than in the run, for the same reason the key
            # is: a launch that fails after the application is up reads as the
            # application breaking, and this is a declaration the person can
            # make on the form (§16.1).
            if not attest:
                error = (
                    "An attack run needs an attestation signer: the declaration "
                    "that you own or are authorised to test the target."
                )
            elif not objective_class:
                error = (
                    "An attack run needs an objective class, so the attempt is "
                    "reportable against a frozen taxonomy."
                )
            elif not success_text:
                error = (
                    "An attack run needs a success condition the harness can check "
                    "— the text or address that means the objective held. Without "
                    "one, nothing can be replayed and no finding can be validated."
                )
        if not error and not model_configured():
            # Caught here rather than in the run: without a key the application
            # would start and then every agent would fail at its first decision,
            # which reads as the application breaking.
            error = (
                "No API key is set, so a run cannot start. Add one in Settings; a run "
                "drives a real model, and the model is what decides where to click."
            )
        if error:
            self._html(
                HTTPStatus.BAD_REQUEST,
                render_new(values=values, error=error, extras=self._extras()),
            )
            return

        from ..runapp import scenario_for

        try:
            scenario = scenario_for(
                folder=folder,
                goal=goal,
                label=label,
                sanctioned=sanctioned,
                run_type=run_type,
                objective_class=objective_class,
                knowledge_mode=knowledge_mode,
                allowed_hosts=allowed_hosts,
                forbidden_actions=forbidden_actions,
                rate_limit=rate_limit,
                attest=attest,
                attest_statement=attest_statement,
                success_text=success_text,
                production=production,
                credentials_ref=credentials_ref,
            )
        except ValueError as exc:
            self._html(
                HTTPStatus.BAD_REQUEST,
                render_new(values=values, error=str(exc), extras=self._extras()),
            )
            return
        jobs = self.server.jobs
        if not jobs.is_active(scenario.id):
            jobs.submit(
                self.server.store,
                scenario,
                folder=folder,
                start=start,
                agents=agents,
                watch=watch,
                ready_timeout=self.server.ready_timeout,
                dry_run=dry_run,
            )
        # 303 so a reload of the run page does not submit the form again; the run
        # page follows it as it is written.
        self._redirect("/run/" + urllib.parse.quote(scenario.id, safe=""))

    def _validate(self, folder: str, goal: str, start: str | None) -> str:
        # The messages name the field rather than repeat the value: the value is
        # echoed in the form above, and this text is our copy, which the §8.1
        # word guard scans (a Windows folder path would otherwise trip it).
        from pathlib import Path

        if not folder:
            return "Choose the application folder."
        path = Path(folder).expanduser()
        if not path.is_dir():
            return "That folder is not a directory on this machine."
        if not goal:
            return "State a goal for the agents to attempt."
        if not start and not any(
            (path / name).is_file() for name in ("index.html", "index.htm")
        ):
            return (
                "That folder has no index.html, so give a start command — how to "
                "bring the application up."
            )
        return ""

    def _redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _watch(self, run_id: str) -> None:
        """The live listing, or one run's live view when ``?run=`` is given."""
        if not run_id:
            self._html(HTTPStatus.OK, render_watch(watch_payload(self.server.store)))
            return
        payload = live_payload(self.server.store, run_id)
        if payload is None:
            self._error_page(
                HTTPStatus.NOT_FOUND,
                "No such run",
                f"{run_id!r} is not a run in the store.",
            )
            return
        self._html(HTTPStatus.OK, render_live(payload))

    def _watch_data(self, run_id: str) -> None:
        """The same data the live view polls, as JSON."""
        if not run_id:
            self._json(HTTPStatus.OK, watch_payload(self.server.store))
            return
        payload = live_payload(self.server.store, run_id)
        if payload is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": f"no such run {run_id!r}"})
            return
        self._json(HTTPStatus.OK, payload)

    def _report(self, scenario_id: str | None) -> None:
        blob = self._blob(scenario_id)
        if blob is None:
            return
        try:
            self._html(HTTPStatus.OK, render_report(blob))
        except Exception as exc:  # noqa: BLE001 — a render fault is shown, not fatal
            self._error_page(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "Report could not be rendered",
                f"{type(exc).__name__}: {exc}",
            )

    def _data(self, scenario_id: str | None) -> None:
        blob = self._blob(scenario_id)
        if blob is None:
            return
        self._json(HTTPStatus.OK, blob)

    def _blob(self, scenario_id: str | None) -> dict[str, Any] | None:
        if not scenario_id:
            self._error_page(
                HTTPStatus.BAD_REQUEST,
                "No scenario given",
                "Pass ?scenario=<id>, or start the server with a scenario.",
            )
            return None
        try:
            blob = run_blob(self.server.store, scenario_id)
        except RunNotFound as exc:
            self._error_page(
                HTTPStatus.NOT_FOUND,
                "Run not available",
                f"{exc}: it is neither a scenario in the store nor one this server "
                "started.",
            )
            return None
        except Exception as exc:  # noqa: BLE001 — surfaced rather than crashing
            self._error_page(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "Could not build the report",
                f"{type(exc).__name__}: {exc}",
            )
            return None
        tenant = (blob.get("scenario") or {}).get("tenant_id", "")
        for finding in blob.get("findings") or []:
            self.server.findings_index[str(finding.get("id"))] = tenant
        return blob

    def _label(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_FORM_BYTES:
            self.close_connection = True
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"})
            return
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "body must be a JSON object"})
            return
        if not isinstance(payload, dict):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "body must be a JSON object"})
            return

        finding_id = payload.get("finding_id")
        verdict = payload.get("verdict")
        if not isinstance(finding_id, str) or not finding_id:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "finding_id is required"})
            return
        if verdict not in ALLOWED_VERDICTS:
            # §7: these labels are the calibration training stream, so only the
            # two allowed verdicts are accepted.
            self._json(
                HTTPStatus.BAD_REQUEST,
                {"error": "verdict must be one of " + ", ".join(ALLOWED_VERDICTS)},
            )
            return

        store = self.server.store
        tenant = None
        finding = store.find_finding(finding_id)
        if finding is not None:
            tenant = finding.tenant_id
        else:
            tenant = self.server.findings_index.get(finding_id)
        if tenant is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": f"unknown finding {finding_id!r}"})
            return

        store.save_label(
            Label(
                finding_id=finding_id,
                tenant_id=tenant,
                verdict=verdict,
                labelled_at=utc_now(),
                labeller="review-ui",
            )
        )
        self._json(
            HTTPStatus.OK,
            {"ok": True, "finding_id": finding_id, "verdict": verdict, "tenant_id": tenant},
        )

    def _font(self, name: str) -> None:
        """Serve a vendored typeface for the design system.

        The tokens name IBM Plex, and without these files the interface silently
        falls back to whatever the machine has — which is how a design system
        stops being one without anybody noticing. Served rather than inlined:
        they are the application's, and the *exported* report drops the
        `@font-face` rules so it stays a single self-contained file.

        Only the basename is honoured and only from the one directory, so a
        crafted name cannot walk out of it. Same reason as ``_artifact``: a ref
        served straight from disk without that check is a file-read primitive.
        """
        safe = Path(name).name
        target = Path(__file__).resolve().parent / "design" / "fonts" / safe
        if target.suffix != ".woff2" or not target.is_file():
            self._error_page(
                HTTPStatus.NOT_FOUND, "No such font", f"{name!r} is not a vendored font."
            )
            return
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "font/woff2")
        self.send_header("Content-Length", str(len(data)))
        # Immutable: the file is vendored and versioned with the code, so a
        # cached copy can never be stale.
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.end_headers()
        self.wfile.write(data)

    def _artifact(self, ref: str) -> None:
        target = self._safe_artifact_path(ref)
        if target is None:
            self._error_page(
                HTTPStatus.BAD_REQUEST,
                "Refused",
                "The ref is missing, absolute, or escapes the store root.",
            )
            return
        if not target.is_file():
            self._error_page(HTTPStatus.NOT_FOUND, "No such artifact", f"{ref!r} is not in the store.")
            return

        data = target.read_bytes()
        guessed = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        # Only passive types are served inline. Everything else — HTML, SVG,
        # XML, a script — is delivered as an opaque attachment so a crafted
        # trace store cannot execute in the review origin (F-05).
        inline = guessed in SAFE_ARTIFACT_TYPES
        content_type = guessed if inline else "application/octet-stream"
        if inline and (
            content_type.startswith("text/") or content_type == "application/json"
        ):
            content_type += "; charset=utf-8"

        total = len(data)
        start, end = 0, max(total - 1, 0)
        status = HTTPStatus.OK
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            spec = range_header[len("bytes=") :].split(",")[0].strip()
            first, _, last = spec.partition("-")
            try:
                if first:
                    start = int(first)
                if last:
                    end = int(last)
            except ValueError:
                self._error_page(HTTPStatus.BAD_REQUEST, "Bad range", range_header)
                return
            if start >= total or start > end:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            end = min(end, total - 1)
            status = HTTPStatus.PARTIAL_CONTENT

        chunk = data[start : end + 1]
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if not inline:
            self.send_header(
                "Content-Disposition",
                'attachment; filename="' + Path(target).name.replace('"', "") + '"',
            )
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(chunk)

    def _safe_artifact_path(self, ref: str) -> Path | None:
        """Resolve a store-relative ref, refusing anything that escapes the root.

        Path traversal matters here: without this check, ``ref=../../etc/passwd``
        would serve any file the process can read.
        """
        if not ref:
            return None
        normalised = ref.replace("\\", "/")
        if normalised.startswith("/") or normalised.startswith("~"):
            return None
        if Path(normalised).is_absolute() or (len(normalised) > 1 and normalised[1] == ":"):
            return None
        if any(part in ("", ".", "..") for part in normalised.split("/")):
            return None

        root = self.server.store.root.resolve()
        try:
            target = (root / normalised).resolve()
        except (OSError, ValueError):
            # A ref carrying a decoded NUL raises ValueError, not OSError; treat
            # it as a refused path rather than a crashed handler (R-03 class).
            return None
        if target != root and root not in target.parents:
            return None
        return target

    # -- responses --------------------------------------------------------

    def _download(self, data: bytes, name: str, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header(
            "Content-Disposition",
            'attachment; filename="' + name.replace('"', "") + '"',
        )
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _html(self, status: HTTPStatus, document: str) -> None:
        # Stamp every server-rendered <script> with this response's nonce so the
        # page keeps working after `'unsafe-inline'` was removed from script-src
        # (F-05). The document is ours; the trace data inside it is still data.
        nonce = self._csp_nonce()
        document = re.sub(
            r"<script(?![^>]*\bnonce=)",
            f'<script nonce="{nonce}"',
            document,
            flags=re.IGNORECASE,
        )
        body = document.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: HTTPStatus, payload: Any) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _markdown(self, status: HTTPStatus, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _error_page(self, status: HTTPStatus, title: str, detail: str) -> None:
        self._html(
            status,
            "<!DOCTYPE html>\n"
            '<html lang="en"><head><meta charset="utf-8">'
            f"<title>{esc(title)}</title>"
            "<style>body{font:15px/1.5 system-ui,sans-serif;max-width:720px;margin:48px auto;"
            "padding:0 24px;color:#111827}h1{font-size:20px}"
            ".detail{background:#f9fafb;border:1px solid #e5e7eb;border-radius:6px;padding:12px 14px;"
            "font-family:ui-monospace,monospace;font-size:13px;white-space:pre-wrap}"
            "a{color:#3730a3}</style></head><body>"
            f"<h1>{esc(title)}</h1>"
            f'<p class="detail">{esc(detail)}</p>'
            '<p><a href="/">Back to the projects</a></p>'
            "</body></html>",
        )

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        # A quiet, single-line access log is useful for a local tool. The first
        # navigation carries the launch token as ``?token=``, so the value is
        # redacted before it reaches stdout — the request is still logged (R-04).
        line = _TOKEN_IN_LOG.sub(r"\1[redacted]", fmt % args)
        print(f"{self.address_string()} - {line}")


def frontend_dir() -> Path:
    """Where the v1.2 static interface lives."""
    override = os.environ.get("CLICKTHROUGH_FRONTEND_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "Frontend v1.2"


def make_server(
    store: TraceStore,
    scenario_id: str | None = None,
    port: int = 8765,
    frontend: str = "v1",
    token: str | None = None,
) -> _ReviewServer:
    """Build the server without starting it. ``port=0`` picks a free port.

    ``token`` pins the launch token; leaving it out generates a fresh random
    one, which every caller of ``serve()`` uses.
    """
    return _ReviewServer(
        ("127.0.0.1", port), _Handler, store, scenario_id, frontend, token
    )


def serve(
    store: TraceStore,
    scenario_id: str | None = None,
    port: int = 8765,
    open_browser: bool = False,
    frontend: str = "v1.2",
    token: str | None = None,
) -> None:
    """Serve the review UI in the foreground until interrupted.

    Blocking by design: the CLI calls it in the foreground. Bound to 127.0.0.1
    only, and gated by a per-launch token (F-01): the token is printed with the
    ``READY`` line and embedded in the workspace URL, so the browser gets a
    same-site cookie on its first navigation and a command-line client can send
    ``X-ClickThrough-Token``.

    ``port=0`` lets the operating system choose a free one, and the ready line
    below is what tells a launcher where it landed. The desktop shell relies on
    that rather than on picking a port itself and hoping it is still free: a race
    there produces a window that never loads and says nothing about why.
    """
    if frontend == "v1.2" and not frontend_dir().is_dir():
        print(f"Frontend v1.2 not found at {frontend_dir()}; serving the v1 interface.")
        frontend = "v1"
    httpd = make_server(store, scenario_id, port, frontend=frontend, token=token)
    host, bound_port = httpd.server_address[0], httpd.server_address[1]
    token = httpd.auth_token
    url = f"http://{host}:{bound_port}/"
    entry = f"{url}?token={urllib.parse.quote(token, safe='')}"
    print(f"ClickThrough workspace: {entry}")
    print(
        "Local tool. Bound to 127.0.0.1 only, and gated by a per-launch token; "
        "do not expose it publicly."
    )
    if frontend == "v1.2":
        print("Interface: v1.2 (Frontend v1.2) · /run/<id> opens the new run page")
    else:
        print(
            "Routes: / projects · /new start one · /run/<id>[/screen] one run · "
            "/watch live · /settings config · /calibration labels"
        )
    # Machine-readable, and last of the banner so a launcher can stop reading
    # once it sees it. Flushed because a piped stdout buffers by default, and a
    # launcher waiting on a line that is sitting in a buffer waits forever.
    # The token follows the URL so the desktop shell can authorise its first
    # navigation; it is the same credential `?token=` carries.
    print(f"READY {url} {token}", flush=True)
    if scenario_id:
        print(f"Opening on: {scenario_id}")
    if open_browser:
        try:
            webbrowser.open(entry)
        except Exception:  # noqa: BLE001 — a missing browser must not stop the server
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
        # A launcher watches for this: the process has released the port, so a
        # restart can bind it immediately rather than racing the teardown.
        print("STOPPED", flush=True)
