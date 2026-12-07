"""Starting a run, from anywhere that is not exactly one command line. §2.1.

``explore`` is the product's entry point, and the review server offers the same
one from a form. Both have to do the same thing, so the mechanics live here and
the CLI calls in rather than the other way round: two implementations of "start
the application, dispatch N agents at it, stop it" would drift, and the drift
would show up as the browser measuring something the command line does not.

The second thing this module owns is the piece a form needs and a terminal does
not. A run takes minutes, so the server cannot wait for it inside a request:
:class:`RunJobs` starts it on a background thread and keeps the three answers a
submitted form actually has — not started yet, running, and failed to start —
so the page can say which one it is rather than showing a spinner over nothing.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .schema import Scenario, utc_now


class RunUnavailable(RuntimeError):
    """A run cannot start here — a missing extra, or no model configured.

    Distinct from a launch failure: nothing was started, and the message is the
    fix rather than a symptom (``deps.missing_extra`` writes it).
    """


def slug(text: str, limit: int = 40) -> str:
    """A stable short id from a goal sentence, for run ids and directories."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (cleaned[:limit].rstrip("-")) or "goal"


def parse_sanctioned(specs: list[str] | None) -> list:
    """Turn ``"/verify: the email step is deliberate"`` into declared intent. §4.3.

    The screen is named by its URL path, because for an application nobody has a
    model of that is the only name a screen has. The reasoning is the person's
    own words and travels with the declaration, so a reviewer reading it later
    can tell a deliberate safeguard from a bug rather than being told to assume.
    """
    from .schema import SanctionedFriction

    out = []
    for spec in specs or ():
        path, _, description = spec.partition(":")
        if not path.strip():
            continue
        out.append(
            SanctionedFriction(
                screen_ref=path.strip(),
                description=description.strip()
                or "declared intentional; treat as intentional-but-costly, not a defect",
            )
        )
    return out


def scenario_for(
    *,
    folder: str | Path | None = None,
    goal: str,
    success: str | None = None,
    label: str = "local",
    sanctioned: list[str] | None = None,
    url: str = "",
    start: str = "",
    run_type: str = "comprehension",
    objective_class: str = "",
    knowledge_mode: str = "black",
    allowed_hosts: list[str] | None = None,
    forbidden_actions: list[str] | None = None,
    rate_limit: int = 0,
    attest: str = "",
    attest_statement: str = "",
    success_text: str = "",
    success_url: str = "",
    blast_radius: int = 0,
    production: bool = False,
    credentials_ref: str = "",
) -> Scenario:
    """The scenario a folder-and-goal run is recorded under. §2.1.

    The goal names the run, and the folder is the ``repo_ref`` — the source the
    reviewer reads later, strictly downstream and never shown to an agent
    (§2.3). ``label`` is the store's tenant field: one person's workspace, so it
    defaults to a single label and exists for the labelling loop, not for
    anybody's account.

    A **target** is recorded as it was given, not inferred. ``folder`` may be
    absent: a run against a site that is already serving needs no folder to
    reach it, and the folder's only other job is the correctness key a source
    review reads — which is a thing that cannot happen for a site whose source
    nobody has. Recording the address as well is what lets a run be filed under
    what it was actually pointed at.
    """
    from .schema import Attestation, KnowledgeMode, RunType, Scope, utc_now

    goal = goal.strip()
    kind = RunType(run_type)
    scope = None
    if kind is RunType.ADVERSARIAL:
        scope = Scope(
            allowed_hosts=tuple(allowed_hosts or ()),
            forbidden_actions=tuple(forbidden_actions or ()),
            rate_limit=max(0, int(rate_limit)),
            attestation=Attestation(attest, utc_now(), attest_statement) if attest else None,
            production=production,
        )
    signal: dict[str, Any] = {}
    if success_text:
        signal = {"kind": "text", "value": success_text}
    elif success_url:
        signal = {"kind": "url", "value": success_url}
    if blast_radius:
        signal["blast_radius"] = int(blast_radius)

    scenario = Scenario(
        id=f"explore-{slug(goal)}",
        tenant_id=label or "local",
        goal_text=goal,
        success_condition=success or f"The goal is accomplished: {goal}",
        repo_ref=str(Path(folder).expanduser().resolve()) if folder else None,
        target_url=url.strip(),
        target_start=start.strip(),
        # §4.3: the minimal path through source is not automatically the humane
        # one. A confirmation dialog on a destructive action presents as an
        # unnecessary screen, and without a way to say so the report tells a
        # customer their good decision is a bug — which is how an engineering
        # reader comes to dismiss the whole report.
        sanctioned_frictions=parse_sanctioned(sanctioned),
        app_ref=None,
        run_type=kind,
        knowledge_mode=KnowledgeMode(knowledge_mode),
        objective_class=objective_class.strip(),
        success_signal=signal,
        scope=scope,
        credentials_ref=credentials_ref.strip() or None,
    )
    # The scope may still be missing its host when the target is a folder that
    # has not been started yet; ``execute_explore`` adds the address it finds
    # and validates there. Everything else is checked now, before a launch.
    if kind is RunType.ADVERSARIAL and scenario.scope and (
        scenario.scope.allowed_hosts
        or (scenario.credentials_ref and knowledge_mode != "grey")
    ):
        scenario.validate()
    return scenario


