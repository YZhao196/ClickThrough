"""A portable replay of one run. Stdlib for the bundle; ffmpeg for the GIF.

The review UI already shows a run in place, against the live trace store. This
module is for taking it away: one zip containing a self-contained slideshow, the
serialised trace, and the browser recording when there is one. Nothing in the
zip talks to the store or the server, so it opens on a machine that has never
run ClickThrough.

The GIF is the one part that needs a system tool. Video conversion is not worth
hand-writing, and a Python dependency for it would stop the core being
stdlib-only; ``ffmpeg`` is detected where the run is, and its absence is
reported as an absence rather than a broken download.
"""

from __future__ import annotations

import base64
import html
import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .schema import Run, Step
from .store import TraceStore


class ReplayUnavailable(RuntimeError):
    """There is no replay to give, and saying why is more useful than a 500."""


def choose_run(runs: list[Run]) -> Run:
    """The run worth replaying when the page describes a batch.

    A recorded browser run first: it has pixels and usually a video, which is
    the thing somebody asking for a replay wants. Then a run with screenshots,
    then whatever exists.
    """
    for run in runs:
        if run.video_ref:
            return run
    for run in runs:
        if any(step.screenshot_png for step in run.steps):
            return run
    return runs[0]


def build_zip(store: TraceStore, scenario_id: str) -> tuple[bytes, str]:
    """A zip of the replay slideshow, the trace, and the recording."""
    runs = store.runs_for(scenario_id)
    if not runs:
        raise ReplayUnavailable(f"{scenario_id!r} has no runs to replay.")
    run = choose_run(runs)

    frames = _frames(store, run)
    goal = _goal(store, scenario_id)
    document = _slideshow(run, frames, goal)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("replay.html", document)
        archive.writestr("trace.json", json.dumps(run.to_dict(), indent=2))
        video = _video_bytes(store, run)
        if video is not None:
            archive.writestr("recording.webm", video)
    return buffer.getvalue(), filename(scenario_id, "replay.zip")


def build_gif(store: TraceStore, scenario_id: str) -> tuple[bytes, str]:
    """The recording as an animated GIF."""
    runs = store.runs_for(scenario_id)
    if not runs:
        raise ReplayUnavailable(f"{scenario_id!r} has no runs to replay.")
    run = next((r for r in runs if r.video_ref), None)
    if run is None:
        raise ReplayUnavailable(
            "this run has no browser recording, so there is nothing to turn "
            "into a GIF. A replay zip is still available."
        )
    gif = _gif_from_video(store, run)
    if gif is None:
        raise ReplayUnavailable(
            "ffmpeg is not installed or could not read the recording."
        )
    return gif, filename(scenario_id, "replay.gif")


