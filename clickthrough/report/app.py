"""Data for the workspace pages: the run list, one run, and setup. §2.1, §8.

The report's frozen blob (``report.data``) describes one cohort, and the
renderer is a pure function of it. The pages a single person actually works in
need two more shapes: a list of every run they have made, and the state of a run
being written right now. Both are assembled here so the server stays a router
and the templates stay pure.

Two things about a folder-and-goal run shape everything below. It has **no app
model** — that is the point of it (§2.1) — so there is no necessary route to
compare against until someone reads the source later (§4.1); and the correctness
key is therefore the *trace*, not a cohort statistic. Rather than invent the
missing half, the run page says which half it has.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..apps.defect_suite import scenarios as defect_scenarios
from ..apps.registry import ALL_APPS as APPS
from ..model.config import EFFORT_LEVELS
from ..pipeline import (
    ScenarioAnalysis,
    analyze_scenario,
    load_probe_records,
    load_states,
)
from ..runapp import ACTIVE_STATES, slug
from ..store import TraceStore
from .data import OUTCOME_LABELS, report_data
from .html import esc
from .live import in_progress_run_ids, live_payload, newest_screenshot_ref
from .projects import Project, projects_index

# `OUTCOME_LABELS` now lives in `data.py`, next to the rows it names. It is
# re-exported by this import so every existing caller keeps working.


class RunNotFound(LookupError):
    """No run or scenario in the store answers to this id."""


# --------------------------------------------------------------------------
# The run list
# --------------------------------------------------------------------------


def _has_run_json(store: TraceStore, run_id: str) -> bool:
    try:
        return (store.root / run_id / "run.json").exists()
    except OSError:
        return False


def _has_steps(store: TraceStore, run_id: str) -> bool:
    try:
        return (store.root / run_id / "steps").is_dir()
    except OSError:
        return False


def runs_index(store: TraceStore, jobs: Any = None) -> list[dict[str, Any]]:
    """Every run batch, newest first. §8.1.

    One row per scenario: a goal, the folder it ran against, when, and what came
    back — how many agents were dispatched, how many finished, the outcome mix,
    and how many findings the review produced. A batch being written right now,
    or one that failed to start before it wrote anything, is a row too, because
    a run you started and cannot see is worse than a run that failed visibly.
    """
    registry = defect_scenarios()
    stored = {s.id: s for s in store.list_scenarios()}
    grouped: dict[str, list[dict[str, Any]]] = {}
    order: dict[str, int] = {}
    for position, entry in enumerate(store.history()):
        scenario_id = entry.get("scenario_id")
        if not scenario_id:
            continue
        grouped.setdefault(str(scenario_id), []).append(entry)
        order.setdefault(str(scenario_id), position)

    rows: list[dict[str, Any]] = []
    for scenario_id, entries in grouped.items():
        scenario = stored.get(scenario_id) or registry.get(scenario_id)
        rows.append(_row_for(scenario_id, entries, scenario, store, jobs, order[scenario_id]))

    # A batch that has not written a trace yet — still launching, or failed
    # before the first step — is only known from its job. A finished job is not
    # added: it has traces, and the traces are the durable row.
    if jobs is not None:
        for job in jobs.all():
            if job.scenario_id in grouped:
                continue
            rows.append(_job_row(job))

    rows.sort(key=lambda r: (r["sort_when"], r["sort_order"]), reverse=True)
    _add_previews(store, rows)
    return rows


# How many rows on a list page get a thumbnail. Matches `live.RECENT_FINISHED`,
# which is this codebase's existing answer to "how many recent things is enough".
PREVIEW_LIMIT = 12


def _add_previews(store: TraceStore, rows: list[dict[str, Any]]) -> None:
    """Attach a thumbnail ref and a live run id to the newest rows. §2.1.

    **Bounded deliberately.** Resolving one ref reads a run, and a list page
    that gets slower every time somebody runs something is a list page people
    stop opening. Rows past the limit carry an empty ref and render without a
    thumbnail, which is honest and costs nothing.

    A run still being written takes its ref from the live payload, so the
    thumbnail is the newest frame rather than the last one on disk when the
    page was rendered — and carries the run id that makes it keep updating.
    """
    for row in rows:
        row["preview_ref"] = ""
        row["live_run_id"] = ""

    for row in rows[:PREVIEW_LIMIT]:
        if row.get("state") in ACTIVE_STATES:
            live = live_for_scenario(store, row["id"])
            if live:
                row["live_run_id"] = live
                step = (live_payload(store, live) or {}).get("step") or {}
                row["preview_ref"] = str(step.get("screenshot_ref") or "")
        if not row["preview_ref"]:
            newest = _newest_run_id(store, row["id"])
            if newest:
                row["preview_ref"] = newest_screenshot_ref(store, newest)


def _newest_run_id(store: TraceStore, scenario_id: str) -> str:
    """The newest agent run in a batch — the one whose screen is worth showing."""
    runs = [r for r in store.runs_for(scenario_id) if r.started_at]
    if not runs:
        return ""
    runs.sort(key=lambda r: (r.ended_at or r.started_at, r.id))
    return runs[-1].id


def projects(store: TraceStore, jobs: Any = None) -> list[Project]:
    """Every run, grouped into the application it was pointed at. §2.1.

    A thin wrapper rather than a second indexing pass: `runs_index` already
    resolves each row's target and its preview, so grouping is a pure function
    over the rows it returns.
    """
    grouped = projects_index(runs_index(store, jobs))
    for project in grouped:
        project.preview_ref = next(
            (str(r.get("preview_ref") or "") for r in project.runs if r.get("preview_ref")),
            "",
        )
        project.live_run_id = next(
            (str(r.get("live_run_id") or "") for r in project.runs if r.get("live_run_id")),
            "",
        )
    return grouped


def _row_for(
    scenario_id: str,
    entries: list[dict[str, Any]],
    scenario: Any,
    store: TraceStore,
    jobs: Any,
    position: int,
) -> dict[str, Any]:
    outcomes: Counter[str] = Counter()
    finished = 0
    in_progress = 0
    newest = ""
    for entry in entries:
        run_id = str(entry.get("run_id", ""))
        outcomes[str(entry.get("outcome") or "unknown")] += 1
        if _has_run_json(store, run_id):
            finished += 1
        elif _has_steps(store, run_id):
            in_progress += 1
        started = str(entry.get("started_at") or "")
        if started > newest:
            newest = started

    findings = 0
    reviewed = False
    for entry in entries:
        run_id = str(entry.get("run_id", ""))
        path = store.root / run_id / "findings.json"
        if path.exists():
            reviewed = True
            findings += len(store.load_findings(run_id))

    job = jobs.get(scenario_id) if jobs is not None else None
    goal = _goal_of(scenario)
    folder = _folder_of(scenario)
    label = _label_of(scenario)
    return {
        "id": scenario_id,
        "url": "/run/" + _quote(scenario_id),
        "goal": goal,
        "folder": folder,
        "target_url": _target_url_of(scenario),
        "target_start": _target_start_of(scenario),
        "label": label,
        "when": newest or (job.snapshot()["started_at"] if job else ""),
        "agents": len(entries),
        "finished": finished,
        "in_progress": in_progress,
        "outcomes": _outcome_mix(outcomes),
        "difficulty": _difficulty(outcomes, finished),
        "findings": findings,
        "reviewed": reviewed,
        "state": _state_of(job, in_progress),
        "job": job.snapshot() if job else None,
        "sort_when": newest or (job.started_at if job else ""),
        "sort_order": position,
    }


def _job_row(job: Any) -> dict[str, Any]:
    return {
        "id": job.scenario_id,
        "url": "/run/" + _quote(job.scenario_id),
        "goal": job.goal,
        "folder": job.folder,
        "target_url": getattr(job, "url", "") or "",
        "target_start": getattr(job, "start", "") or "",
        "label": job.label,
        "when": job.started_at,
        "agents": 0,
        "finished": 0,
        "in_progress": 0,
        "outcomes": [],
        "difficulty": "",
        "findings": 0,
        "reviewed": False,
        "state": job.state,
        "job": job.snapshot(),
        "sort_when": job.started_at,
        "sort_order": 1 << 30,  # a starting job sorts above the traces it lacks
    }


def _goal_of(scenario: Any) -> str:
    if scenario is None:
        return ""
    return getattr(scenario, "goal_text", "") or ""


def _folder_of(scenario: Any) -> str:
    if scenario is None:
        return ""
    ref = getattr(scenario, "repo_ref", None) or ""
    if not ref:
        return ""
    return str(ref)


def _label_of(scenario: Any) -> str:
    if scenario is None:
        return ""
    return getattr(scenario, "tenant_id", "") or ""


def _target_url_of(scenario: Any) -> str:
    """The address the run was pointed at, empty for a folder-only run."""
    if scenario is None:
        return ""
    return getattr(scenario, "target_url", "") or ""


def _target_start_of(scenario: Any) -> str:
    """The command that started it, empty when the folder serves itself."""
    if scenario is None:
        return ""
    return getattr(scenario, "target_start", "") or ""


def _outcome_mix(outcomes: Counter[str]) -> list[dict[str, Any]]:
    return [
        {"outcome": name, "label": OUTCOME_LABELS.get(name, name), "count": count}
        for name, count in sorted(outcomes.items(), key=lambda p: (-p[1], p[0]))
        if count
    ]


def _difficulty(outcomes: Counter[str], finished: int) -> str:
    """A one-line reading of the batch, and never a claim about a person."""
    if not finished:
        return ""
    reached = outcomes.get("goal_reached", 0)
    return f"{reached} of {finished} finished runs reached the goal"


def _state_of(job: Any, in_progress: int) -> str:
    if job is not None and job.active:
        return job.state  # "starting" or "running"
    if job is not None and job.state == "failed":
        return "failed"
    if in_progress:
        return "running"
    return "recorded"


def _quote(value: str) -> str:
    from urllib.parse import quote

    return quote(str(value), safe="")


# --------------------------------------------------------------------------
# One run
# --------------------------------------------------------------------------


def resolve_scenario_id(store: TraceStore, run_id: str, jobs: Any = None) -> str:
    """The scenario a URL's run id names.

    Three things can arrive here: a scenario a job is recording, a scenario id,
    or one agent run's id (the store keys a run on
    ``<scenario>-<model>-<substrate>-<index>``). All three should land a reader
    on the same page — the batch the run belongs to — so the id is resolved to
    its scenario before anything is rendered.
    """
    from .live import _is_simple_name  # the same refusal the artifact guard uses

    if not _is_simple_name(run_id):
        raise RunNotFound(run_id)
    if jobs is not None and jobs.get(run_id) is not None:
        return run_id
    if any(s.id == run_id for s in store.list_scenarios()) or run_id in defect_scenarios():
        return run_id
    for entry in store.history():
        if str(entry.get("run_id")) == run_id:
            return str(entry.get("scenario_id"))
    raise RunNotFound(run_id)


def run_meta(store: TraceStore, scenario_id: str, jobs: Any = None) -> dict[str, Any]:
    """The same row the list shows, for the detail page's header."""
    for row in runs_index(store, jobs):
        if row["id"] == scenario_id:
            return row
    raise RunNotFound(scenario_id)