@dataclass
class ExploreResult:
    """What a finished run batch produced, plus the client that priced it."""

    report: Any
    client: Any
    base_url: str


def browser_available() -> bool:
    """Whether the real-browser extra can run here. Reported, never assumed."""
    try:
        from .runner.playwright_browser import available
    except ImportError:  # pragma: no cover — stdlib-only import path
        return False
    return available()


# --------------------------------------------------------------------------
# The credentials a run needs
# --------------------------------------------------------------------------


def credential_status() -> dict[str, Any]:
    """What a page may say about the stored key, and nothing more.

    Deliberately only the display surface ``credentials`` exposes: whether one is
    configured, which of the two places it came from, a fingerprint too short to
    reconstruct, and where the file is. The key itself has no accessor here, so a
    page built from this dict cannot render it even by accident (§2.7).
    """
    from . import credentials
    from .model.providers import get as get_provider

    stored = credentials.load()
    name = stored.active_provider()
    try:
        spec = get_provider(name)
    except ValueError:
        spec = None
    return {
        "configured": stored.configured,
        "fingerprint": stored.fingerprint(),
        "source": stored.source,
        "path": str(credentials.credentials_path()),
        "model": stored.model,
        "effort": stored.effort,
        "base_url": stored.effective_base_url,
        "provider": name,
        "provider_label": spec.label if spec else name,
        "protocol": spec.protocol if spec else "",
        "local": bool(spec.local) if spec else False,
    }


def save_model_settings(
    *,
    key: str = "",
    model: str | None = None,
    effort: str | None = None,
    base_url: str | None = None,
    provider: str | None = None,
) -> str:
    """Merge a submitted settings form with what is stored. "" or an error.

    A blank key field keeps that provider's stored key, so a setting can be
    changed without retyping a secret the page never shows back.

    **``None`` is not the same as ``""``.** ``None`` means the form did not
    carry that field at all, and the stored value is left alone; ``""`` means
    the field was submitted empty, which is a decision to go back to the
    default. The distinction matters because the page offers fewer settings
    than the store can hold — a model or a base URL set from the command line
    would otherwise be wiped by saving an API key on a page that never asked
    about them.

    Switching provider clears the model and base URL unless the form supplied
    new ones. A Claude model name sent to OpenAI, or an Anthropic proxy address
    sent to a local server, is a failure that looks like the provider being
    broken.
    """
    from . import credentials
    from .model.config import EFFORT_LEVELS
    from .model.providers import get as get_provider

    current = credentials.load()
    chosen_provider = (
        current.active_provider() if provider is None else provider.strip().lower()
    )
    try:
        get_provider(chosen_provider)
    except ValueError as exc:
        return str(exc)
    changed = chosen_provider != current.active_provider()

    merged_key = key.strip() or current.key_for(chosen_provider)
    keys = dict(current.keys)
    if merged_key:
        keys[chosen_provider] = merged_key

    chosen_effort = current.effort if effort is None else effort.strip()
    if chosen_effort and chosen_effort not in EFFORT_LEVELS:
        return f"effort {chosen_effort!r} is not one of {', '.join(EFFORT_LEVELS)}"
    chosen_model = (
        ("" if changed else current.model) if model is None else model.strip()
    )
    chosen_base = (
        ("" if changed else current.base_url) if base_url is None else base_url.strip()
    )
    credentials.save(
        credentials.StoredCredentials(
            api_key=merged_key,
            base_url=chosen_base,
            model=chosen_model,
            effort=chosen_effort,
            provider=chosen_provider,
            keys=keys,
        )
    )
    return ""


