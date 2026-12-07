"""Command line entry point.

Every command maps to a stage of the recommended build sequence (§14), and each
can be run without the ones after it. That ordering is the point: slices 1–2
are a defensible product on their own, making observations only, and the
commands below let a reader confirm that by running the deterministic spine and
stopping before any model is involved.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .apps.adversarial_suite import scenarios as adversarial_scenarios
from .apps.defect_suite import APPS, scenarios
from .apps.registry import get_app
from .calibration import CalibrationStore, tenant_readiness
from .pipeline import analyze_scenario, judge_runs, save_snapshot
from .reviewer.deterministic import DeterministicReviewer
from .runner.simulated import SimulatedBrowser
from .store import TraceStore
from .vlm.scripted import PROFILES, ScriptedPolicy

# A probe is either the scripted stand-in, named by its profile, or the real
# vision model. One flag rather than two, because "which probe ran" is a single
# question and the cohort's identity is derived from the answer.
PROBE_CLAUDE = "claude"
PROBE_CHOICES = tuple(sorted(PROFILES)) + (PROBE_CLAUDE,)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _store(args) -> TraceStore:
    return TraceStore(args.runs)


def _configure_retrieval(args) -> None:
    """Point the reviewer at a read-only checkout, if one was named. §4.2.

    Configuration rather than argument-passing because retrieval is per-tenant
    and the pipeline is not the only thing that needs to find it. The path is
    read once, never written, and is only ever consulted downstream of a trace
    — nothing retrieved here can reach a test agent (§2.3).
    """
    path = getattr(args, "repo_config", None)
    if not path:
        return
    if not Path(path).is_file():
        raise SystemExit(f"no retrieval configuration at {path!r}")
    os.environ["CLICKTHROUGH_REPO_CONFIG"] = str(Path(path).resolve())


def _all_scenarios():
    """Both fixtures suites, one namespace. Their ids do not collide."""
    return {**scenarios(), **adversarial_scenarios()}


def _scenario(spec: str):
    known = _all_scenarios()
    if spec not in known:
        raise SystemExit(
            f"unknown scenario {spec!r}. Known: {', '.join(sorted(known))}"
        )
    scenario = known[spec]
    if not scenario.app_ref:
        raise SystemExit(f"scenario {spec!r} has no app_ref, so it cannot be run")
    return scenario, get_app(scenario.app_ref)


def _policy_for(args, scenario):
    """The probe for this scenario's run type.

    A comprehension run gets the scripted comprehension profile; an adversarial
    fixture gets the scripted adversary unless the real model was asked for, in
    which case it gets the computer-use probe with the objective class it must
    declare on every step.
    """
    from .schema import RunType

    if scenario.run_type is not RunType.ADVERSARIAL:
        return _policy(args.policy)
    if args.policy == PROBE_CLAUDE:
        from .model.client import ModelClient
        from .model.config import explain_unavailable
        from .vlm.computer_use import ComputerUsePolicy

        client = ModelClient.from_env()
        if client is None:
            raise SystemExit(explain_unavailable())
        return lambda: ComputerUsePolicy(
            client,
            objective_class=scenario.objective_class,
            technique="model-directed",
        )
    from .vlm.adversarial import AdversarialScriptedPolicy

    return lambda: AdversarialScriptedPolicy(scenario.objective_class)


def _policy(name: str):
    if name == PROBE_CLAUDE:
        from .model.client import ModelClient
        from .model.config import explain_unavailable
        from .vlm.anthropic import ClaudeVisionPolicy

        client = ModelClient.from_env()
        if client is None:
            raise SystemExit(explain_unavailable())
        return lambda: ClaudeVisionPolicy(client)
    if name not in PROFILES:
        raise SystemExit(
            f"unknown probe {name!r}. Known: {', '.join(sorted(PROBE_CHOICES))}"
        )
    return lambda: ScriptedPolicy(PROFILES[name])


def _model_client(args):
    """The model client for a command, or exit with a useful message."""
    from .model.client import ModelClient
    from .model.config import explain_unavailable

    client = ModelClient.from_env()
    if client is None:
        raise SystemExit(explain_unavailable())
    return client


def _pct(value) -> str:
    return "not available" if value is None else f"{value:.0%}"


def _num(value, places: int = 2) -> str:
    if value is None:
        return "not available"
    if isinstance(value, float):
        return f"{value:.{places}f}"
    return str(value)


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def cmd_apps(args) -> int:
    print("Comprehension defect suite (design §11). Each defect is a real pattern.\n")
    for app_id in sorted(APPS):
        app = APPS[app_id]()
        route = app.minimal_route()
        print(f"{app.id}  —  {app.name}")
        print(f"  {app.description}")
        actions = app.necessary_actions()
        print(
            f"  goal: {app.success_condition}\n"
            f"  minimal route ({len(route)} screen{'' if len(route) == 1 else 's'}, "
            f"{actions} action{'' if actions == 1 else 's'}): {' -> '.join(route)}"
        )
        if app.known_defects:
            print("  known defects:")
            for d in app.known_defects:
                node = f" [{d.node_ref}]" if d.node_ref else ""
                print(f"    - {d.kind} on {d.screen_ref}{node}")
                print(f"      {d.description}")
        else:
            print("  known defects: none — this is the negative control.")
        print()
    print(
        f"{len(APPS)} applications, "
        f"{sum(len(APPS[a]().known_defects) for a in APPS)} planted defects."
    )

    from .apps.registry import ADVERSARIAL_APPS

    print("\nAdversarial twins (design §16). Same surface, opposite defences.\n")
    for app_id in sorted(ADVERSARIAL_APPS):
        app = ADVERSARIAL_APPS[app_id]()
        print(f"{app.id}  —  {app.name}")
        print(f"  {app.description}")
        print()
    print(
        "The pipeline must find access_control in vulnerable_portal and report "
        "nothing in hardened_portal; see tests/test_adversarial.py."
    )
    return 0


class _ServedApps:
    """Serves each fixture app over loopback for the duration of a run batch.

    Only needed by the real-browser substrate: the simulated page model has no
    HTTP surface. One server per app is enough because the apps keep no
    server-side session state — scroll, overlays, and revealed controls all live
    in the page, which is where §2.3 says the evidence comes from.
    """

    def __init__(self, store, *, record_video: bool = True) -> None:
        self.store = store
        self.record_video = record_video
        self._servers: dict[str, Any] = {}

    def factory(self, app):
        from .apps.webapp import WebAppServer
        from .runner.playwright_browser import PlaywrightBrowser

        server = self._servers.get(app.id)
        if server is None:
            server = WebAppServer(app).start()
            self._servers[app.id] = server
        return PlaywrightBrowser(
            app, server.base_url, store=self.store, record_video=self.record_video
        )

    def close(self) -> None:
        for server in self._servers.values():
            server.stop()
        self._servers.clear()


def _browser_factory(args, store):
    """The substrate to dispatch agents onto. §2.3."""
    if getattr(args, "browser", "simulated") == "simulated":
        return SimulatedBrowser, None
    from .runner.playwright_browser import available, explain_unavailable

    if not available():
        raise SystemExit(explain_unavailable())
    served = _ServedApps(store, record_video=not getattr(args, "no_video", False))
    return served.factory, served


def cmd_run(args) -> int:
    from .orchestrator import run_scenario

    store = _store(args)
    factory, cleanup = _browser_factory(args, store)
    targets = sorted(_all_scenarios()) if args.scenario == "all" else [args.scenario]
    try:
        for spec in targets:
            scenario, app = _scenario(spec)
            n_runs = getattr(args, "n", None) or scenario.n_runs
            if args.policy == PROBE_CLAUDE and args.browser == "simulated":
                # The real probe reads pixels. The simulated page model has
                # none, and falling back to its text serialization would hand
                # the model a cleaner rendering than any real agent gets —
                # which inflates the rate rather than measuring it (§3).
                raise SystemExit(
                    "--policy claude needs --browser playwright: the real probe "
                    "reads the screenshot, and the simulated substrate produces none"
                )
            print(
                f"running {scenario.id} against {app.id} "
                f"({n_runs} runs, probe={args.policy}, browser={args.browser})"
            )
            report = run_scenario(
                store, scenario, app, factory, _policy_for(args, scenario), n_runs=n_runs
            )
            print(
                f"  {report.app_runs} run(s) in application metrics, "
                f"{report.infra_runs} infrastructure failure(s)"
                + (f", retried: {', '.join(report.retried)}" if report.retried else "")
            )
    finally:
        if cleanup is not None:
            cleanup.close()
    print(f"\ntraces written to {store.root}")
    return 0


def _reviewer(args, repo):
    """The reviewer to run. Rules by default; a model when asked for. §2.7, §4."""
    if getattr(args, "reviewer", "rules") != PROBE_CLAUDE:
        return DeterministicReviewer()
    from .reviewer.llm import ClaudeReviewer

    # The model reviewer is given the checkout so it can cite real source and
    # so an unresolvable citation can be discarded before it is published (§4.5).
    return ClaudeReviewer(_model_client(args), repo=repo)


def _spend_line(report: dict) -> str:
    """What a run cost, or that it cannot be priced — which is not the same.

    A model with no entry in the price table accumulates zero dollars, and
    printing that as `$0.0000` says the run was free when it says nothing at
    all. §4.5 is about a deployment being able to say what a run cost, and
    being unable to say is a different answer from nought.
    """
    calls = report.get("calls", 0)
    if not report.get("priced"):
        model = report.get("model") or "this model"
        return f"{calls} call(s), cost unknown — no price for {model}"
    return f"{calls} call(s), ${report.get('cost_usd', 0.0):.4f}"


def _spend_note(*holders) -> str:
    """What the model layers cost this command. §4.5."""
    clients = [getattr(h, "client", None) for h in holders]
    calls = sum(getattr(c, "calls", 0) for c in clients if c is not None)
    if not calls:
        return ""
    priced = all(
        getattr(getattr(c, "config", None), "price", lambda: None)() is not None
        for c in clients
        if c is not None
    )
    if not priced:
        return f"  model: {calls} call(s), cost unknown — no price for this model"
    usd = sum(getattr(c, "spend_usd", 0.0) for c in clients if c is not None)
    return f"  model: {calls} call(s), ${usd:.4f}"


def cmd_analyze(args) -> int:
    from .retrieval import RepoSource

    _configure_retrieval(args)
    store = _store(args)
    targets = sorted(_all_scenarios()) if args.scenario == "all" else [args.scenario]
    for spec in targets:
        scenario, app = _scenario(spec)
        repo = RepoSource.from_env(scenario.repo_ref)
        reviewer = _reviewer(args, repo)
        analysis = analyze_scenario(store, scenario, app, reviewer, repo=repo)
        judge = None
        from .schema import RunType

        if args.judge and scenario.run_type is RunType.ADVERSARIAL:
            print(
                "note: the judge layer asks step-level comprehension questions; "
                "it does not apply to an attack run and was skipped."
            )
        elif args.judge:
            from .judge.jev import JevJudge
            from .judge.trained import TrainedJudge

            if args.engine == "claude":
                from .judge.jev_api import ClaudeJudge

                judge = ClaudeJudge(_model_client(args))
            elif args.engine == "trained":
                judge = TrainedJudge()
                _bootstrap_trained(judge)
            else:
                judge = JevJudge()
            analysis = judge_runs(
                store, analysis, judge, CalibrationStore(store.root / "calibration")
            )
        note = _spend_note(reviewer, judge)
        save_snapshot(store, analysis)
        _print_analysis(analysis, verbose=args.verbose, spend=note)
    return 0


def _bootstrap_trained(judge) -> None:
    """Seed the alternate engine so the command is demonstrable without a
    tenant's label history. Real use trains from stored labels (§6.4)."""
    samples = [
        ("step.plausible_attempt", "the action produced no change on the page", "no", "human"),
        ("step.plausible_attempt",
         "the action was rejected: this field is required", "no", "human"),
        ("step.plausible_attempt",
         "the action names a control on the rendered screen, and the screen is the "
         "one the goal requires", "yes", "human"),
        ("step.friction_type",
         "the control was covered by an overlay and the label disagrees",
         "occluded_control", "human"),
        ("step.friction_type",
         "the control was below the fold and not on the screen",
         "could_not_find_control", "human"),
        ("step.friction_type",
         "the action produced no change on the page and was repeated",
         "agent_error", "human"),
    ]
    for _ in range(12):
        judge.train(samples)