def run_blob(store: TraceStore, scenario_id: str) -> dict[str, Any]:
    """A report-shaped blob for one run batch, with or without an app model.

    Two cohorts share the page. A modelled one — a defect-suite scenario, or a
    pilot's saved scenario with an ``app_ref`` — comes straight from
    ``analyze_scenario`` and ``report_data``, exactly as ``/report`` renders it.
    A folder-and-goal run has no app model, so the cohort is assembled from the
    trace alone (``_trace_only_analysis``) and the blob carries a notice naming
    what could not be computed and why, rather than a statistics strip of
    zeroes.
    """
    scenario, app = _resolve_app_and_scenario(store, scenario_id)
    if app is not None:
        analysis = analyze_scenario(store, scenario, app)
        blob = report_data(store, analysis)
        blob["notices"] = []
        blob["trace_only"] = False
        return blob

    analysis = _trace_only_analysis(store, scenario)
    blob = report_data(store, analysis)
    blob["notices"] = _trace_only_notices(scenario)
    # Signalled to the renderer so an empty findings section says "not reviewed
    # yet" rather than "nothing crossed the floor", which would read as a clean
    # bill of health for a batch nobody has read the source against.
    blob["trace_only"] = True
    return blob


def _resolve_app_and_scenario(store: TraceStore, scenario_id: str) -> tuple[Any, Any]:
    """The scenario and its app model, or the scenario and None.

    A scenario with an ``app_ref`` the registry does not know is treated as
    unmodelled rather than refused: the run happened, its trace is real, and a
    missing route table is a smaller loss than a page that will not open.
    """
    from .live import _is_simple_name

    registry = defect_scenarios()
    if scenario_id in registry:
        scenario = registry[scenario_id]
    else:
        # The id can come straight from a report query string, so it is checked
        # before it is joined onto the store (F-03). ``store.load_scenario``
        # repeats the check; this keeps a bad id a 404 rather than a traceback.
        if not _is_simple_name(scenario_id):
            raise RunNotFound(scenario_id)
        path = store.root / "scenarios" / f"{scenario_id}.json"
        if not path.exists():
            raise RunNotFound(scenario_id)
        scenario = store.load_scenario(scenario_id)
    factory = APPS.get(scenario.app_ref or "")
    return scenario, (factory() if factory else None)