def filename(scenario_id: str, suffix: str) -> str:
    """A download name that cannot carry a path."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", scenario_id).strip("-")
    return f"{safe or 'run'}-{suffix}"


# -- the pieces ------------------------------------------------------------


def _goal(store: TraceStore, scenario_id: str) -> str:
    try:
        return store.load_scenario(scenario_id).goal_text
    except (OSError, ValueError):
        return ""


def _read_ref(store: TraceStore, ref: str | None) -> bytes | None:
    """Read a store-relative ref, refusing anything that escapes the store.

    The trace is written by the harness, but a store can be shared or copied;
    a tampered ``run.json`` must not turn a download into a file-read.
    """
    if not ref:
        return None
    normalised = ref.replace("\\", "/")
    if normalised.startswith("/") or ".." in normalised.split("/"):
        return None
    root = store.root.resolve()
    try:
        target = (root / normalised).resolve()
    except OSError:
        return None
    if target != root and root not in target.parents:
        return None
    return target.read_bytes() if target.is_file() else None


def _video_bytes(store: TraceStore, run: Run) -> bytes | None:
    return _read_ref(store, run.video_ref)


def _frames(store: TraceStore, run: Run) -> list[dict[str, Any]]:
    frames = []
    for step in run.steps:
        png = None
        data = _read_ref(store, step.screenshot_png)
        if data:
            png = base64.b64encode(data).decode("ascii")
        text = ""
        raw = _read_ref(store, step.screenshot_ref)
        if raw is not None:
            text = raw.decode("utf-8", "replace")
        frames.append(
            {
                "index": step.index,
                "action": _action_text(step),
                "png": png,
                "text": text,
            }
        )
    return frames


def _action_text(step: Step) -> str:
    action = step.action
    verb = action.kind.value
    if action.kind.value == "click":
        if action.clicks == 2:
            verb = "double-click"
        elif action.button == "right":
            verb = "right-click"
    elif action.kind.value == "drag" and action.end_point:
        verb = f"drag {action.point} to {action.end_point}"
    elif action.kind.value == "press" and action.keys:
        verb = f"press {action.keys}"
    label = action.believed_label or step.hit_label or ""
    return f"{verb} {label!r}" if label else verb


def _gif_from_video(store: TraceStore, run: Run) -> bytes | None:
    """Convert the recording, or None when there is nothing or no tool."""
    video = _video_bytes(store, run)
    if video is None:
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory() as temporary:
        source = Path(temporary) / "recording.webm"
        source.write_bytes(video)
        target = Path(temporary) / "replay.gif"
        # 960 wide, eight frames a second: a reviewable GIF, not a pixel-perfect
        # copy. Failure is a missing GIF, never a failed replay.
        try:
            result = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(source),
                    "-t",
                    "30",
                    "-vf",
                    "fps=6,scale=800:-2:flags=lanczos",
                    "-loop",
                    "0",
                    str(target),
                ],
                capture_output=True,
                timeout=180,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0 or not target.is_file():
            return None
        return target.read_bytes()


# -- the document ----------------------------------------------------------


def _slideshow(run: Run, frames: list[dict[str, Any]], goal: str) -> str:
    payload = {
        "run": run.id,
        "goal": goal,
        "outcome": run.outcome.value,
        "substrate": run.substrate,
        "agent": run.agent_model,
        "frames": frames,
    }
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    has_video = bool(run.video_ref)
    return _TEMPLATE.format(
        title=html.escape(f"{goal or run.id} — replay"),
        goal=html.escape(goal or "(no goal recorded)"),
        run=html.escape(run.id),
        outcome=html.escape(run.outcome.value),
        count=len(frames),
        data=data,
        recording=(
            '<section class="recording"><h2>Browser recording</h2>'
            '<video controls preload="metadata" src="recording.webm"></video>'
            "</section>"
            if has_video
            else ""
        ),
    )


_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root{{color-scheme:light dark}}
*{{box-sizing:border-box}}
body{{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
  background:#f8fafc;color:#0f172a}}
header{{max-width:1200px;margin:0 auto;padding:28px 24px 8px}}
h1{{font-size:24px;margin:0 0 6px}}
.meta{{color:#475569;font-size:13px;margin:0 0 2px}}
.goal{{margin:10px 0;font-size:15px}}
.caveat{{background:#eef2ff;border-left:3px solid #4f46e5;padding:10px 14px;
  border-radius:6px;font-size:13px;color:#3730a3;margin:12px 0}}
main{{max-width:1200px;margin:0 auto;padding:8px 24px 40px;
  display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:20px}}
.stage{{background:#0f172a;border-radius:10px;min-height:360px;display:flex;
  align-items:center;justify-content:center;overflow:hidden;position:relative}}
.stage img{{max-width:100%;max-height:70vh;display:block}}
.stage pre{{color:#e2e8f0;white-space:pre-wrap;padding:24px;margin:0;
  width:100%;max-height:70vh;overflow:auto;font:13px/1.5 ui-monospace,monospace}}
.controls{{display:flex;align-items:center;gap:8px;margin:12px 0}}
button{{font:inherit;padding:6px 12px;border:1px solid #cbd5e1;border-radius:6px;
  background:#fff;color:#0f172a;cursor:pointer}}
button:disabled{{opacity:.45;cursor:default}}
.counter{{color:#475569;font-size:13px;margin-left:auto}}
.steps{{list-style:none;margin:0;padding:0;max-height:70vh;overflow:auto;
  border:1px solid #e2e8f0;border-radius:10px;background:#fff}}
.steps li{{border-bottom:1px solid #eef2f7}}
.steps li:last-child{{border-bottom:0}}
.steps button{{display:block;width:100%;text-align:left;border:0;border-radius:0;
  padding:10px 12px;background:transparent}}
.steps button.current{{background:#eef2ff}}
.steps .n{{color:#64748b;font-size:12px;display:block}}
.recording{{grid-column:1/-1}}
.recording video{{width:100%;max-height:60vh;border-radius:10px;background:#000}}
@media (max-width:800px){{main{{grid-template-columns:1fr}}}}
@media (prefers-color-scheme:dark){{
  body{{background:#0b1220;color:#e2e8f0}}
  .meta,.counter,.steps .n{{color:#94a3b8}}
  .caveat{{background:#1e1b4b;border-color:#818cf8;color:#c7d2fe}}
  button{{background:#111827;color:#e2e8f0;border-color:#334155}}
  .steps{{background:#0f172a;border-color:#1e293b}}
  .steps li{{border-color:#1e293b}}
  .steps button.current{{background:#1e1b4b}}
}}
</style>
</head>
<body>
<header>
  <h1>{goal}</h1>
  <p class="meta">run {run} · {outcome} · {count} step(s)</p>
  <p class="caveat">This replay records what an agent did. It describes the interface
  the agent saw, not a person using it.</p>
</header>
<main>
  <section>
    <div class="stage" id="stage"></div>
    <div class="controls">
      <button type="button" id="prev">Previous</button>
      <button type="button" id="toggle">Play</button>
      <button type="button" id="next">Next</button>
      <span class="counter" id="counter"></span>
    </div>
  </section>
  <ol class="steps" id="steps"></ol>
  {recording}
</main>
<script type="application/json" id="data">{data}</script>
<script>
(function(){{
  var payload = JSON.parse(document.getElementById("data").textContent);
  var frames = payload.frames || [];
  var stage = document.getElementById("stage");
  var list = document.getElementById("steps");
  var counter = document.getElementById("counter");
  var toggle = document.getElementById("toggle");
  var current = 0;
  var timer = null;

  frames.forEach(function(frame, index){{
    var item = document.createElement("li");
    var button = document.createElement("button");
    button.type = "button";
    button.className = "step-button";
    var n = document.createElement("span");
    n.className = "n";
    n.textContent = "Step " + (frame.index + 1);
    var what = document.createElement("span");
    what.textContent = frame.action || "acted";
    button.appendChild(n);
    button.appendChild(what);
    button.addEventListener("click", function(){{ show(index); }});
    item.appendChild(button);
    list.appendChild(item);
  }});

  function show(index){{
    if (!frames.length) {{
      stage.innerHTML = "";
      var empty = document.createElement("pre");
      empty.textContent = "This run recorded no steps.";
      stage.appendChild(empty);
      counter.textContent = "0 / 0";
      return;
    }}
    current = (index + frames.length) % frames.length;
    var frame = frames[current];
    stage.innerHTML = "";
    if (frame.png) {{
      var img = document.createElement("img");
      img.alt = "Step " + (frame.index + 1);
      img.src = "data:image/png;base64," + frame.png;
      stage.appendChild(img);
    }} else {{
      var pre = document.createElement("pre");
      pre.textContent = frame.text || "(no screenshot for this step)";
      stage.appendChild(pre);
    }}
    counter.textContent = (current + 1) + " / " + frames.length;
    var buttons = list.querySelectorAll("button");
    for (var i = 0; i < buttons.length; i++) {{
      buttons[i].classList.toggle("current", i === current);
    }}
  }}

  function play(){{
    if (timer) {{ clearInterval(timer); timer = null; toggle.textContent = "Play"; return; }}
    if (!frames.length) return;
    toggle.textContent = "Pause";
    timer = setInterval(function(){{ show(current + 1); }}, 1200);
  }}

  document.getElementById("prev").addEventListener("click", function(){{ show(current - 1); }});
  document.getElementById("next").addEventListener("click", function(){{ show(current + 1); }});
  toggle.addEventListener("click", play);
  document.addEventListener("keydown", function(event){{
    if (event.key === "ArrowLeft") show(current - 1);
    if (event.key === "ArrowRight") show(current + 1);
    if (event.key === " ") {{ event.preventDefault(); play(); }}
  }});
  show(0);
}})();
</script>
</body>
</html>
"""