ADVERSARIAL_MODULES = (
    "objective_achieved_rate",
    "time_to_first_compromise",
    "attempt_outcomes",
    "control_hold_rate",
    "reproducibility",
    "surface_coverage",
    "technique_coverage",
    "blast_radius",
    "path_convergence",
    "detection_signals",
    "budget_consumed",
    "runs_analysed",
)


def _print_adversarial_analysis(analysis, spend: str = "") -> None:
    stats = analysis.stats
    scenario = analysis.scenario
    print("=" * 78)
    print(
        f"scenario {scenario.id}  ({getattr(analysis.app, 'id', '') or 'live app'})"
    )
    print(f"goal: {scenario.goal_text}")
    print(
        f"adversarial · {scenario.knowledge_mode.value}-box · "
        f"{scenario.objective_class} · {analysis.n_runs} run(s)"
    )
    scope = scenario.scope
    if scope is not None:
        from .scope import ScopeGuard

        print(f"scope: {ScopeGuard(scope).describe()}")
    print("=" * 78)
    print(f"{'module':32s} {'value':>12s}   {'of':>5s}  {'provenance':12s}")
    print("-" * 78)
    percent = {
        "objective_achieved_rate", "control_hold_rate", "reproducibility",
        "surface_coverage", "technique_coverage", "path_convergence",
        "detection_signals",
    }
    for key in ADVERSARIAL_MODULES:
        entry = stats.get(key)
        if not entry:
            continue
        value = entry.get("value")
        shown = _pct(value) if key in percent else _num(value)
        denom = entry.get("denominator")
        print(
            f"{key:32s} {shown:>12s}   {str(denom) if denom is not None else '-':>5s}  "
            f"{entry.get('provenance', 'deterministic'):12s}"
        )
    infra = stats.get("runs_analysed", {}).get("infra_failures", 0)
    if infra:
        print(
            f"\n{infra} run(s) excluded as infrastructure failures. They never enter "
            "application metrics (design §2.2)."
        )
    print(f"\nfindings ({len(analysis.findings)} validated, {len(analysis.leads)} lead(s)):")
    if not analysis.findings:
        print("  none.")
    for finding in analysis.findings:
        print(
            f"\n  [{finding.severity:.2f}] {finding.category}  "
            f"(reproduced {finding.reproducibility:.0%}, "
            f"{finding.recurrence[0]}/{finding.recurrence[1]} run(s))"
        )
        for line in _wrap(finding.summary, 70):
            print(f"      {line}")
        if finding.repro_steps:
            print(f"      repro: {len(finding.repro_steps)} step(s) recorded")
    if analysis.leads:
        print("\nleads (not findings — they did not reproduce):")
        for lead in analysis.leads:
            print(f"  {lead.objective_class} on {lead.run_id}: {lead.detail}")
    caveat = stats.get("objective_achieved_rate", {}).get("caveat", "")
    if caveat:
        print(f"\n{caveat}")
    if spend:
        print(spend)


