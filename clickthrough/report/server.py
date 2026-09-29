"""Local review server for the report UI. Design §8.

Stdlib only: ``http.server`` over ``socketserver``. It exists so a reviewer can
open the report, scrub the annotated playback, and confirm or dismiss findings;
those confirmations are the labelling stream the calibration store refits from
(§7), which is the reason the review UI is not optional.

It also serves the live view of a run being written (``/watch``), so a run can
be watched as it happens rather than only read once it is over. That view is
read-only and polls ``/watch.json``; the poll stops when the run finishes.

**Security note.** This is a local review tool. It has no authentication, no
accounts, and no authorisation: any client that can reach the port can read
every trace in the store and write labels. It is therefore bound to
``127.0.0.1`` only and must not be bound to a public interface. The one guard it
does carry is a path-traversal check on ``/artifact``, because store-relative
refs are served straight from disk and ``..`` in a ref would otherwise read
anything the process can read.
"""

from __future__ import annotations

import json
import mimetypes
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..apps.defect_suite import APPS, scenarios as defect_scenarios
from ..pipeline import analyze_scenario
from ..schema import Label, utc_now
from ..store import TraceStore
from .data import report_data
from .html import esc, render_index, render_live, render_report, render_watch
from .live import live_payload, watch_payload

ALLOWED_VERDICTS = ("confirmed", "dismissed")


class _ResolveError(Exception):
    """A scenario or its app model could not be resolved."""


def _resolve_app_and_scenario(store: TraceStore, scenario_id: str):
    """Find the scenario and its app model, or raise a readable error.

    The defect suite is the registry for the shipped test applications; for a
    scenario outside it we fall back to the store, which is where a pilot's
    customer-authored scenario lives.
    """
    registry = defect_scenarios()
    if scenario_id in registry:
        scenario = registry[scenario_id]
    else:
        path = store.root / "scenarios" / f"{scenario_id}.json"
        if not path.exists():
            raise _ResolveError(
                f"unknown scenario {scenario_id!r}: it is neither in the defect-suite "
                "registry nor saved in the store."
            )
        scenario = store.load_scenario(scenario_id)

    app_ref = scenario.app_ref or ""
    factory = APPS.get(app_ref)
    if factory is None:
        raise _ResolveError(
            f"scenario {scenario_id!r} references app {app_ref!r}, which is not in the "
            "defect-suite registry. The necessary route is derived from the app model, "
            "so the report cannot be built without it."
        )
    return scenario, factory()


def _list_scenarios(store: TraceStore) -> list[dict[str, Any]]:
    """Every scenario the store knows about, with its run count."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for scenario in store.list_scenarios():
        seen.add(scenario.id)
        out.append(
            {
                "id": scenario.id,
                "goal": scenario.goal_text,
                "app": scenario.app_ref,
                "app_name": scenario.app_ref,
                "runs": len(store.runs_for(scenario.id)),
            }
        )
    # Scenarios in the shipped registry that have runs but were never saved.
    for scenario_id, scenario in defect_scenarios().items():
        if scenario_id in seen:
            continue
        runs = len(store.runs_for(scenario_id))
        if runs == 0:
            continue
        out.append(
            {
                "id": scenario_id,
                "goal": scenario.goal_text,
                "app": scenario.app_ref,
                "app_name": scenario.app_ref,
                "runs": runs,
            }
        )
    out.sort(key=lambda s: s["id"])
    return out


class _ReviewServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, store: TraceStore, default_scenario):
        self.store = store
        self.default_scenario = default_scenario
        # Finding ids the server has actually served, mapped to their tenant.
        # ``store.find_finding`` covers run-level findings; a merged cross-run
        # finding is assembled in memory by the pipeline, so this index is what
        # lets a label for one resolve to the right tenant.
        self.findings_index: dict[str, str] = {}
        super().__init__(address, handler)


class _Handler(BaseHTTPRequestHandler):
    server_version = "AgenticUXTester/0.1"
    protocol_version = "HTTP/1.1"

    # -- verbs ------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        path = parsed.path.rstrip("/") or "/"

        if path == "/":
            scenario_id = self.server.default_scenario
            if scenario_id:
                self._report(scenario_id)
            else:
                self._index()
            return
        if path == "/report":
            self._report(self._scenario_arg(query))
            return
        if path == "/data.json":
            self._data(self._scenario_arg(query))
            return
        if path == "/artifact":
            self._artifact((query.get("ref") or [""])[0])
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
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path.rstrip("/") != "/label":
            self._json(HTTPStatus.NOT_FOUND, {"error": "no such route"})
            return
        self._label()

    # -- routes -----------------------------------------------------------

    def _scenario_arg(self, query: dict[str, list[str]]) -> str | None:
        values = query.get("scenario")
        if values and values[0]:
            return values[0]
        return self.server.default_scenario

    def _index(self) -> None:
        scenarios = _list_scenarios(self.server.store)
        watching = watch_payload(self.server.store)["watching"]
        self._html(HTTPStatus.OK, render_index(scenarios, watching=watching))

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
            scenario, app = _resolve_app_and_scenario(self.server.store, scenario_id)
            analysis = analyze_scenario(self.server.store, scenario, app)
            blob = report_data(self.server.store, analysis)
        except _ResolveError as exc:
            self._error_page(HTTPStatus.NOT_FOUND, "Scenario not available", str(exc))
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
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/json", "application/xml"):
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
        except OSError:
            return None
        if target != root and root not in target.parents:
            return None
        return target

    # -- responses --------------------------------------------------------

    def _html(self, status: HTTPStatus, document: str) -> None:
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
            '<p><a href="/">Back to the scenario list</a></p>'
            "</body></html>",
        )

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        # A quiet, single-line access log is useful for a local tool.
        print(f"{self.address_string()} - {fmt % args}")


def make_server(
    store: TraceStore, scenario_id: str | None = None, port: int = 8765
) -> _ReviewServer:
    """Build the server without starting it. ``port=0`` picks a free port."""
    return _ReviewServer(("127.0.0.1", port), _Handler, store, scenario_id)


def serve(
    store: TraceStore,
    scenario_id: str | None = None,
    port: int = 8765,
    open_browser: bool = False,
) -> None:
    """Serve the review UI in the foreground until interrupted.

    Blocking by design: the CLI calls it in the foreground. Bound to 127.0.0.1
    only — this review tool has no authentication and must never be exposed on a
    public interface.
    """
    httpd = make_server(store, scenario_id, port)
    host, bound_port = httpd.server_address[0], httpd.server_address[1]
    url = f"http://{host}:{bound_port}/"
    print(f"Agentic UX Tester review UI: {url}")
    print("Local review tool, no authentication. Bound to 127.0.0.1 only; do not expose it publicly.")
    if scenario_id:
        print(f"Scenario: {scenario_id}")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 — a missing browser must not stop the server
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
