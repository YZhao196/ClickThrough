"""Launching the application under test. Design §2.1, §2.3.

The user selects their program folder and sets a goal. That is the product's
entry point, and this module is what makes the first half of it real: it starts
the application from the folder, works out what URL it came up on, waits until
that URL answers, and shuts it down afterwards.

Three decisions are load-bearing, and each replaces a guess:

- **The port is read from the application's own output, not assumed.** Real dev
  servers pick a port, or fall back to the next free one, and say so in a line
  of output. A launcher that only finds an app on a port it was told about is
  not a launcher.
- **A command that dies is reported, not waited on.** If the start command exits
  immediately — a typo, a missing dependency — the loop notices rather than
  spending the whole timeout and then blaming the network. Its output is the
  only useful diagnostic and it is raised with the failure.
- **The folder is the working directory and nothing more.** Nothing here reads
  the application's source. That is the hard wall (§2.3): the model doing the
  navigating never sees these files, and neither does anything that runs before
  it. Reading them is the reviewer's job and it happens downstream.

Stdlib only, and no assumption that the application is Python, Node, or
anything else: a start command is a shell command, and this module runs it.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

# A URL a dev server announced. `0.0.0.0` and `[::]` are bind addresses, not
# addresses anything can connect to, so they are rewritten rather than trusted.
_URL_RE = re.compile(
    r"(?:https?://)(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::\]|\[::1\])(?::\d+)?(?:/[^\s'\"\x1b]*)?",
    re.IGNORECASE,
)

LOOPBACK = "127.0.0.1"
_LOG_TAIL = 200

# Legacy: the fixed ports the static fallback used to try. Kept only so an old
# caller importing it does not break; the fallback now takes an ephemeral port,
# which removes the predictable-port surface a DNS-rebinding page could target
# (F-04).
STATIC_PREFERRED_PORTS = (8123, 8124, 8125)


class LaunchError(RuntimeError):
    """The application could not be started or did not come up."""


def normalise(url: str) -> str:
    """A URL a client can actually connect to.

    A server that reports `0.0.0.0:3000` has told us what it bound, not where
    to find it; connecting to `0.0.0.0` works on some platforms by accident and
    fails on others.
    """
    out = url.strip().rstrip(".,;")
    out = re.sub(r"//0\.0\.0\.0", f"//{LOOPBACK}", out)
    out = re.sub(r"//\[::\]", f"//{LOOPBACK}", out)
    out = re.sub(r"//\[::1\]", f"//{LOOPBACK}", out)
    return out


def find_url(text: str) -> str | None:
    """The last URL a block of output announced.

    The last rather than the first: a server that prints a line per restart, or
    a Vite that prints one per network interface, announces the one it settled
    on last.
    """
    matches = _URL_RE.findall(text)
    return normalise(matches[-1]) if matches else None


@dataclass
class LaunchSpec:
    """What to start, and where."""

    folder: Path | None = None
    command: str | None = None
    url: str | None = None
    ready_timeout: float = 90.0
    poll_interval: float = 0.4
    env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.folder is None:
            # An address and nothing else. The folder's job was never to reach
            # the application — it is the correctness key a source review reads,
            # strictly downstream — so a run against a site somebody already has
            # running is a complete target without one. What it cannot have is
            # the other half of the folder's job: `review --folder` has no
            # source to read, and says so.
            if self.command:
                raise LaunchError(
                    "--start needs a folder: a command has to run somewhere."
                )
            if not self.url:
                raise LaunchError(
                    "nothing to open: pass a folder, or --url if the application "
                    "is already running."
                )
            return
        self.folder = Path(self.folder).resolve()
        if not self.folder.is_dir():
            raise LaunchError(f"{self.folder} is not a directory")
        if not self.command and not self.url and not _has_static_entry(self.folder):
            raise LaunchError(
                f"{self.folder} has no index.html and no --start command was "
                "given, so there is nothing to open. Pass --start, or --url if "
                "the application is already running."
            )


def _has_static_entry(folder: Path) -> bool:
    return any((folder / name).is_file() for name in ("index.html", "index.htm"))


class AppTarget:
    """A running application: a URL that answers, and the process behind it."""

    def __init__(self, spec: LaunchSpec, base_url: str, process: subprocess.Popen | None) -> None:
        self.spec = spec
        self.base_url = base_url.rstrip("/")
        self.process = process
        self._lines: deque[str] = deque(maxlen=_LOG_TAIL)
        self._reader: threading.Thread | None = None
        # Set only by the path that actually stands a server up. Inferring it
        # from "no process and no command" was wrong for a target pointed at an
        # application the user already had running, which has both and is not
        # ours to stop.
        self._owns_static = False

    # -- lifecycle --------------------------------------------------------

    @property
    def started_here(self) -> bool:
        """Whether we may stop it. An app the user already had running is not ours.

        A server we stood up ourselves counts, whether it is the application's
        own command or the folder served as static files — in both cases nothing
        else is holding that port, and leaving it bound makes the next run fail.
        """
        return self.process is not None or self._owns_static

    def stop(self) -> None:
        if self._owns_static:
            server = getattr(self, "_httpd", None)
            if server is not None:
                server.shutdown()
                server.server_close()
            return
        if self.process is None or self.process.poll() is not None:
            return
        _terminate_tree(self.process)
        stream = self.process.stdout
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    def abandon(self) -> None:
        """Stop what we started, after a launch that did not succeed."""
        if self._owns_static:
            self.stop()
        elif self.process is not None:
            _terminate_tree(self.process)
            stream = self.process.stdout
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def is_running(self) -> bool:
        return self.process is None or self.process.poll() is None

    # -- output -----------------------------------------------------------

    def tail(self, lines: int = 25) -> str:
        return "\n".join(list(self._lines)[-lines:])

    def _drain(self, stream) -> None:
        try:
            for line in stream:
                self._lines.append(line.rstrip("\n"))
        except (ValueError, OSError):
            pass  # the stream closed under us; the process is going away

    def _announced_url(self) -> str | None:
        return find_url("\n".join(self._lines))

    # -- readiness --------------------------------------------------------

    def wait_ready(self) -> "AppTarget":
        """Block until the URL answers, or fail saying why it does not."""
        deadline = time.monotonic() + self.spec.ready_timeout
        last_error = "no attempt made"
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                raise LaunchError(
                    f"the start command exited with code {self.process.returncode} "
                    f"before the application came up.\n"
                    f"--- output ---\n{self.tail(30) or '(no output)'}"
                )
            try:
                status = _probe(self.base_url)
            except OSError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                # Any HTTP status counts: a 401 or a 404 is an application
                # answering, which is what "ready" means. Waiting for a 200
                # would hang on an app whose front door redirects to a login.
                self._ready_status = status
                return self
            time.sleep(self.spec.poll_interval)
        raise LaunchError(
            f"{self.base_url} did not answer within {self.spec.ready_timeout:.0f}s "
            f"({last_error}).\n--- output ---\n{self.tail(30) or '(no output)'}"
        )

    @property
    def ready_status(self) -> int:
        return getattr(self, "_ready_status", 0)


def _probe(url: str) -> int:
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=4.0) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _terminate_tree(process: subprocess.Popen) -> None:
    """Stop the process and whatever it spawned.

    A dev server is usually a supervisor: killing the command leaves the actual
    server holding the port, and the next run then fails to bind. Deadlines are
    short because a launcher that hangs on shutdown is worse than one that
    leaves a stray process.
    """
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass


def launch(spec: LaunchSpec) -> AppTarget:
    """Start the application and return it once it is answering.

    Raises ``LaunchError`` rather than returning something that does not work:
    every caller would otherwise have to re-derive the same failure, and the
    information needed to diagnose it lives here.
    """
    if spec.url:
        target = AppTarget(spec, normalise(spec.url), None)
        if not spec.command:
            return target.wait_ready()
        # A command and a URL together: start it, but trust the given address.
        process = _spawn(spec)
        target = AppTarget(spec, normalise(spec.url), process)
        target._reader = _start_reader(process, target)
        return _ready_or_kill(target)

    if not spec.command:
        return _launch_static(spec)

    process = _spawn(spec)
    target = AppTarget(spec, "", process)
    target._reader = _start_reader(process, target)
    try:
        target.base_url = _wait_for_announcement(target).rstrip("/")
    except Exception:
        target.abandon()
        raise
    return _ready_or_kill(target)


def _ready_or_kill(target: AppTarget) -> AppTarget:
    """Wait for readiness, and do not leave a process behind if it never comes.

    A launcher that fails and leaves the half-started application running is
    worse than one that fails: the port stays bound, the next attempt fails for
    a different reason, and the operator is left with a stray process they did
    not start and cannot identify.
    """
    try:
        return target.wait_ready()
    except Exception:
        target.abandon()
        raise


def _spawn(spec: LaunchSpec) -> subprocess.Popen:
    env = {**os.environ, **spec.env, "BROWSER": "none"}
    kwargs: dict[str, object] = {}
    if sys.platform != "win32":
        # A new process group, so a supervisor's children can be stopped with it.
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(  # noqa: S602 — a start command is the interface
            spec.command,
            shell=True,
            cwd=str(spec.folder),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            env=env,
            **kwargs,
        )
    except OSError as exc:
        raise LaunchError(f"could not run {spec.command!r}: {exc}") from exc


def _start_reader(process: subprocess.Popen, target: AppTarget) -> threading.Thread:
    thread = threading.Thread(
        target=target._drain, args=(process.stdout,), daemon=True
    )
    thread.start()
    return thread


def _wait_for_announcement(target: AppTarget) -> str:
    """Wait for the application to say where it is listening."""
    deadline = time.monotonic() + target.spec.ready_timeout
    while time.monotonic() < deadline:
        if target.process is not None and target.process.poll() is not None:
            raise LaunchError(
                f"the start command exited with code {target.process.returncode} "
                f"without announcing a URL.\n"
                f"--- output ---\n{target.tail(30) or '(no output)'}"
            )
        announced = target._announced_url()
        if announced:
            return announced
        time.sleep(0.15)
    raise LaunchError(
        f"the start command ran for {target.spec.ready_timeout:.0f}s without "
        "printing a URL. If it needs longer, raise --ready-timeout; if it never "
        "prints one, pass --url with the address it is serving on.\n"
        f"--- output ---\n{target.tail(30) or '(no output)'}"
    )


def _launch_static(spec: LaunchSpec) -> AppTarget:
    """Serve a folder of static files, for an application with no start command.

    Not a substitute for a real server — a static folder cannot exercise a
    backend — but it means a folder of built HTML can be pointed at with no
    setup at all, which is the difference between trying the tool and not.

    Four limits, because this listener exposes a whole folder (F-04): it takes an
    **ephemeral** port rather than a predictable 8123–8125; it refuses a request
    whose ``Host`` is not this server's own loopback address, which defeats DNS
    rebinding; it disables directory listings; and it refuses any path that
    resolves, through a symlink or ``..``, outside the chosen folder.
    """
    import functools
    import http.server
    import socketserver

    folder = Path(spec.folder).resolve() if spec.folder is not None else None

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args) -> None:
            return  # the trace is the record; a request log is not one

        def _host_ok(self) -> bool:
            port = self.server.server_address[1]
            allowed = {
                f"127.0.0.1:{port}",
                f"localhost:{port}",
                f"[::1]:{port}",
            }
            return (self.headers.get("Host") or "").strip().lower() in allowed

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            if not self._host_ok():
                self.send_error(421, "unexpected Host header")
                return
            super().do_GET()

        def do_HEAD(self) -> None:  # noqa: N802 (http.server API)
            if not self._host_ok():
                self.send_error(421, "unexpected Host header")
                return
            super().do_HEAD()

        def list_directory(self, path):  # noqa: A003 (http.server API)
            # No listing: a folder is served for the page it holds, not to be
            # browsed. Returning None makes `send_head` answer 404.
            self.send_error(403, "Directory listing disabled")
            return None

        def translate_path(self, path):  # noqa: N802 (http.server API)
            raw = super().translate_path(path)
            if folder is None:
                return raw
            try:
                target = Path(raw).resolve()
            except (OSError, ValueError):
                # A decoded ``%00`` raises ValueError ("embedded null
                # character"), not OSError; refuse it rather than letting the
                # traceback abort the handler thread (R-03).
                return str(folder / "__forbidden__")
            if target != folder and folder not in target.parents:
                return str(folder / "__forbidden__")
            return raw

    handler = functools.partial(Quiet, directory=str(spec.folder))
    try:
        httpd = socketserver.TCPServer((LOOPBACK, 0), handler)
    except OSError as exc:
        raise LaunchError(
            f"could not serve {spec.folder} on an ephemeral loopback port "
            f"({exc}). Pass --start to run the application's own server."
        ) from exc
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    target = AppTarget(spec, f"http://{LOOPBACK}:{port}", None)
    target._httpd = httpd  # type: ignore[attr-defined]
    target._owns_static = True  # type: ignore[attr-defined]
    return target.wait_ready()


def stop_static(target: AppTarget) -> None:
    """Stop a folder served as static files. Kept for callers that hold one."""
    target.stop()


def open_folder(folder: str | Path) -> Path:
    """A folder the user named, checked to exist and to be a directory."""
    path = Path(folder).expanduser().resolve()
    if not path.is_dir():
        raise LaunchError(f"{path} is not a directory")
    return path


def which(program: str) -> str | None:
    """Whether a program is on PATH, for a clearer message before spawning."""
    return shutil.which(program)