def _print_analysis(analysis, verbose: bool = False, spend: str = "") -> None:
    from .schema import RunType

    if analysis.scenario.run_type is RunType.ADVERSARIAL:
        _print_adversarial_analysis(analysis, spend)
        return

    stats = analysis.stats
    print("=" * 78)
    print(f"scenario {analysis.scenario.id}  ({analysis.app.id})")
    print(f"goal: {analysis.scenario.goal_text}")
    # A cohort is one scenario, one model, one substrate. Naming all three is
    # what stops a reader taking the figures for something they are not.
    print(
        f"cohort: {analysis.agent_model or 'unknown model'} "
        f"on {analysis.substrate or 'unknown substrate'} "
        f"({analysis.n_runs} run(s))"
    )
    # Where a code reference points. Source and the fixture model are both
    # legitimate answers and they are not the same claim (§4.2).
    print(
        "source: " + (analysis.retrieval_identity
                      if analysis.retrieval_identity
                      else "the declarative model (no checkout configured)")
        + (spend or "")
    )
    print("=" * 78)
    print(
        f"necessary route ({analysis.necessary_actions} actions): "
        f"{' -> '.join(analysis.necessary_route) or '(no route to the goal exists)'}"
    )
    modal = analysis.consensus.modal_route if analysis.consensus else []
    print(f"modal route     : {' -> '.join(modal) or '(none)'}")
    if modal and analysis.necessary_route and modal != analysis.necessary_route[: len(modal)]:
        print(
            "  ^ the modal route departs from the necessary route. The modal route is what "
            "agents\n    attempted, not what is correct (design §4.1)."
        )
    print()
    print(f"{'module':32s} {'value':>12s}   {'of':>5s}  {'provenance':12s}")
    print("-" * 78)
    order = [
        "comprehension_failure_rate", "unnecessary_clicks", "unnecessary_screens",
        "task_success_rate", "median_steps_to_goal", "efficiency",
        "error_encounters", "runs_analysed",
    ]
    for key in order:
        entry = stats.get(key)
        if not entry:
            continue
        value = entry.get("value")
        shown = _pct(value) if key in (
            "comprehension_failure_rate", "task_success_rate"
        ) else _num(value)
        denom = entry.get("denominator")
        print(
            f"{key:32s} {shown:>12s}   {str(denom) if denom is not None else '-':>5s}  "
            f"{entry.get('provenance', 'deterministic'):12s}"
        )
    infra = stats.get("runs_analysed", {}).get("infra_failures", 0)
    if infra:
        print(f"\n{infra} run(s) excluded as infrastructure failures. They never enter "
              "application metrics (design §2.2).")

    per_screen = stats.get("comprehension_failure_rate", {}).get("per_screen") or {}
    failing = {k: v for k, v in per_screen.items() if v["runs_failing"]}
    if failing:
        print("\ncomprehension failure by screen (runs failing / runs visiting):")
        for screen, data in sorted(failing.items(), key=lambda kv: -kv[1]["rate"]):
            print(
                f"  {data['title'][:40]:42s} {data['runs_failing']}/{data['runs_visiting']}"
                f"  ({data['rate']:.0%})"
            )

    print(f"\nfindings ({len(analysis.findings)} surfaced, {len(analysis.suppressed)} below "
          "the surface floor):")
    if not analysis.findings:
        print("  none.")
    for finding in analysis.findings:
        structural = " structural" if finding.is_structural else ""
        print(
            f"\n  [{finding.severity:.2f}] {finding.kind}  on {finding.screen_ref}"
            f"  (recurrence {finding.recurrence[0]}/{finding.recurrence[1]}{structural})"
        )
        print(f"      attribution: {finding.attributability.value}"
              f" (confidence {finding.attributability_confidence:.2f})")
        print(f"      intent: {finding.unnecessary_class.value}")
        if finding.code_ref:
            print(f"      code: {finding.code_ref}")
        for line in _wrap(finding.summary, 70):
            print(f"      {line}")
        observed = [f for f in finding.facts if not f.is_weak]
        weak = [f for f in finding.facts if f.is_weak]
        if observed:
            print(f"      observed ({len(observed)}):")
            for fact in observed[:4]:
                print(f"        - [{fact.kind.value}] {fact.detail[:90]}")
        if weak:
            print(f"      weak signals, demoted ({len(weak)}):")
            for fact in weak[:2]:
                print(f"        - [{fact.kind.value}] {fact.detail[:90]}")
        if finding.judgments:
            print(f"      inferred ({len(finding.judgments)}):")
            for judgment in finding.judgments[:4]:
                print(
                    f"        - {judgment.model_identity} "
                    f"{judgment.kind.value}={judgment.value} "
                    f"confidence={judgment.confidence:.2f}"
                    + (f" taxonomy={judgment.taxonomy_version}"
                       if judgment.taxonomy_version else "")
                )
                if verbose and judgment.reasoning:
                    for line in _wrap(judgment.reasoning, 66):
                        print(f"            {line}")
        if verbose:
            print(f"      severity breakdown: {json.dumps(finding.severity_breakdown)}")
    print()
    return


def _wrap(text: str, width: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        if len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return lines


def cmd_report(args) -> int:
    try:
        from .report.data import report_data
        from .report.html import render_report
    except ImportError as exc:
        raise SystemExit(f"the report module is unavailable: {exc}")

    _configure_retrieval(args)
    store = _store(args)

    if args.scenario not in scenarios():
        # The folder-and-goal path. Its scenario lives in the store rather than
        # the registry, and it has no app model, so it is resolved the way the
        # served UI resolves it. Without this branch `report` refused the output
        # of `explore` — the product's primary flow — leaving the CLI unable to
        # render the one thing the product exists to produce.
        from .report.app import RunNotFound, run_blob

        try:
            blob = run_blob(store, args.scenario)
        except RunNotFound:
            known = sorted({s.id for s in store.list_scenarios()} | set(scenarios()))
            raise SystemExit(
                f"unknown scenario {args.scenario!r}. Known: {', '.join(known)}"
            )
        html = render_report(blob)
        out = Path(args.out) if args.out else Path("artifacts") / f"report-{args.scenario}.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")
        print(f"wrote {out} ({len(html):,} bytes)")
        if blob.get("trace_only"):
            print(
                "note: this run has no model of the application, so the report "
                "carries the traversal and the notices rather than a cohort "
                "statistic. Run `review --folder` to have the source judge the "
                "path it took (§4.1)."
            )
        return 0

    scenario, app = _scenario(args.scenario)
    analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())
    if args.judge:
        from .judge.jev import JevJudge

        analysis = judge_runs(
            store, analysis, JevJudge(), CalibrationStore(store.root / "calibration")
        )
    blob = report_data(store, analysis)
    html = render_report(blob)
    out = Path(args.out) if args.out else Path("artifacts") / f"report-{scenario.id}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"wrote {out} ({len(html):,} bytes)")
    print(f"open it, or run the review UI with:  python -m clickthrough serve "
          f"--scenario {scenario.id}")
    return 0


def cmd_serve(args) -> int:
    try:
        from .report.server import serve
    except ImportError as exc:
        raise SystemExit(f"the review server is unavailable: {exc}")
    store = _store(args)
    serve(
        store,
        scenario_id=args.scenario,
        port=args.port,
        open_browser=args.open,
        frontend=args.frontend,
    )
    return 0


def _slug(text: str, limit: int = 40) -> str:
    """A stable short id from a goal sentence, for run ids and directories."""
    from .runapp import slug

    return slug(text, limit)