def clear_model_settings() -> None:
    """Forget the stored key. An exported environment variable is untouched."""
    from . import credentials

    credentials.clear()


def model_configured() -> bool:
    """Whether a run has a key to reach a model at all.

    Checked before a run is started rather than after: without this a run would
    launch the application and then fail at its first decision, which reads as
    the application breaking rather than as a missing credential.
    """
    from . import credentials

    return credentials.load().configured


def execute_explore(
    store,
    scenario: Scenario,
    *,
    folder: str | Path | None = None,
    start: str | None = None,
    url: str | None = None,
    agents: int = 3,
    watch: bool = False,
    no_video: bool = False,
    ready_timeout: float = 90.0,
    safety: Any = None,
    on_target=None,
) -> ExploreResult:
    """Run the folder-and-goal path to completion. Blocking by design.

    Exactly the work ``explore`` does: start the application from its folder,
    let a model that was told nothing about those files try to reach the goal by
    coordinate, then stop the application again. The caller decides where it
    runs — a terminal, or a thread behind the server (:class:`RunJobs`) — because
    how long it blocks is not this function's business.

    ``safety`` is the guard that refuses a click reading as consequential. It is
    passed to the substrate rather than to the probe, because the substrate is
    what acts — and a dry-run policy there makes every action recorded and none
    taken.

    Raises :class:`RunUnavailable` when an extra is missing (nothing started) and
    ``target.LaunchError`` when the application itself will not come up.
    """
    from .model.client import ModelClient
    from .model.config import explain_unavailable
    from .orchestrator import Orchestrator, RunPlan, scoped_factory, worker_count
    from .pipeline import analyze_scenario
    from .safety import SafetyPolicy
    from .schema import KnowledgeMode, RunType
    from .target import LaunchSpec, launch
    from .vlm.computer_use import ComputerUsePolicy

    if not browser_available():
        raise RunUnavailable(
            "explore needs the browser extra: "
            "pip install playwright && playwright install chromium"
        )
    client = ModelClient.from_env()
    if client is None:
        raise RunUnavailable(explain_unavailable())

    # Before the application is started, not after. A run whose endpoint cannot
    # answer in the shape the probe needs fails at its first decision, and the
    # cost of finding that out should not include booting somebody's app and a
    # browser first. One cheap call buys the answer either way, and the spend
    # report counts it.
    check = client.check_endpoint()
    if not check.ok:
        raise RunUnavailable(
            "the model endpoint cannot run this probe:\n"
            f"  {check.detail}\n"
            f"  model  : {check.model_identity or 'unknown'}"
            + (f"  (the endpoint served {check.model_version})" if check.model_version else "")
            + f"\n  asks   : structured answers {'yes' if check.structured_ok else 'NO'}"
            + f", images {'yes' if check.vision_ok else 'NO'}"
            + (f"\n  answer : {check.reply_text}" if check.reply_text else "")
            + (
                f"\n  image  : read {check.vision_answer!r}"
                if check.vision_answer
                else ""
            )
            + "\n\nNothing was started and no run was recorded. `clickthrough "
            "model --check` asks the same questions on its own."
        )

    # Credentials are resolved before the application is started. A missing
    # reference is a setup fault, and finding it after a launch would put the
    # failure at the wrong end of the run.
    target_credentials = None
    if (
        scenario.run_type is RunType.ADVERSARIAL
        and scenario.knowledge_mode is KnowledgeMode.GREY
        and scenario.credentials_ref
    ):
        from . import credentials as creds

        target_credentials = creds.load_app_credentials(scenario.credentials_ref)
        if target_credentials is None:
            raise RunUnavailable(
                f"credentials_ref {scenario.credentials_ref!r} is not stored; "
                "add it with `python -m clickthrough app-credentials --set "
                f"{scenario.credentials_ref}`. Nothing was started."
            )
    if scenario.run_type is RunType.ADVERSARIAL and scenario.scope is None:
        raise RunUnavailable(
            "an adversarial run needs a scope, an attestation, and at least one "
            "allowed host (design §16.1); nothing was started"
        )

    from .runner.playwright_browser import PlaywrightBrowser

    target = launch(
        LaunchSpec(
            folder=folder, command=start, url=url, ready_timeout=ready_timeout
        )
    )
    if on_target is not None:
        on_target(target)

    if scenario.run_type is RunType.ADVERSARIAL and scenario.scope is not None:
        # The host a folder run answers on is only known now. A scope that
        # named hosts keeps them; one that named none is the host the person
        # pointed the run at, which is the narrowest honest default.
        if not scenario.scope.allowed_hosts:
            from urllib.parse import urlsplit

            host = urlsplit(target.base_url).hostname or ""
            if not host:
                raise RunUnavailable(
                    f"could not read a host from {target.base_url!r}; pass "
                    "--allowed-host explicitly"
                )
            scenario.scope.allowed_hosts = (host,)
        scenario.validate()

    def policy_factory():
        return ComputerUsePolicy(
            client,
            credentials=target_credentials,
            objective_class=scenario.objective_class,
            technique="model-directed",
        )

    def raw_factory(_app):
        return PlaywrightBrowser(
            None,
            target.base_url,
            store=store,
            headless=not watch,
            record_video=not no_video,
            safety=safety,
        )

    # Scope wraps every substrate this path creates, including the replay
    # validator's: a validation pass must not be able to leave the scope the
    # original run was held to.
    factory = scoped_factory(scenario, raw_factory)

    try:
        report = Orchestrator(store, factory).execute(
            RunPlan(
                scenario=scenario,
                app=None,
                policy_factory=policy_factory,
                n_runs=agents,
                # A swarm runs several agents at once. One agent is one worker,
                # so an ordinary run is unchanged.
                workers=worker_count(agents),
                start_url=target.base_url + "/",
                credentials=target_credentials,
            )
        )
        if scenario.run_type is RunType.ADVERSARIAL:
            # Validate every achieved or claimed attempt against a fresh
            # substrate before anything is called a finding (§16.3). The
            # verdict is persisted on the trace, so a later page reads the same
            # answer without launching a browser to recompute it.
            analyze_scenario(
                store,
                scenario,
                None,
                browser_factory=factory,
                validate_adversarial=True,
            )
        # Every agent's run is written up in Markdown beside its own trace, so
        # the analysis is a thing in the store rather than a page that needs a
        # server to be running. A failure to write it is not worth losing the
        # run over: the trace is the evidence and the document is a reading of
        # it, and the trace is already saved.
        try:
            from .report.app import write_analyses

            write_analyses(store, scenario.id)
        except Exception:  # noqa: BLE001 — the trace outlives the write-up
            pass
    finally:
        # A run we started is ours to stop; an application the person already
        # had running is not, which is why ``started_here`` exists at all.
        if target.started_here:
            target.stop()

    return ExploreResult(report=report, client=client, base_url=target.base_url)