class _StandInApp:
    """The two fields ``report_data`` reads when there is no application model.

    A folder-and-goal run deliberately has no declarative model of the app, so
    there is no necessary route, no screen table and no minimum action count.
    Inventing any of them would fabricate the comparison the product exists to
    make, so this supplies only the display name and leaves the route empty —
    the honest value, and the reason the page shows a notice instead of a
    statistics strip (§4.1).
    """

    def __init__(self, scenario: Any) -> None:
        self.id = scenario.id
        folder = getattr(scenario, "repo_ref", "") or ""
        self.name = Path(folder).name if folder else scenario.id


def _trace_only_analysis(store: TraceStore, scenario: Any) -> ScenarioAnalysis:
    """Facts, episodes and the modal route, from the trace and nothing else.

    Every input here is read back from the store, so the run page is honest with
    no app model, no reviewer and no second chance at the run. The findings are
    whatever a source review already wrote (``findings.json``), because that is
    the only correctness key a folder-and-goal run has (§2.1, §4.1).
    """
    from ..analyzer import analyze_run, segment_episodes
    from ..consensus import compute

    analysis = ScenarioAnalysis(scenario=scenario, app=_StandInApp(scenario))
    runs = store.runs_for(scenario.id)
    for run in runs:
        if run.is_app_failure:
            analysis.runs.append(run)
        else:
            analysis.infra_runs.append(run)

    ordered = sorted(
        (r for r in runs if r.started_at),
        key=lambda r: (r.ended_at or r.started_at, r.id),
    )
    latest = ordered[-1] if ordered else (runs[-1] if runs else None)
    if latest is not None:
        analysis.agent_model = latest.agent_model
        analysis.substrate = latest.substrate
        analysis.agent_version = latest.agent_version

    titles: dict[str, str] = {}
    for run in analysis.runs:
        states = load_states(store, run.id)
        analysis.states_by_run[run.id] = states
        for info in states.values():
            screen_id = str(info.get("screen_id") or "")
            if screen_id:
                titles.setdefault(screen_id, str(info.get("title") or screen_id))
    analysis.screen_titles = titles

    for run in analysis.runs:
        facts = analyze_run(
            run, necessary_states=None, state_screen_titles=titles, necessary_actions=0
        )
        analysis.analyses[run.id] = facts
        analysis.episodes[run.id] = segment_episodes(facts, run, titles)
        analysis.probe_records[run.id] = load_probe_records(store, run)

    analysis.consensus = compute(analysis.runs, analysis.states_by_run)

    from ..schema import RunType

    if getattr(scenario, "run_type", RunType.COMPREHENSION) is RunType.ADVERSARIAL:
        from ..adversarial import adversarial_stats, build_attempts, compose_findings

        def screen_for(run, step_index):
            states = analysis.states_by_run.get(run.id, {})
            step = next((s for s in run.steps if s.index == step_index), None)
            return states.get(step.state_ref, {}).get("screen_id", "") if step else ""

        for run in analysis.runs:
            rebuilt = build_attempts(run, scenario)
            previous = {a.id: a for a in run.attempts}
            for attempt in rebuilt:
                if attempt.id in previous and previous[attempt.id].validated:
                    attempt.validated = True
            run.attempts = rebuilt
            analysis.attempts_by_run[run.id] = rebuilt
        analysis.findings, analysis.leads = compose_findings(
            scenario, analysis.runs, screen_for=screen_for
        )
        analysis.stats = adversarial_stats(analysis)
        analysis.suppressed = []
        return analysis

    analysis.findings = [
        finding for run in runs for finding in store.load_findings(run.id)
    ]
    analysis.findings.sort(key=lambda f: -f.severity)
    analysis.suppressed = []
    return analysis