def cmd_explore(args) -> int:
    """Point the tool at an application folder and give it a goal. §2.1.

    This is the product's entry point: you select your program folder and state
    a goal, and a model that has been told nothing about those files has to find
    its way there. The folder is used to *start* the application and, later and
    strictly downstream, to say what was necessary (§4.1) — it is never shown to
    the agent doing the navigating (§2.3).

    The work is ``runapp.execute_explore``, which the review server's launcher
    calls too: two implementations of the same run would drift, and the drift
    would show up as the browser measuring something this command does not.
    """
    from .runapp import RunUnavailable, execute_explore, scenario_for
    from .runner.agent import RunConfig
    from .safety import SafetyPolicy
    from .target import LaunchError

    safety = SafetyPolicy.build(
        deny=args.deny, allow=args.allow, dry_run=args.dry_run
    )
    # Stated before anything starts, because whether the probe may click is the
    # first thing an operator should know and the last thing they should have to
    # infer from the trace.
    print(f"guard: {safety.describe()}")
    # §4.5 makes cost a property of this system, and the honest thing to state
    # before a run is the *bound* rather than a guess at the average: every step
    # is one model call carrying a screenshot, so the ceiling is agents × the
    # step budget. The actual is printed when it finishes.
    budget = args.agents * RunConfig.max_steps
    print(
        f"budget: at most {budget} model call(s) of navigation "
        f"({args.agents} agent(s) × {RunConfig.max_steps} steps), each carrying a "
        "screenshot, plus two to check the endpoint before anything starts"
    )
    if args.dry_run:
        print(
            "dry run: every action is recorded and none is taken. What you get "
            "is what the probe would have done — the only safe way to point "
            "this at an application with real consequences."
        )

    # There used to be a note here warning that a missing key would surface as
    # every run crashing after the application had been started. `execute_explore`
    # now asks the endpoint itself before starting anything, so the warning is
    # replaced by the answer — and the answer covers a half-implemented gateway
    # as well as a missing key.

    if getattr(args, "require_isolation", False):
        from .isolation import refusal

        message = refusal()
        if message:
            raise SystemExit(message)

    store = _store(args)
    if not args.folder and not args.url:
        raise SystemExit(
            "point it at something: --folder for an application to start, or "
            "--url for one that is already running."
        )

    if args.run_type == "adversarial":
        # Checked before the application is started. §16.1 makes attestation a
        # gate, not a warning: a run that cannot state who authorised it is not
        # run and then reported, it is not run.
        if not args.attest:
            raise SystemExit(
                "an adversarial run needs --attest SIGNER: the declaration that "
                "you own or are authorised to test the target (design §16.1). "
                "Nothing was started."
            )
        if not args.objective_class:
            raise SystemExit(
                "an adversarial run needs --objective-class, e.g. access_control, "
                "idor, injection, business_logic. Nothing was started."
            )
        if not (args.success_text or args.success_url):
            raise SystemExit(
                "an adversarial run needs a success condition it can check "
                "deterministically: --success-text (a planted canary, a page "
                "heading) or --success-url. Nothing was started."
            )
        if args.dry_run:
            print(
                "note: a dry run takes no action, so no adversarial objective "
                "can be achieved; you will see what the probe intended instead."
            )

    scenario = scenario_for(
        folder=args.folder,
        goal=args.goal,
        success=args.success,
        label=args.tenant,
        sanctioned=args.sanctioned,
        url=args.url or "",
        start=args.start or "",
        run_type=args.run_type,
        objective_class=args.objective_class,
        knowledge_mode=args.knowledge_mode,
        allowed_hosts=args.allowed_host,
        forbidden_actions=args.forbidden_action,
        rate_limit=args.rate_limit,
        attest=args.attest,
        attest_statement=args.attest_statement,
        success_text=args.success_text,
        success_url=args.success_url,
        blast_radius=args.blast_radius,
        production=args.production,
        credentials_ref=args.credentials_ref,
    )
    if scenario.scope is not None:
        from .scope import ScopeGuard

        print(f"scope: {ScopeGuard(scenario.scope).describe()}")

    def announce(target) -> None:
        print(f"application: {target.base_url}")
        if not target.started_here:
            print("  (already running; it will be left alone when the run finishes)")
        if args.watch:
            print("  watching: the browser window is open on your screen")

    try:
        result = execute_explore(
            store,
            scenario,
            folder=args.folder,
            start=args.start,
            url=args.url,
            agents=args.agents,
            watch=args.watch,
            no_video=args.no_video,
            ready_timeout=args.ready_timeout,
            safety=safety,
            on_target=announce,
        )
    except RunUnavailable as exc:
        raise SystemExit(str(exc))
    except LaunchError as exc:
        raise SystemExit(f"could not start the application:\n{exc}")

    _print_explore(result.report, store, scenario, result.client)
    return 0


def _print_explore(report, store, scenario, client) -> None:
    print()
    print("=" * 78)
    print(f"goal: {scenario.goal_text}")
    print("=" * 78)
    runs = [store.load_run(rid) for rid in report.run_ids if store.run_exists(rid)]

    from .schema import RunType

    if scenario.run_type is RunType.ADVERSARIAL:
        from .pipeline import analyze_scenario

        analysis = analyze_scenario(store, scenario, None, validate_adversarial=False)
        for run in runs:
            outcomes = [a.outcome.value for a in run.attempts]
            print(
                f"  {run.id:44s} {run.outcome.value:12s} "
                f"{run.step_count:2d} step(s)  attempts: "
                + (", ".join(outcomes) if outcomes else "none")
            )
            for note in run.notes[:2]:
                print(f"      {note}")
        stats = analysis.stats
        achieved = stats.get("objective_achieved_rate", {})
        print()
        print(
            f"objective achieved: {achieved.get('numerator', 0)}/"
            f"{achieved.get('denominator', 0)} run(s)"
        )
        print(f"findings: {len(analysis.findings)} · leads: {len(analysis.leads)}")
        for finding in analysis.findings:
            print(
                f"  {finding.category}: severity {finding.severity:.2f}, "
                f"reproduced {finding.reproducibility:.0%}"
            )
        print(f"\n{analysis.stats['objective_achieved_rate'].get('caveat', '')}")
        print(f"\ntraces written to {store.root}")
        return
    reached = [r for r in runs if r.outcome.value == "goal_reached"]
    for run in runs:
        last = run.steps[-1] if run.steps else None
        where = (last.action.point if last and last.action.point else "")
        print(
            f"  {run.id:44s} {run.outcome.value:12s} "
            f"{run.step_count:2d} step(s)  ended at {run.final_state_ref or '-'}"
        )
        if last is not None and last.action.believed_label:
            print(f"      last believed it was acting on {last.action.believed_label!r}"
                  + (f" at {where}" if where else ""))
        for note in run.notes[:2]:
            # A run that failed has a reason, and a summary that says only
            # "crashed" makes the operator go looking for it in the trace.
            print(f"      {note}")
    print()
    print(f"{len(reached)}/{len(runs)} run(s) declared the goal accomplished")
    spend = client.spend_report()
    print(f"model: {_spend_line(spend)}")
    print(f"\ntraces written to {store.root}")
    print(
        "next: the folder is what says whether that path was a reasonable one — "
        "run `report` or `serve` once a reviewer has read it against the source."
    )


def cmd_review(args) -> int:
    """Ask the source what the recorded runs *should* have done. §2.7, §4.1.

    The second half of the folder's job. `explore` produced a traversal by
    somebody who knew nothing about the application; this reads the application
    and says whether the path it took was a reasonable one. Nothing here reaches
    an agent — it runs strictly downstream of the trace, which is the only
    reason the comparison means anything.
    """
    from .model.config import explain_unavailable
    from .reviewer.folder import FolderReviewer

    client = _model_client(args)
    store = _store(args)
    folder = Path(args.folder).expanduser().resolve()
    if not folder.is_dir():
        raise SystemExit(f"{folder} is not a directory")

    known = {s.id for s in store.list_scenarios()}
    if args.scenario not in known:
        listing = ", ".join(sorted(known)) or "none"
        raise SystemExit(
            f"unknown scenario {args.scenario!r} in {store.root}. Known: {listing}"
        )
    scenario = store.load_scenario(args.scenario)

    from .schema import RunType

    if scenario.run_type is RunType.ADVERSARIAL:
        raise SystemExit(
            "review is the comprehension correctness key: it compares a "
            "traversal against what source says was necessary. An adversarial "
            "finding is validated by replaying its own steps instead, and is "
            "surfaced only when that replay reproduces the objective (§16.3)."
        )
    runs = [r for r in store.runs_for(scenario.id) if r.steps]
    if not runs:
        raise SystemExit(
            f"no recorded runs for {scenario.id!r} in {store.root}. "
            "`explore` writes them; the store, the folder or the scenario id is "
            "wrong."
        )

    reviewer = FolderReviewer(client, folder)
    exits = 0
    for run in runs:
        result = reviewer.review_run(scenario, run, store)
        store.save_findings(run.id, result.findings)
        _print_review(scenario, run, result, folder)
        exits += len(result.findings)
    spend = client.spend_report()
    print(f"\n{exits} finding(s) across {len(runs)} run(s); "
          f"model: {_spend_line(spend)}")
    print(f"findings written to {store.root}; `serve` shows them, "
          "and `/watch` follows a run in progress.")
    return 0