# --------------------------------------------------------------------------
# Background runs for the server
# --------------------------------------------------------------------------

# The two states that mean "the thread is still working". Anything else is a
# terminal answer the page can render as such.
ACTIVE_STATES = ("starting", "running")
TERMINAL_STATES = ("finished", "failed")


@dataclass
class RunJob:
    """One submitted run, from "not started yet" to its terminal state.

    ``state`` is the whole contract with the page: ``starting`` (the thread is
    launching the application), ``running`` (the application answered and agents
    are working), ``finished`` (traces written) or ``failed`` (nothing was
    measured, and ``error`` says why). ``run_ids`` is empty until ``finished``.
    """

    scenario_id: str
    folder: str
    goal: str
    label: str = "local"
    started_at: str = field(default_factory=utc_now)
    finished_at: str = ""
    state: str = "starting"
    detail: str = ""
    error: str = ""
    run_ids: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_STATES

    def snapshot(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "folder": self.folder,
            "goal": self.goal,
            "label": self.label,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "state": self.state,
            "active": self.active,
            "detail": self.detail,
            "error": self.error,
            "run_ids": list(self.run_ids),
        }


class RunJobs:
    """Background run batches, keyed on the scenario they record. §2.1.

    Keyed on the scenario id rather than a fresh token because that is what the
    traces are keyed on too: a second run of the same goal writes over the first
    batch's run ids (the store's own limitation, unchanged here), so pretending
    the two were distinct jobs would be the lie. Starting one replaces the
    other's entry, and the page says a run is already going rather than silently
    doing nothing.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, RunJob] = {}
        self._lock = threading.Lock()

    def get(self, scenario_id: str) -> RunJob | None:
        with self._lock:
            return self._jobs.get(scenario_id)

    def active(self) -> list[RunJob]:
        with self._lock:
            return [j for j in self._jobs.values() if j.active]

    def all(self) -> list[RunJob]:
        with self._lock:
            return list(self._jobs.values())

    def is_active(self, scenario_id: str) -> bool:
        job = self.get(scenario_id)
        return bool(job and job.active)

    def submit(
        self,
        store,
        scenario: Scenario,
        *,
        folder: str | Path,
        start: str | None = None,
        url: str | None = None,
        agents: int = 3,
        watch: bool = False,
        no_video: bool = False,
        ready_timeout: float = 90.0,
        dry_run: bool = False,
    ) -> RunJob:
        """Register a job and start it on a thread. Returns without blocking."""
        job = RunJob(
            scenario_id=scenario.id,
            folder=str(Path(folder).expanduser().resolve()),
            goal=scenario.goal_text,
            label=scenario.tenant_id,
        )
        with self._lock:
            self._jobs[scenario.id] = job
        thread = threading.Thread(
            target=self._run,
            args=(job, store, scenario, folder, start, url, agents, watch, no_video,
                  ready_timeout, dry_run),
            name=f"clickthrough-run-{scenario.id}",
            daemon=True,
        )
        thread.start()
        return job

    # -- the thread -------------------------------------------------------

    def _update(self, job: RunJob, **fields: Any) -> None:
        with self._lock:
            for key, value in fields.items():
                setattr(job, key, value)

    def _run(
        self,
        job: RunJob,
        store,
        scenario: Scenario,
        folder: str | Path,
        start: str | None,
        url: str | None,
        agents: int,
        watch: bool,
        no_video: bool,
        dry_run: bool,
        ready_timeout: float,
    ) -> None:
        def on_target(target) -> None:
            self._update(
                job,
                state="running",
                detail=f"application is up at {target.base_url}",
            )

        try:
            result = execute_explore(
                store,
                scenario,
                folder=folder,
                start=start,
                url=url,
                agents=agents,
                watch=watch,
                no_video=no_video,
                ready_timeout=ready_timeout,
                safety=SafetyPolicy.build(dry_run=dry_run),
                on_target=on_target,
            )
        except Exception as exc:  # noqa: BLE001 — the reason is the page's content
            self._update(
                job,
                state="failed",
                finished_at=utc_now(),
                error=f"{type(exc).__name__}: {exc}",
            )
            return
        self._update(
            job,
            state="finished",
            finished_at=utc_now(),
            run_ids=list(result.report.run_ids),
            detail=f"{len(result.report.run_ids)} agent run(s) written",
        )
