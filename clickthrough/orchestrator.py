"""Orchestrator. Design §2.2.

Queues and schedules the run fan-out, manages retries, and — critically —
classifies failures as **infrastructure** versus **application**. A crashed
container or a failed screenshot must never enter the app-failure metrics.
Separate types, separate counters, separate reporting.

The classification is done before the run touches the store, so a broken
harness cannot even reach the analyzer as an application event.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .apps.base import App
from .pipeline import analyze_scenario, save_snapshot
from .reviewer.deterministic import DeterministicReviewer
from .runner.agent import AgentRunner, RunConfig
from .runner.browser import BrowserSession
from .runner.scoped import ScopedBrowser
from .schema import FailureClass, Run, RunType, Scenario, Outcome, utc_now
from .scope import ScopeGuard
from .severity import compose  # noqa: F401  (re-exported for callers' convenience)
from .store import TraceStore
from .vlm.base import VisionPolicy, assert_observation_clean, contamination_tokens


# Failure modes the harness itself can exhibit. Each is infrastructure, never
# an application failure. §11 fault-injection tests assert this.
INFRA_FAULTS = (
    "container_killed",
    "screenshot_failed",
    "network_throttled",
    "model_unavailable",
    "harness_timeout",
    "broken_screenshot_pipeline",
    # The probe was answered, and the answer was not an action: a schema the
    # endpoint ignored, a truncated reply, a gateway that answered in prose.
    "unusable_model_reply",
)


# How many agents a swarm runs at once. Each one holds a real browser and the
# screenshots it takes, so this is a memory bound as much as a speed one.
ENV_WORKERS = "CLICKTHROUGH_WORKERS"
DEFAULT_WORKERS = 4


def worker_count(n_runs: int) -> int:
    """How many agents to run at once, or 1 when there is nothing to overlap.

    Read from the environment at call time so a machine that can afford more
    browsers can say so without a code change, and clamped to the number of
    agents so a swarm of two does not start four threads.
    """
    raw = os.environ.get(ENV_WORKERS, "").strip()
    try:
        wanted = int(raw) if raw else DEFAULT_WORKERS
    except ValueError:
        wanted = DEFAULT_WORKERS
    return max(1, min(wanted, max(1, n_runs)))


@dataclass
class RunPlan:
    scenario: Scenario
    # None when the application is somebody else's and nobody has a model of it
    # — the folder-and-goal path (§2.1). The orchestrator does not care: a
    # browser is a browser, and a run is a run.
    app: App | None
    policy_factory: Callable[[], VisionPolicy]
    n_runs: int = 8
    config: RunConfig = field(default_factory=RunConfig)
    # Where a run starts. Ignored for a modelled app, whose start screen says so.
    start_url: str = ""
    # The target's credentials for a grey-box run. The model sees placeholders;
    # the runner substitutes values only at the keyboard and redacts evidence.
    credentials: Any = None
    # Injected faults, one entry per run index. Test-only.
    faults: dict[int, str] = field(default_factory=dict)
    max_retries: int = 1
    # How many agents run at once. One keeps the sequential path exactly as it
    # was, which is what every existing caller gets; a swarm asks for more.
    workers: int = 1


@dataclass
class OrchestrationReport:
    scenario_id: str
    run_ids: list[str] = field(default_factory=list)
    app_runs: int = 0
    infra_runs: int = 0
    retried: list[str] = field(default_factory=list)
    classification: dict[str, str] = field(default_factory=dict)


class Orchestrator:
    def __init__(
        self,
        store: TraceStore,
        browser_factory: Callable[[App | None], BrowserSession],
    ) -> None:
        self.store = store
        self.browser_factory = browser_factory

    def execute(self, plan: RunPlan) -> OrchestrationReport:
        report = OrchestrationReport(scenario_id=plan.scenario.id)
        # Refused here, before a single browser starts. §16.1 says the
        # orchestrator rejects an unattested run rather than warning about it:
        # a warning is a run that happens anyway.
        plan.scenario.validate()
        model = getattr(plan.policy_factory(), "identity", "unknown")

        self.store.save_scenario(plan.scenario)

        workers = max(1, min(plan.workers, plan.n_runs))
        if workers > 1:
            results = self._swarm(plan, model, workers)
        else:
            results = [self._one(plan, model, index) for index in range(plan.n_runs)]

        # Merged in index order however the work was run, so a cohort is built
        # the same way whether one worker or eight produced it.
        for run_id, classification, retried in results:
            report.run_ids.append(run_id)
            report.classification[run_id] = classification
            if retried:
                report.retried.append(run_id)
            if classification == FailureClass.INFRA.value:
                report.infra_runs += 1
            else:
                report.app_runs += 1

        return report

    def _swarm(
        self, plan: RunPlan, model: str, workers: int
    ) -> list[tuple[str, str, bool]]:
        """Dispatch every agent at once, a few at a time.

        The agents of a swarm are independent by construction: each gets its
        own substrate, its own policy and its own trace directory. Running them
        one after another made a large swarm a long wait for no reason, and the
        previews now show a run advancing, which is worth watching only if it
        advances while somebody is looking.

        Bounded rather than unbounded. Every run holds a real browser and the
        screenshots it takes, so twenty-four at once is twenty-four Chromium
        processes; a handful at a time finishes promptly without the machine
        swapping. Results come back in index order regardless of which finished
        first.
        """
        results: list[tuple[str, str, bool] | None] = [None] * plan.n_runs
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(self._one, plan, model, index): index
                for index in range(plan.n_runs)
            }
            for future in as_completed(futures):
                results[futures[future]] = future.result()
        return [r for r in results if r is not None]

    def _one(self, plan: RunPlan, model: str, index: int) -> tuple[str, str, bool]:
        """One agent, from its own substrate to its own trace directory."""
        fault = plan.faults.get(index)
        attempt = 0
        retried = False

        while True:
            config = _config_with_fault(plan.config, fault)
            # A policy per run, not per batch. It carries the trail it has
            # walked and the money it has spent, and two runs sharing one would
            # interleave both — which a swarm makes certain rather than
            # unlikely.
            policy = plan.policy_factory()
            runner = AgentRunner(
                self.store, plan.scenario, plan.app, policy, config,
                start_url=plan.start_url,
                credentials=plan.credentials,
            )
            browser = self._browser_for(plan)
            # The substrate is part of the run's identity, so a real Chromium
            # and the simulated page model do not overwrite each other's traces
            # or get averaged into one cohort (see ``analyze_scenario``).
            # Deterministic across retries.
            substrate = getattr(browser, "substrate", type(browser).__name__)
            run_id = f"{plan.scenario.id}-{model}-{substrate}-{index:02d}"
            try:
                run = runner.run(browser, run_id)
            except Exception as exc:  # noqa: BLE001 — harness faults are data
                # The runner saves a run that failed part-way, carrying the
                # steps it had already taken. Overwriting that with a fresh
                # empty run is how thirty-four steps of real navigation became
                # "0 steps, crashed". Only a run that never got far enough to
                # record anything needs one built here.
                if self.store.run_exists(run_id):
                    run = self.store.load_run(run_id)
                else:
                    run = self._infra_run(
                        plan, run_id, model, substrate, type(exc).__name__, str(exc)
                    )
                    self.store.save_run(run)
            finally:
                # The runner closes a browser it finished with, but a run that
                # raised never reached that line. Leaking one is not merely
                # untidy: an abandoned browser engine leaves its event loop
                # behind, and the *next* browser then refuses to start with a
                # message about asyncio that says nothing about the run that
                # actually failed.
                _close_quietly(browser)

            if run.failure_class is FailureClass.INFRA and attempt < plan.max_retries:
                # Retry once; a transient harness fault should not consume a
                # slot in the cohort.
                attempt += 1
                retried = True
                continue
            break

        classification = run.failure_class.value if run.failure_class else "application"
        return run_id, classification, retried

    def _browser_for(self, plan: RunPlan) -> BrowserSession:
        """The substrate for one agent, scoped when the run is adversarial.

        Wrapped here rather than in the factory so every caller — including the
        replay validator, which gets the same factory — inherits enforcement
        without having to remember it.
        """
        browser = self.browser_factory(plan.app)
        if plan.scenario.run_type is RunType.ADVERSARIAL:
            if not isinstance(browser, ScopedBrowser):
                if plan.scenario.scope is None:
                    raise ValueError(
                        "an adversarial run reached the orchestrator without a scope"
                    )
                browser = ScopedBrowser(browser, ScopeGuard(plan.scenario.scope))
        return browser

    def _infra_run(
        self,
        plan: RunPlan,
        run_id: str,
        model: str,
        substrate: str,
        kind: str,
        detail: str,
    ) -> Run:
        run = Run(
            id=run_id,
            scenario_id=plan.scenario.id,
            agent_model=model,
            substrate=substrate,
            started_at=utc_now(),
            ended_at=utc_now(),
            outcome=Outcome.CRASHED,
            failure_class=FailureClass.INFRA,
        )
        run.notes.append(f"infrastructure failure ({kind}): {detail}")
        return run


def _close_quietly(browser: BrowserSession) -> None:
    """Close a substrate, whether or not it thinks it is already closed.

    Closing twice has to be safe — the runner closes on its own path and this
    runs after it — so a substrate that raises on a second close is a substrate
    bug, and it is not one worth failing a run over.
    """
    close = getattr(browser, "close", None)
    if not callable(close):
        return
    try:
        close()
    except Exception:  # noqa: BLE001 — nothing here is worth masking the first fault
        pass


def _config_with_fault(base: RunConfig, fault: str | None) -> RunConfig:
    config = RunConfig(
        max_steps=base.max_steps,
        think_seconds=base.think_seconds,
        screenshot=base.screenshot,
        check_contamination=base.check_contamination,
        infra_failure=base.infra_failure,
    )
    if fault:
        config.infra_failure = fault
    return config


def scoped_factory(
    scenario: Scenario, factory: Callable[[App | None], BrowserSession]
) -> Callable[[App | None], BrowserSession]:
    """A browser factory that cannot produce an unscoped adversarial session."""

    def make(app: App | None) -> BrowserSession:
        browser = factory(app)
        if scenario.run_type is RunType.ADVERSARIAL and not isinstance(
            browser, ScopedBrowser
        ):
            if scenario.scope is None:
                raise ValueError("an adversarial run has no scope to enforce")
            browser = ScopedBrowser(browser, ScopeGuard(scenario.scope))
        return browser

    return make


def run_scenario(
    store: TraceStore,
    scenario: Scenario,
    app: App,
    browser_factory: Callable[[App | None], BrowserSession],
    policy_factory: Callable[[], VisionPolicy],
    n_runs: int = 8,
    faults: dict[int, str] | None = None,
    is_contaminated: bool = True,
) -> OrchestrationReport:
    """Fan out N runs, then analyse. The whole pipeline in one call."""
    plan = RunPlan(
        scenario=scenario,
        app=app,
        policy_factory=policy_factory,
        n_runs=n_runs,
        faults=faults or {},
    )
    factory = scoped_factory(scenario, browser_factory)
    report = Orchestrator(store, factory).execute(plan)
    analysis = analyze_scenario(
        store,
        scenario,
        app,
        DeterministicReviewer(),
        browser_factory=factory,
    )
    save_snapshot(store, analysis)
    return report