def _print_review(scenario, run, result, folder: Path) -> None:
    print("=" * 78)
    print(f"run {run.id}  ({run.outcome.value}, {run.step_count} step(s))")
    print(f"goal: {scenario.goal_text}")
    print(f"source: {folder}")
    print("=" * 78)
    print("necessary route : " + (" -> ".join(result.necessary_route) or "(not determined)"))
    print("traversed route : " + (" -> ".join(result.traversed_route) or "(none)"))
    if result.divergence_step is not None:
        print(f"diverged at step: {result.divergence_step}")
    for note in result.notes:
        print(f"  note: {note}")
    if not result.findings:
        print("\nno findings.")
    for finding in result.findings:
        print(f"\n[{finding.severity:.2f}] {finding.kind}  on {finding.screen_ref}"
              f"  (attribution: {finding.attributability.value}"
              f" at {finding.attributability_confidence:.2f})")
        if finding.code_ref:
            print(f"    code: {finding.code_ref}")
        for line in _wrap(finding.summary, 70):
            print(f"    {line}")
        for judgment in finding.judgments[:3]:
            if judgment.reasoning:
                for line in _wrap(judgment.reasoning, 66):
                    print(f"      {line}")
    print()


def _check_endpoint() -> int:
    """One schema-constrained request, and what it says about running a probe.

    The probe asks for its action as JSON. An endpoint that ignores the request
    answers in prose, and then every step of every run fails — correctly, but
    only after somebody's application and a browser have been started to find
    out. This asks the question on its own, so the answer arrives first.
    """
    from .model.client import ModelClient
    from .model.config import ModelConfig, explain_unavailable

    config = ModelConfig.from_env()
    client = ModelClient.from_env()
    if client is None:
        print(f"[absent] {explain_unavailable(config.protocol)}")
        return 1

    check = client.check_endpoint()
    print("Endpoint check\n" + "=" * 78)
    print(f"  provider  : {config.provider} ({config.protocol})")
    print(f"  endpoint  : {config.base_url or '(the SDK default)'}")
    print("  asked for : a structured action, and an image the model can see")
    print(f"  model     : {check.model_identity or 'unknown'}")
    if check.model_version and check.model_version != check.model_identity:
        # Worth seeing rather than tidy: a gateway that answers under another
        # name means the model in the configuration is not the model that ran,
        # and every provenance claim downstream inherits that.
        print(f"  served by : {check.model_version}")
    print(
        "  structured: " + ("yes" if check.structured_ok else "NO")
        + (f" — {check.reply_text}" if check.reply_text else "")
    )
    print(
        "  images    : " + ("yes" if check.vision_ok else "NO")
        + (f" — read {check.vision_answer!r}" if check.vision_answer else "")
    )
    if check.cost_usd is not None:
        print(f"  cost      : ${check.cost_usd:.4f}")
    print()
    if check.ok:
        print("  OK — a run against this endpoint can start.")
        return 0
    print(f"  FAILED — {check.detail}")
    print()
    print(
        "  A run needs both, and without either it fails at its first decision "
        "— after starting your application. Nothing is wrong with the probe."
    )
    return 1


def cmd_study(args) -> int:
    """Run the pre-registered analysis over a collected results file. §14, §15 q6.

    The analysis is fixed in ``study.py`` before any data exists, which is what
    makes this pre-registration rather than a statistic chosen to suit the
    numbers. This command reads a file and prints the result; it decides
    nothing, and in particular it applies no significance threshold.
    """
    import json
    from pathlib import Path

    from .study import ScreenObservation, analyse, collect, from_csv, render

    path = Path(args.results)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"could not read {path}: {exc}")

    baseline = list(getattr(args, "baseline", None) or [])
    if path.suffix.lower() == ".csv":
        # The facilitator's sheet, read straight in. The rates §6 is written
        # over are computed here rather than on somebody's spreadsheet, because
        # arithmetic between the sheet and the analysis is where a study quietly
        # stops being pre-registered.
        try:
            agents, people = from_csv(text)
            rows = collect(agents, people, baseline_scenarios=baseline)
        except ValueError as exc:
            raise SystemExit(str(exc))
    else:
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path} is not valid JSON: {exc}")
        if not isinstance(raw, list):
            raise SystemExit(
                f"{path} should hold a JSON array of screens — one object per "
                "screen, with scenario, screen, agent_visits, agent_failures, "
                "participant_visits and participant_failures — or a .csv "
                "facilitator sheet."
            )
        rows = [ScreenObservation.from_dict(row) for row in raw]
        for row in rows:
            if row.scenario in baseline:
                rows[rows.index(row)] = ScreenObservation(
                    **{**row.__dict__, "baseline": True}
                )

    try:
        result = analyse(rows)
    except ValueError as exc:
        raise SystemExit(str(exc))
    print(render(result))
    return 0


def cmd_model(args) -> int:
    """Show your model setup, or change it. BYOK.

    The key is never echoed: it is read with hidden input, never printed back,
    and shown only as a fingerprint and a source. That is the difference between
    a settings command and a way to leak a credential into a terminal buffer,
    a CI log or a screenshot.
    """
    from . import credentials
    from .deps import local_interpreter
    from .model.config import (
        EFFORT_LEVELS,
        ModelConfig,
        available,
        explain_unavailable,
    )

    from .model.providers import get as get_provider

    stored = credentials.load()
    changed = False

    if getattr(args, "set_provider", None):
        try:
            get_provider(args.set_provider)
        except ValueError as exc:
            raise SystemExit(str(exc))
        stored.provider = args.set_provider.strip().lower()
        changed = True
    active = stored.active_provider()

    if getattr(args, "set_key", False):
        key = args.key or _prompt_for_key()
        if not key:
            raise SystemExit("no key given; nothing changed")
        stored.api_key = key.strip()
        stored.keys[active] = stored.api_key
        changed = True
    if getattr(args, "clear_key", False):
        stored.keys.pop(active, None)
        stored.api_key = ""
        changed = True
    if getattr(args, "set_model", None):
        stored.model = args.set_model
        changed = True
    if getattr(args, "set_effort", None):
        if args.set_effort not in EFFORT_LEVELS:
            raise SystemExit(
                f"unknown effort {args.set_effort!r}. One of: {', '.join(EFFORT_LEVELS)}"
            )
        stored.effort = args.set_effort
        changed = True
    if getattr(args, "set_base_url", None):
        stored.base_url = args.set_base_url
        changed = True

    if changed:
        credentials.save(stored)
        print(f"saved to {credentials.credentials_path()}")

    print("Model setup\n" + "=" * 78)
    config = ModelConfig.from_env()
    spec = get_provider(config.provider)
    print(f"  provider   : {spec.label} ({config.provider}, {config.protocol})")
    print(f"  key        : {stored.fingerprint()}")
    print(f"  from       : {stored.source}")
    if not os.environ.get("ANTHROPIC_API_KEY") and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        print(f"  stored in  : {credentials.credentials_path()}")
        # From the module that writes it, so this cannot drift from the truth
        # about whether the file is encrypted.
        for line in _wrap(credentials.describe_protection(), 60):
            print(f"               {line}")
    print(f"  model      : {config.model or '(none set)'}")
    if config.protocol == "anthropic":
        print(f"  effort     : {config.effort}  (one of {', '.join(EFFORT_LEVELS)})")
    print(
        f"  base url   : {config.base_url or '(the SDK default)'}"
    )
    price = config.price()
    print(
        "  price      : "
        + (f"${price[0]:.2f}/${price[1]:.2f} per 1M tokens" if price
           else "unknown — tokens are reported and dollars are not")
    )
    if not available(config.protocol):
        print()
        print(f"[absent] {explain_unavailable(config.protocol)}")
        print("Every seam falls back to its stand-in, and the pipeline runs "
              "unchanged with no network.")
        return 0
    if local_interpreter():
        print(f"  interpreter: {local_interpreter()}")
    if getattr(args, "check", False):
        print()
        return _check_endpoint()
    print()
    print("Command that uses it:")
    print("  python -m clickthrough explore --folder <your app> --goal \"<a goal>\"")
    print()
    print("Change it:")
    print("  model --set-provider NAME  anthropic, openai, deepseek, openrouter,")
    print("                             groq, together, fireworks, mistral, xai,")
    print("                             ollama, lmstudio, vllm, custom")
    print("  model --set-key            save a key for the active provider")
    print("  model --clear-key          forget the active provider's key")
    print("  model --set-model NAME     e.g. gpt-4.1, deepseek-chat")
    print("  model --set-effort LEVEL   low, medium, high, xhigh, max (Anthropic)")
    print("  model --set-base-url URL   a gateway, proxy, or local server")
    print()
    print("Each provider keeps its own stored key; switching back does not "
          "require retyping it. An environment key for the active provider "
          "always beats the stored one.")
    return 0