def _trace_only_notices(scenario: Any) -> list[dict[str, str]]:
    """What the page has to say about the half it cannot show. §8.1.

    Not an apology: a statement of which correctness key produced what is on the
    page, and the one command that supplies the other when you want it.
    """
    from ..schema import RunType

    if getattr(scenario, "run_type", RunType.COMPREHENSION) is RunType.ADVERSARIAL:
        from ..adversarial import NO_ASSURANCE_CAVEAT

        scope = getattr(scenario, "scope", None)
        hosts = ", ".join(scope.allowed_hosts) if scope is not None else "none"
        att = scope.attestation if scope is not None else None
        return [
            {
                "kind": "info",
                "title": "What this run is.",
                "body": (
                    "An attack run: an agent was given an objective and the "
                    "screen, inside a scope declared in advance. The scope here "
                    f"is {hosts}, attested by "
                    f"{att.signer if att is not None else 'nobody'}"
                    + (f" at {att.at}" if att is not None else "")
                    + f", in {getattr(scenario, 'knowledge_mode', 'black')}-box "
                    "mode. Nothing outside that scope could be reached."
                ),
            },
            {
                "kind": "info",
                "title": "What the result means.",
                "body": NO_ASSURANCE_CAVEAT,
            },
            {
                "kind": "info",
                "title": "Where the attempts are.",
                "body": (
                    "The Attacks screen groups the steps into attempts and shows "
                    "each outcome, the scope decision, and the control that held. "
                    "Only an attempt whose reproduction steps replay becomes a "
                    "finding; the rest are leads and are listed there."
                ),
            },
        ]

    folder = getattr(scenario, "repo_ref", "") or "<folder>"
    scenario_id = getattr(scenario, "id", "")
    notices = [
        {
            "kind": "info",
            "title": "What this run is.",
            "body": (
                "This run has no model of the application, which is the point of "
                "a folder-and-goal run: a model that was told nothing about your "
                "files tried to reach the goal, and what it did is recorded here "
                "step by step. Nothing on this page was shown to it."
            ),
        },
        {
            "kind": "info",
            "title": "Where the necessary path comes from.",
            # body_html keeps the folder path marked as quoted-back data, so the
            # §8.1 word guard scans our copy and not the machine's own paths.
            "body_html": (
                "There is no statistics strip because a necessary route is "
                "derived from a model of the application, and this run has none. "
                "Read your own source against this trace with "
                f'<code>python -m clickthrough review --folder '
                f'<span data-quoted>{esc(folder)}</span> '
                f"--scenario {esc(scenario_id)}</code> — that is the other half "
                "of the folder's job (§4.1), and it runs strictly downstream of "
                "the trace."
            ),
        },
    ]
    return notices