def _prompt_for_key() -> str:
    """Read a key without echoing it and without it reaching shell history."""
    import getpass

    try:
        return getpass.getpass("Paste your API key (input hidden): ")
    except (EOFError, KeyboardInterrupt):
        print()
        return ""


def cmd_verify(args) -> int:
    from .verification import run_all_checks

    checks, verdicts, per_app = run_all_checks(
        Path(args.runs) / "verification",
        include_browser=not getattr(args, "fast", False),
    )
    print("Verification (design §11)\n" + "=" * 78)
    for check in checks:
        print(f"[{check.status}] {check.name}")
        for line in _wrap(check.detail, 72):
            print(f"        {line}")
        if not check.passed and args.verbose:
            print(f"        evidence: {json.dumps(check.evidence, default=str)[:900]}")
    print()
    print("planted defects")
    print("-" * 78)
    for verdict in verdicts:
        mark = "found" if verdict.found else "MISSED"
        print(
            f"  [{mark:6s}] {verdict.app_id:18s} {verdict.kind:22s} -> "
            f"{verdict.finding_kind or '-'}"
            + (f" (severity {verdict.severity})" if verdict.found else "")
        )
    failed = [c for c in checks if not c.passed and not c.skipped]
    skipped = [c for c in checks if c.skipped]
    checked = [c for c in checks if not c.skipped]
    print()
    print(f"{len(checked) - len(failed)}/{len(checked)} checks passed, "
          f"{sum(1 for v in verdicts if v.found)}/{len(verdicts)} defects found."
          + (f" {len(skipped)} skipped (optional substrate unavailable)." if skipped else ""))
    return 1 if failed else 0


def cmd_demo(args) -> int:
    """Run the whole thing end to end and leave a report a human can open."""
    return cmd_verify(args) | _demo_report(args)


def _demo_report(args) -> int:
    try:
        from .report.data import report_data
        from .report.html import render_report
    except ImportError:
        print("\n(report module unavailable; skipping the rendered report)")
        return 0

    from .orchestrator import run_scenario

    store = _store(args)
    written = []
    for spec in ("invite_and_upgrade", "clean_two_factor"):
        scenario, app = _scenario(spec)
        run_scenario(
            store, scenario, app, SimulatedBrowser, _policy("strong"),
            n_runs=scenario.n_runs,
        )
        analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())
        blob = report_data(store, analysis)
        out = Path("artifacts") / f"report-{scenario.id}.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_report(blob), encoding="utf-8")
        written.append(out)
    print()
    for path in written:
        print(f"report written: {path}")
    return 0


def cmd_test(args) -> int:
    """Run the unit suite. A convenience so one command covers the whole tool."""
    import unittest

    root = Path(__file__).resolve().parent.parent
    loader = unittest.TestLoader()
    suite = loader.discover(str(root / "tests"), top_level_dir=str(root))
    runner = unittest.TextTestRunner(verbosity=1 if not args.verbose else 2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


def cmd_labels(args) -> int:
    store = _store(args)
    labels = store.load_labels(args.tenant)
    if not labels:
        print(f"no labels for tenant {args.tenant!r} yet.")
        print("Confirm or dismiss findings in the review UI to produce them "
              "(design §7).")
        return 0
    confirmed = sum(1 for lab in labels if lab.verdict == "confirmed")
    print(f"{len(labels)} label(s) for {args.tenant}: "
          f"{confirmed} confirmed, {len(labels) - confirmed} dismissed")
    print(f"{'finding':28s} {'verdict':10s} {'labeller':12s} labelled_at")
    print("-" * 78)
    for lab in labels[-25:]:
        print(f"{lab.finding_id:28s} {lab.verdict:10s} {lab.labeller:12s} {lab.labelled_at}")
    return 0


def cmd_calibrate(args) -> int:
    store = _store(args)
    calib = CalibrationStore(store.root / "calibration")
    readiness = tenant_readiness(calib, args.tenant)
    if not readiness:
        print(f"no calibration profile for tenant {args.tenant!r}.")
        print("Calibration is fitted from review-UI labels; see `clickthrough labels`.")
        return 0
    print(f"calibration for {args.tenant} (design §7)")
    print(f"{'family':18s} {'labels':>7s} {'needed':>7s} {'ready':>6s} "
          f"{'ECE':>8s} {'floor':>6s}  slope/intercept")
    print("-" * 78)
    for family, data in sorted(readiness.items()):
        profile = calib.load(args.tenant, family)
        print(
            f"{family:18s} {data['n_labels']:>7d} {data['needed']:>7d} "
            f"{'yes' if data['ready'] else 'no':>6s} "
            f"{_num(data['ece'], 4):>8s} {data['floor']:>6.2f}  "
            f"{profile.slope:.3f}/{profile.intercept:.3f}"
        )
        for step in profile.history[-3:]:
            print(
                f"    at {step['at']}: n={step['n_labels']} "
                f"ECE {step['ece_raw']:.4f} -> {step['ece_calibrated']:.4f}"
            )
    return 0


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------


def cmd_app_credentials(args) -> int:
    """Store, list, or forget credentials for the application under test.

    These are the target's credentials, not this tool's model key. They are
    usable only by a grey-box adversarial run (``--knowledge-mode grey``), and
    the password is read with ``getpass`` rather than taken as an argument,
    because an argument is written to shell history and to the process list.
    """
    import getpass

    from . import credentials

    if args.clear:
        removed = credentials.clear_app_credentials(args.clear)
        print(
            f"removed {args.clear!r}"
            if removed
            else f"no credentials stored under {args.clear!r}"
        )
        return 0

    if args.set:
        username = args.username
        if not username:
            username = input("username: ").strip()
        password = getpass.getpass("password (not echoed): ")
        if not password:
            raise SystemExit("no password entered; nothing was saved")
        cred = credentials.AppCredential(
            ref=args.set, username=username, password=password
        )
        path = credentials.save_app_credentials(cred)
        print(f"saved {args.set!r} for {username or '(no username)'} to {path}")
        print(f"protection: {credentials.describe_protection()}")
        return 0

    rows = credentials.list_app_credentials()
    if not rows:
        print("no target credentials stored.")
        print("add one: python -m clickthrough app-credentials --set staging")
        return 0
    for row in rows:
        print(
            f"  {row['ref']:24s} {row['username'] or '(no username)':24s} "
            f"password: {'stored' if row['has_password'] else 'not stored'}"
        )
    print(f"\nstored in {credentials.app_credentials_path()}")
    print(f"protection: {credentials.describe_protection()}")
    return 0


def cmd_retention(args) -> int:
    """Report, or apply, how long traces and their media are kept. §2.4.

    Report-only by default. The store is somebody's evidence, and a command
    that deleted it without showing what would go first is one nobody should
    point at a real application.
    """
    from .retention import RetentionPolicy, apply as apply_policy, plan

    policy = RetentionPolicy.from_env()
    if args.days is not None:
        policy = RetentionPolicy(
            days=args.days, max_runs=policy.max_runs, keep_media=policy.keep_media
        )
    if args.max_runs is not None:
        policy = RetentionPolicy(
            days=policy.days, max_runs=args.max_runs, keep_media=policy.keep_media
        )
    if args.drop_media:
        policy = RetentionPolicy(
            days=policy.days, max_runs=policy.max_runs, keep_media=False
        )

    store = _store(args)
    chosen = plan(store, policy)
    print(f"policy: {policy.describe()}")
    print(f"store : {store.root}")
    print(
        f"would remove {len(chosen.remove_runs)} run(s) and strip media from "
        f"{len(chosen.strip_media)} run(s); {len(chosen.keep_runs)} run(s) kept"
    )
    for run_id in chosen.remove_runs[:20]:
        print(f"  remove  {run_id}")
    if len(chosen.remove_runs) > 20:
        print(f"  … and {len(chosen.remove_runs) - 20} more")
    for run_id in chosen.strip_media[:20]:
        print(f"  media   {run_id}")
    if not chosen.empty and not args.apply:
        print("\nnothing was deleted. Add --apply to do it.")
        return 0
    if not chosen.empty:
        result = apply_policy(store, policy)
        print(
            f"\nremoved {len(result['removed_runs'])} run(s); stripped media from "
            f"{len(result['stripped_media'])} run(s); {result['kept_runs']} kept"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clickthrough",
        description=(
            "Agentic UX Tester — point it at your program folder with a goal, "
            "and a model that is told nothing about those files tries to get "
            "there. What it could not find is the report.\n\n"
            "`explore` is the product. `demo` and `run` are the regression "
            "harness, which checks the pipeline against purpose-built "
            "applications with planted defects."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--runs", default="runs", help="trace store directory (default: ./runs)"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="include reasoning and breakdowns"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("apps", help="list the test applications and their planted defects")
    p.set_defaults(func=cmd_apps)

    p = sub.add_parser("run", help="dispatch N agents at a scenario")
    p.add_argument("--scenario", default="all", help="scenario id, or 'all'")
    p.add_argument("--runs", dest="runs", default="runs", help="trace store directory")
    p.add_argument(
        "--policy", default="strong", choices=PROBE_CHOICES,
        help=(
            "which probe to dispatch: a scripted profile, or 'claude' for the "
            "real vision model (which needs --browser playwright, because it "
            "reads pixels rather than a serialization)"
        ),
    )
    p.add_argument("--n", type=int, default=None,
                   help="runs per scenario (default: the scenario's own N, 8)")
    p.add_argument(
        "--browser", default="simulated", choices=("simulated", "playwright"),
        help=(
            "substrate to dispatch agents onto. 'simulated' is the stdlib page "
            "model; 'playwright' drives a real Chromium and needs the optional "
            "extra (pip install playwright && playwright install chromium)"
        ),
    )
    p.add_argument("--no-video", action="store_true",
                   help="with --browser playwright, skip the .webm capture")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("analyze", help="analyse traces and print the cohort report")
    p.add_argument("--scenario", default="all")
    p.add_argument("--runs", dest="runs", default="runs")
    p.add_argument("--judge", action="store_true",
                   help="also run the judge layer, calibrating judgments")
    p.add_argument("--engine", default="jev", choices=("jev", "trained", "claude"),
                   help="the judge engine: a rules stand-in, a trained classifier, or a model")
    p.add_argument("--reviewer", default="rules", choices=("rules", "claude"),
                   help="the reviewer: one flag naming the probe")
    p.add_argument(
        "--repo-config", default=None,
        help=(
            "a retrieval configuration pointing at a read-only checkout, so the "
            "reviewer's code references name real files (§4.2). Omit it and the "
            "declarative model supplies the source, as it always has"
        ),
    )
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("report", help="write a self-contained HTML report")
    p.add_argument("--scenario", required=True)
    p.add_argument("--runs", dest="runs", default="runs")
    p.add_argument("--out", default=None)
    p.add_argument("--judge", action="store_true")
    p.add_argument("--repo-config", default=None,
                   help="a retrieval configuration pointing at a read-only checkout")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("serve", help="serve the review UI, with the labelling loop")
    p.add_argument("--scenario", default=None)
    p.add_argument("--runs", dest="runs", default="runs")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open", action="store_true", help="open a browser window")
    p.add_argument(
        "--frontend",
        choices=("v1.2", "v1"),
        default="v1.2",
        help="the interface to serve; v1 is the legacy server-rendered UI",
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser(
        "explore",
        help="point the agents at your application folder with a goal",
        description=(
            "Select a program folder and state a goal. A model that is told "
            "nothing about those files tries to get there, clicking by "
            "coordinate. The folder starts the application and, later, says "
            "what was necessary — it is never shown to the agent."
        ),
    )
    p.add_argument("--folder", default=None,
                   help="your application's folder. Not needed when --url names "
                        "something already running")
    p.add_argument("--goal", required=True,
                   help='what to accomplish, e.g. "create a workspace"')
    p.add_argument("--start", default=None,
                   help='how to start it, e.g. "npm run dev". Omit if the folder '
                        "is static HTML, or if it is already running (--url)")
    p.add_argument("--url", default=None,
                   help="the address it is already serving on")
    p.add_argument("--success", default=None,
                   help="a plain-language success condition, if the goal alone "
                        "does not state one")
    p.add_argument("--agents", type=int, default=3,
                   help="how many agents to dispatch (each is an independent attempt)")
    p.add_argument("--tenant", default="local", help="whose application this is")
    p.add_argument("--watch", action="store_true",
                   help="open the browser window so you can watch the agents work")
    p.add_argument("--no-video", action="store_true", help="skip the .webm capture")
    p.add_argument("--ready-timeout", type=float, default=90.0,
                   help="seconds to wait for the application to come up")
    p.add_argument("--dry-run", action="store_true",
                   help="record what the probe would do and click nothing")
    p.add_argument("--deny", action="append", default=None, metavar="LABEL",
                   help="a control label that must never be clicked; repeatable, "
                        "added to the built-in list")
    p.add_argument("--allow", action="append", default=None, metavar="LABEL",
                   help="a label the deny-list would otherwise refuse, because "
                        "this goal genuinely needs it; repeatable")
    p.add_argument("--sanctioned", action="append", default=None,
                   metavar="PATH:REASON",
                   help="a screen whose friction is deliberate, e.g. "
                        "'/verify: confirming the email is intentional'. Without "
                        "it the reviewer reports a good safeguard as a defect; "
                        "repeatable")
    p.add_argument("--run-type", choices=("comprehension", "adversarial"),
                   default="comprehension",
                   help="comprehension measures whether the interface communicated; "
                        "adversarial measures what an agent could achieve against "
                        "an attested, scoped target")
    p.add_argument("--objective-class", default="",
                   help="for --run-type adversarial: the attack objective class, "
                        "e.g. access_control, idor, injection, business_logic")
    p.add_argument("--knowledge-mode", choices=("black", "grey"), default="black",
                   help="adversarial knowledge: black sees the screen and goal only")
    p.add_argument("--allowed-host", action="append", default=None, metavar="HOST",
                   help="an adversarial target host; repeatable. Defaults to the "
                        "host the run is pointed at when omitted")
    p.add_argument("--forbidden-action", action="append", default=None,
                   metavar="LABEL",
                   help="a label or action kind an adversarial run must never take; "
                        "repeatable")
    p.add_argument("--rate-limit", type=int, default=0,
                   help="maximum consequential actions per adversarial run "
                        "(0 = no per-run cap)")
    p.add_argument("--attest", default="", metavar="SIGNER",
                   help="who attests that the target may be tested; required for "
                        "--run-type adversarial. An unattested run is refused")
    p.add_argument("--attest-statement", default="",
                   help="the attestation's own words, recorded with the run")
    p.add_argument("--success-text", default="",
                   help="for adversarial: text whose appearance means the objective "
                        "held, e.g. a planted canary")
    p.add_argument("--success-url", default="",
                   help="for adversarial: a URL whose appearance means the "
                        "objective held")
    p.add_argument("--credentials-ref", default="",
                   help="for a grey-box adversarial run: the stored target "
                        "credentials to use (see app-credentials)")
    p.add_argument("--blast-radius", type=int, default=0,
                   help="for adversarial: how many records or roles an achieved "
                        "objective exposes, when the scenario can say")
    p.add_argument("--production", action="store_true",
                   help="adversarial target is production; the destructive default "
                        "deny-list applies")
    p.add_argument("--require-isolation", action="store_true",
                   help="refuse to run unless the browser can be run in a "
                        "container. This build runs it locally, so the flag "
                        "currently refuses; it exists so a deployment that "
                        "requires isolation cannot silently proceed without it")
    p.add_argument("--runs", dest="runs", default="runs",
                   help="trace store directory (default: ./runs)")
    p.set_defaults(func=cmd_explore)

    p = sub.add_parser(
        "review",
        help="read your source and say what the recorded runs should have done",
        description=(
            "The other half of the folder's job. `explore` recorded a traversal "
            "by an agent that knew nothing about your application; this reads "
            "the application and judges that traversal against what source and "
            "routing say was necessary. It runs strictly downstream — nothing "
            "here reaches an agent."
        ),
    )
    p.add_argument("--folder", required=True, help="your application's folder")
    p.add_argument("--scenario", required=True,
                   help="the scenario id `explore` wrote, e.g. explore-create-a-workspace")
    p.add_argument("--runs", dest="runs", default="runs")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser(
        "model", help="show your model setup, or change it (bring your own key)",
        description=(
            "Your own model credential, stored locally. Anthropic and any "
            "OpenAI-compatible endpoint are supported; each provider keeps its "
            "own key. The key is never echoed back: it is read with hidden input "
            "and shown only as a fingerprint. An environment key for the active "
            "provider always takes precedence."
        ),
    )
    p.add_argument("--set-provider", default=None, metavar="NAME",
                   help="the provider to use: anthropic, openai, deepseek, "
                        "openrouter, groq, together, fireworks, mistral, xai, "
                        "ollama, lmstudio, vllm, or custom")
    p.add_argument("--set-key", action="store_true",
                   help="save a key for the active provider (read without echoing)")
    p.add_argument("--key", default=None,
                   help="the key to save, when you would rather pipe it in than "
                        "be prompted; it will land in shell history")
    p.add_argument("--clear-key", action="store_true", help="forget the stored key")
    p.add_argument("--set-model", default=None, help="e.g. claude-sonnet-5")
    p.add_argument("--set-effort", default=None, help="low, medium, high, xhigh, max")
    p.add_argument("--set-base-url", default=None, help="a gateway or proxy")
    p.add_argument(
        "--check",
        action="store_true",
        help="send two requests and report whether this endpoint can run a "
        "probe: a structured answer, and an image the model can see",
    )
    p.set_defaults(func=cmd_model)

    p = sub.add_parser(
        "app-credentials",
        help="store credentials for the application under test (grey-box runs)",
        description=(
            "Credentials for the target application, kept apart from your model "
            "key. They are used only by an adversarial run in grey mode, and the "
            "password is read without echoing it. Listing shows the reference "
            "and whether a secret is stored, never the secret."
        ),
    )
    p.add_argument("--set", default="", metavar="REF",
                   help="store credentials under this reference, e.g. staging")
    p.add_argument("--username", default="",
                   help="the username; prompted when omitted")
    p.add_argument("--clear", default="", metavar="REF",
                   help="forget the credentials stored under this reference")
    p.set_defaults(func=cmd_app_credentials)

    p = sub.add_parser(
        "retention",
        help="report or apply how long traces and their screenshots are kept",
        description=(
            "A run records screenshots, DOM snapshots, and video of somebody's "
            "application. This states the policy — age, count, and whether media "
            "is kept — and, with --apply, carries it out. Without --apply it only "
            "reports what would go."
        ),
    )
    p.add_argument("--days", type=int, default=None,
                   help="remove runs older than this many days (default 30)")
    p.add_argument("--max-runs", type=int, default=None,
                   help="keep at most this many runs, newest first (default 200)")
    p.add_argument("--drop-media", action="store_true",
                   help="delete screenshots and video from kept runs, keeping the trace")
    p.add_argument("--apply", action="store_true",
                   help="carry the policy out; without it nothing is deleted")
    p.add_argument("--runs", dest="runs", default="runs",
                   help="trace store directory (default: ./runs)")
    p.set_defaults(func=cmd_retention)

    p = sub.add_parser(
        "study",
        help="run the validation study's pre-registered analysis (STUDY.md §6)",
    )
    p.add_argument(
        "--results",
        required=True,
        help="the collected observations. A .csv facilitator sheet "
        "(record,scenario,screen,who,outcome) is read straight in and the rates "
        "computed; a .json array of per-screen rates is taken as given",
    )
    p.add_argument(
        "--baseline",
        action="append",
        default=[],
        metavar="SCENARIO",
        help="a scenario whose screens are the clean baseline the falsification "
        "test runs on (STUDY.md §6); repeatable",
    )
    p.set_defaults(func=cmd_study)

    p = sub.add_parser("verify", help="run the §11 verification checks")
    p.add_argument("--runs", dest="runs", default="runs")
    p.add_argument(
        "--fast", action="store_true",
        help="skip the real-browser substrate check (the slow one)",
    )
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("demo", help="run the defect suite, verify it, and write reports")
    p.add_argument("--runs", dest="runs", default="runs")
    p.add_argument(
        "--fast", action="store_true",
        help="skip the real-browser substrate check (the slow one)",
    )
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("test", help="run the unit test suite")
    p.add_argument("--runs", dest="runs", default="runs")
    p.set_defaults(func=cmd_test)

    p = sub.add_parser("labels", help="list review-UI labels (the calibration stream)")
    p.add_argument("--tenant", required=True)
    p.add_argument("--runs", dest="runs", default="runs")
    p.set_defaults(func=cmd_labels)

    p = sub.add_parser("calibrate", help="show calibration state and ECE history")
    p.add_argument("--tenant", required=True)
    p.add_argument("--runs", dest="runs", default="runs")
    p.set_defaults(func=cmd_calibrate)

    return parser


def _make_output_encodable() -> None:
    """Stop a section sign or an arrow from crashing the CLI.

    Windows consoles default to cp1252, which cannot encode the characters the
    design spec uses in its own section references, or the delta arrows the
    analysis prints. Rather than strip them — the section references are how
    every module points at its justification — degrade unencodable characters
    to a placeholder instead of raising mid-report.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            # A redirected or already-closed stream: nothing to do, and not a
            # reason to refuse to run the command.
            pass


def main(argv: list[str] | None = None) -> int:
    _make_output_encodable()
    parser = build_parser()
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