def write_analyses(store: TraceStore, scenario_id: str) -> list[Path]:
    """Write each agent's run up as Markdown, beside its own trace.

    Written when the run finishes rather than when somebody opens a page. The
    value of the file is that it sits in the store next to the evidence it
    describes, ready to be handed to a coding session without this tool
    running at all.

    One file per agent. A swarm's agents are separate attempts at one goal, and
    a single document covering the batch would average away the disagreement
    between them, which is the part worth reading.
    """
    from .markdown import analysis as render_analysis

    blob = run_blob(store, scenario_id)
    written: list[Path] = []
    for run in blob.get("runs") or []:
        run_id = str(run.get("id") or "")
        if not run_id or not (store.root / run_id).is_dir():
            continue
        text = render_analysis(
            blob, run, screens=lambda ref: store.read_artifact(ref, "")
        )
        path = store.root / run_id / "analysis.md"
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


def live_for_scenario(store: TraceStore, scenario_id: str) -> str | None:
    """The agent run of this batch that is being written right now, if any.

    A run in progress has no ``run.json`` and so no recorded scenario id; its
    directory name is the batch's id followed by the model, substrate and index,
    which is the only handle there is on a run that has not finished. A run that
    started before this batch cannot match, because the batch id is the prefix.
    """
    prefix = scenario_id + "-"
    for run_id in in_progress_run_ids(store):
        if run_id.startswith(prefix):
            return run_id
    return None


def build_live(store: TraceStore, scenario_id: str) -> dict[str, Any] | None:
    run_id = live_for_scenario(store, scenario_id)
    if not run_id:
        return None
    return live_payload(store, run_id)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


def welcome_info(store: TraceStore) -> dict[str, Any]:
    """The three steps, and whether each is already done. §2.10.

    "Already done" is read from the same sources the pages read: whether a key
    resolves and whether a run exists. Nothing is tracked separately, so a
    person who set the tool up from the command line never sees a step telling
    them to do what they have already done.
    """
    from ..runapp import browser_available, credential_status

    has_key = bool(credential_status().get("configured"))
    rows = runs_index(store)
    has_run = bool(rows)
    has_browser = browser_available()

    steps = [
        {
            "title": "Give it a key",
            "body": (
                "The navigating is done by a model, and you bring your own key. "
                "It is stored outside this project and never shown back."
            ),
            "why": (
                "Not done yet, so a run cannot start."
                if not has_key
                else "Done. The key in use is shown on the settings page."
            ),
            "done": has_key,
            "href": "/settings",
            "action": "Add your key",
        },
        {
            "title": "Point it at an application",
            "body": (
                "A folder on this machine, or an address the application is "
                "already being served on. The folder also becomes the key that "
                "says what was necessary, so it is worth pointing at the real "
                "one."
            ),
            "why": (
                "The browser substrate is missing, so a run cannot start. The "
                "settings page names the one command that installs it."
                if not has_browser
                else "A run has been made, so this is set up."
                if has_run
                else "Not done yet."
            ),
            "done": has_run,
            "href": "/new",
            "action": "Start a run",
        },
        {
            "title": "Read what came back",
            "body": (
                "The report says which screens cost the most steps, where a run "
                "stopped, and which controls were read as something other than "
                "what they say."
            ),
            "why": (
                "Waiting on a run."
                if not has_run
                else "Open a run from the projects list."
            ),
            "done": has_run,
            "href": "/",
            "action": "Open the projects",
        },
    ]
    return {"steps": steps}


def bundles_for(store: TraceStore, project_key: str) -> list[Any]:
    """This project's bundles, most recently made first."""
    return sorted(
        (b for b in store.load_bundles() if b.project_key == project_key),
        key=lambda b: (b.created_at, b.id),
        reverse=True,
    )


def bundle_view(store: TraceStore, bundle: Any, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A bundle resolved against the store.

    ``missing`` is reported rather than dropped. A bundle is a comparison
    somebody chose, and one that silently loses a run because its trace was
    pruned becomes a different comparison without saying so.
    """
    index = {
        str(r.get("id")): r
        for r in (rows if rows is not None else runs_index(store))
    }
    found: list[dict[str, Any]] = []
    missing: list[str] = []
    for run_id in bundle.run_ids:
        row = index.get(str(run_id))
        if row is None:
            missing.append(str(run_id))
        else:
            found.append(row)
    return {"bundle": bundle, "runs": found, "missing": missing}


def bundle_id_for(project_key: str, name: str) -> str:
    """Stable, so re-submitting a name updates that bundle rather than adding one.

    Two bundles with the same name on the same application is not a thing anybody
    means; the second submission is an edit. Renaming is therefore a new bundle,
    which is the honest reading of "save this as something else".
    """
    digest = hashlib.sha256(f"{project_key}\n{name}".encode("utf-8")).hexdigest()[:10]
    return f"{slug(name) if name else 'bundle'}-{digest}"


def create_bundle(
    store: TraceStore, *, name: str, project_key: str, run_ids: list[str]
) -> Any:
    from ..schema import Bundle

    bundle = Bundle(
        id=bundle_id_for(project_key, name),
        name=name,
        project_key=project_key,
        run_ids=[str(r) for r in run_ids],
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    store.save_bundle(bundle)
    return bundle


def calibration_info(store: TraceStore) -> dict[str, Any]:
    """What the labels collected so far say about the model's confidence. §7.

    The feedback loop, read back. A label is a verdict left on a finding —
    confirmed or dismissed — and it is the only ground truth this product has
    that did not come from a model. §7 turns those into a slope and a floor per
    question family, and this is the page that says whether that has happened
    yet and how close each family is.

    Two things it deliberately does not do. It does not average the families
    into one trustworthiness figure, because the whole point of §7 is that
    calibration error runs in different directions by question family and a
    single number hides exactly that. And it does not call a label ground truth
    about the *observation*: a dismissed finding disputes the interpretation of
    what the agent did, never the fact that it did it, which is the determinism
    seam again (§5) and the reason facts are never calibrated.
    """
    from ..calibration import (
        DEFAULT_FLOOR,
        MIN_LABELS,
        CalibrationStore,
        expected_calibration_error,
        observations_from_labels,
    )

    labels = store.load_labels()
    profiles = CalibrationStore(store.root / "calibration")

    # A label names a finding, and the finding is what says which question
    # family the verdict is about. A finding that is no longer in the store —
    # its run was pruned — leaves a label that decides nothing, which is
    # counted rather than dropped, because a shrinking label stream is worth
    # seeing.
    judgments: dict[str, list[tuple[str, float]]] = {}
    findings: dict[str, Any] = {}
    for label in labels:
        if label.finding_id in findings:
            continue
        finding = store.find_finding(label.finding_id)
        if finding is None:
            continue
        findings[label.finding_id] = finding
        judgments[label.finding_id] = [
            (j.kind.value, float(j.confidence)) for j in finding.judgments
        ]

    orphans = sum(1 for label in labels if label.finding_id not in findings)

    by_tenant: dict[str, list[Any]] = {}
    for label in labels:
        by_tenant.setdefault(label.tenant_id or "", []).append(label)

    # A tenant may have a fitted profile and no labels in this store — the
    # labels were left somewhere else, or the store was pointed at a different
    # directory. Its profiles are still worth showing, so tenants come from
    # both sides.
    for path in sorted(profiles.root.glob("*__*.json")):
        by_tenant.setdefault(path.name.split("__", 1)[0], [])

    tenants: list[dict[str, Any]] = []
    for tenant in sorted(by_tenant):
        tenant_labels = list(by_tenant[tenant])
        pairs = observations_from_labels(tenant_labels, judgments)
        stored = profiles.load_all(tenant) if tenant else {}

        families = []
        for family in sorted(set(pairs) | set(stored)):
            profile = stored.get(family)
            n_labels = len(pairs.get(family, ()))
            if profile is not None:
                n_labels = max(n_labels, int(profile.n_labels))
            ece = profile.ece if profile is not None else None
            live = expected_calibration_error(pairs.get(family, ()))
            families.append(
                {
                    "family": family,
                    "n_labels": n_labels,
                    "needed": max(0, MIN_LABELS - n_labels),
                    "ready": n_labels >= MIN_LABELS,
                    "ece": live if live is not None else ece,
                    "ece_fitted": ece,
                    "floor": profile.floor if profile is not None else DEFAULT_FLOOR,
                }
            )

        # The disagreement the page exists to show: a finding the *deterministic*
        # analyzer raised that a person dismissed. It has no model opinion to
        # blame, so it is the one case where the proxy itself was wrong.
        def deterministic(finding: Any) -> bool:
            return not finding.judgments

        disputed = [
            {
                "finding_id": label.finding_id,
                "summary": str(findings[label.finding_id].summary),
                "kind": str(findings[label.finding_id].kind),
                "screen": str(findings[label.finding_id].screen_ref),
            }
            for label in tenant_labels
            if label.verdict == "dismissed"
            and label.finding_id in findings
            and deterministic(findings[label.finding_id])
        ]

        # Only findings somebody labelled, which is why these two are named for
        # that rather than for what the analyzer raised.
        labelled = [f for f in findings.values() if f.tenant_id == tenant]
        tenants.append(
            {
                "tenant": tenant,
                "total": len(tenant_labels),
                "confirmed": sum(1 for x in tenant_labels if x.verdict == "confirmed"),
                "dismissed": sum(1 for x in tenant_labels if x.verdict == "dismissed"),
                "families": families,
                "disputed_deterministic": disputed,
                "labelled_deterministic": sum(1 for f in labelled if deterministic(f)),
                "labelled_model": sum(1 for f in labelled if not deterministic(f)),
            }
        )

    return {
        "labels": len(labels),
        "orphans": orphans,
        "min_labels": MIN_LABELS,
        "default_floor": DEFAULT_FLOOR,
        "tenants": tenants,
        "calibration_dir": str(profiles.root),
    }


def setup_info() -> dict[str, Any]:
    """The model configuration a run will use, and whether a run can start.

    The page is the same two facts ``python -m clickthrough model`` reports, plus
    the stored key's *display surface* — never the key. Resolution order is the
    module's, not this page's: environment beats the stored file, the stored file
    beats the default, which is what makes a saved setting take effect with no
    other change (§2.7).
    """
    from ..deps import local_interpreter, missing_extra
    from ..model.config import ModelConfig, available, explain_unavailable
    from ..model.providers import entries as provider_entries, get as get_provider
    from ..runapp import browser_available, credential_status

    config = ModelConfig.from_env()
    price = config.price()
    stored = credential_status()
    spec = get_provider(config.provider)

    info: dict[str, Any] = {
        "sdk_present": available(config.protocol),
        "sdk_error": explain_unavailable(config.protocol),
        "provider": config.provider,
        "provider_label": spec.label,
        "provider_note": spec.note,
        "protocol": config.protocol,
        "providers": provider_entries(),
        "effort_levels": list(EFFORT_LEVELS),
        "interpreter": local_interpreter(),
        "browser_present": browser_available(),
        "browser_error": missing_extra(
            "the browser substrate",
            "pip install playwright && playwright install chromium",
        ),
        "model": config.model,
        "effort": config.effort,
        "max_tokens": config.max_tokens,
        "timeout": config.timeout,
        "max_retries": config.max_retries,
        "price": (
            f"${price[0]:.2f} / ${price[1]:.2f} per 1M tokens" if price else ""
        ),
        "base_url": stored["base_url"] or "",
        "stored_model": stored["model"] or "",
        "stored_effort": stored["effort"] or "",
        "stored_base_url": stored["base_url"] or "",
        "key_configured": stored["configured"],
        "key_fingerprint": stored["fingerprint"],
        "key_source": stored["source"],
        "key_path": stored["path"],
    }
    # A run needs both halves: a substrate with pixels, and a key to reason with.
    info["run_ready"] = bool(info["browser_present"] and info["key_configured"])
    return info
