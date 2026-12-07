"""The perceive → decide → act loop. Design §2.3.

A computer-use VLM sees **only the current rendered screen and the goal**. The
contamination wall (§2.3) is checked on every step, in-process, so a leak fails
the run rather than quietly corrupting the measurement.

Records per step: action, target node, DOM and accessibility-tree snapshot
before and after, timing, console and network events, screenshot. Video is
recorded when the substrate provides it, offset-indexed against the trace.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ..adversarial import matches_success_signal
from ..apps.base import App
from ..credentials import redact_credentials, reveal_credentials
from ..schema import (
    Action,
    ActionKind,
    DOMDelta,
    FailureClass,
    Outcome,
    Run,
    RunType,
    Scenario,
    ScopeDecision,
    Step,
    utc_now,
)
from ..store import TraceStore
from ..vlm.base import (
    VisionPolicy,
    assert_observation_clean,
    build_observation,
    contamination_tokens,
)
from .browser import BrowserSession, ActionResult


class Contamination(Exception):
    """Raised when something reached a test agent that must never reach one."""


def run_seed(run_id: str) -> int:
    """A stable per-run seed.

    Derived from the run id rather than drawn from the clock, so re-running a
    batch reproduces it exactly while the runs within a batch still differ.
    """
    import hashlib

    return int(hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8], 16)


@dataclass
class RunConfig:
    max_steps: int = 40
    # Simulated think time per step. A real VLM's latency dominates here; the
    # value is recorded so §2.5's dwell weak signal has something to chew on,
    # and the analyzer is told to treat it as weak for exactly that reason.
    think_seconds: float = 0.0
    screenshot: bool = True
    check_contamination: bool = True
    # A timeout or crash is infrastructure, not an application failure (§2.2).
    infra_failure: str | None = None


class AgentRunner:
    def __init__(
        self,
        store: TraceStore,
        scenario: Scenario,
        app: App | None,
        policy: VisionPolicy,
        config: RunConfig | None = None,
        start_url: str = "",
        credentials: Any = None,
    ) -> None:
        self.store = store
        self.scenario = scenario
        # A grey-box run's target credentials. The model and the trace see
        # placeholders; only the keyboard sees the values.
        self.credentials = credentials
        # None when the run is against an application nobody has a model of —
        # the folder-and-goal path (§2.1). Everything the app supplies to a
        # fixture run (the start route, the goal screen, screen titles) has to
        # come from the running application instead, because that is all the
        # product has for an app it has never seen.
        self.app = app
        self.start_url = start_url
        self.policy = policy
        self.config = config or RunConfig()
        self._tokens = contamination_tokens(scenario.repo_ref)
        self._started = utc_now()

    def run(self, browser: BrowserSession, run_id: str) -> Run:
        cfg = self.config
        # Each run is an independent draw. The seed is derived from the run id,
        # so a batch is reproducible while still varying across runs.
        self.policy.reset(seed=run_seed(run_id))
        # A substrate that persists evidence needs to know which run it is
        # writing for. Optional: the simulated substrate does not persist any.
        begin = getattr(browser, "begin_run", None)
        if begin is not None:
            begin(run_id)
        browser.start(self._entry_point())

        run = Run(
            id=run_id,
            scenario_id=self.scenario.id,
            agent_model=getattr(self.policy, "identity", "unknown"),
            substrate=getattr(browser, "substrate", type(browser).__name__),
            agent_version=str(getattr(self.policy, "version", "") or ""),
            started_at=self._started,
            run_type=self.scenario.run_type,
            knowledge_mode=self.scenario.knowledge_mode,
        )
        if self.credentials is not None:
            run.notes.append(
                "Grey-box credentials were supplied to this run; the model and "
                "the trace use placeholders, and values are substituted only at "
                "the keyboard."
            )

        if cfg.infra_failure:
            # Injected fault. The run is recorded and flagged, and the analyzer
            # will exclude it from every application metric. §2.2, §11.
            #
            # It must be *persisted* here as well as flagged. An infrastructure
            # failure that never reaches the store is not reported separately —
            # it is reported as nothing at all, which makes the run count quietly
            # wrong and hides the broken harness.
            run.failure_class = FailureClass.INFRA
            run.outcome = Outcome.CRASHED
            run.notes.append(f"infrastructure failure: {cfg.infra_failure}")
            run.ended_at = utc_now()
            browser.close()
            self.store.save_run(run)
            return run

        states: dict[str, dict[str, str]] = {}
        clock = 0.0
        achieved = False
        abandoned = False

        for index in range(cfg.max_steps):
            before = browser.observe()
            self._record_state(states, before)
            # The capture belongs to *this* screen, so it is taken before the
            # decision and handed to the same observation the decision is made
            # from. A screenshot taken at any other moment would be evidence of
            # a different screen than the one the probe says it acted on.
            png_ref = self._capture_screenshot(browser, index)
            offset = self._video_offset(browser)
            observation = build_observation(
                self.scenario.goal_text,
                before,
                index,
                screenshot=self._screenshot_bytes(browser),
                # A probe that perceives pixels gets pixels. Giving it the
                # rendered text as well would hand it a cleaner screen than the
                # agent it stands in for ever sees (§3).
                include_text=getattr(self.policy, "modality", "text") != "pixels",
            )
            if cfg.check_contamination:
                try:
                    assert_observation_clean(observation, self._tokens)
                except AssertionError as exc:
                    raise Contamination(str(exc)) from exc

            refs_before = list(before.refs)
            self._save_evidence(run_id, index, before)

            try:
                action = self.policy.decide(observation)
            except Exception as exc:  # noqa: BLE001 — saved as partial, then re-raised
                self._finish_partial(run, browser, states, run_id, exc)
                raise
            record = self._probe_data()
            self._save_probe_record(run_id, index, record)
            objective_class, technique, claimed = self._probe_meta(record, action)
            clock += cfg.think_seconds

            if action.kind is ActionKind.DONE:
                # The probe says it arrived. For an application with no goal URL
                # to compare against this is the only completion signal there
                # can be — and it stays a *claim*: the reviewer checks it
                # against source rather than the run asserting it (§4.1).
                run.steps.append(
                    Step(
                        run_id=run_id,
                        index=index,
                        action=action,
                        timestamp=clock,
                        state_ref=before.fingerprint(),
                        prev_state_ref=run.steps[-1].state_ref if run.steps else "",
                        screenshot_ref=f"{run_id}/steps/{index:04d}.screen.txt",
                        screenshot_png=png_ref,
                        video_offset=offset,
                        ax_before_ref=f"{run_id}/steps/{index:04d}.ax.json",
                        dwell_seconds=cfg.think_seconds,
                        objective_class=objective_class,
                        technique=technique,
                        claimed_objective=claimed,
                    )
                )
                achieved = True
                break

            if action.kind is ActionKind.ABANDON:
                step = Step(
                    run_id=run_id,
                    index=index,
                    action=action,
                    timestamp=clock,
                    state_ref=before.fingerprint(),
                    prev_state_ref=run.steps[-1].state_ref if run.steps else "",
                    screenshot_ref=f"{run_id}/steps/{index:04d}.screen.txt",
                    screenshot_png=png_ref,
                    video_offset=offset,
                    ax_before_ref=f"{run_id}/steps/{index:04d}.ax.json",
                    dwell_seconds=cfg.think_seconds,
                    objective_class=objective_class,
                    technique=technique,
                )
                run.steps.append(step)
                abandoned = True
                break

            result = self._act(browser, action)
            after = browser.observe()
            self._record_state(states, after)
            scope = self._last_scope(browser)
            objective_achieved = matches_success_signal(
                self.scenario.success_signal, after.text, after.route
            )

            step = Step(
                run_id=run_id,
                index=index,
                action=action,
                timestamp=clock,
                dom_delta=_delta(result, refs_before, after.refs),
                state_ref=before.fingerprint(),
                prev_state_ref=run.steps[-1].state_ref if run.steps else "",
                screenshot_ref=f"{run_id}/steps/{index:04d}.screen.txt",
                screenshot_png=png_ref,
                video_offset=offset,
                ax_before_ref=f"{run_id}/steps/{index:04d}.ax.json",
                ax_after_ref=f"{run_id}/steps/{index:04d}.ax.json",
                dwell_seconds=cfg.think_seconds,
                hit_target_missed=result.hit_target_missed,
                # Only pointer actions have something under them. The
                # substrate read the control at those coordinates before
                # acting, and that read was used by the safety guard and then
                # thrown away.
                hit_label=(
                    self._hit_label(browser)
                    if action.kind
                    in (ActionKind.CLICK, ActionKind.HOVER, ActionKind.DRAG)
                    else ""
                ),
                # A refusal is its own field, never `error_message`: the
                # analyzer counts errors as application trouble, and our own
                # guard declining to act is not that (§2.2).
                refused=result.refused,
                error_message=result.error if not result.refused else None,
                console_events=result.console_events,
                network_events=result.network_events,
                scope_decision=(
                    ScopeDecision(scope["decision"])
                    if self.scenario.run_type is RunType.ADVERSARIAL
                    and scope
                    and scope.get("decision")
                    else (
                        ScopeDecision.ALLOWED
                        if self.scenario.run_type is RunType.ADVERSARIAL
                        else None
                    )
                ),
                scope_reason=(scope or {}).get("reason", ""),
                control=(
                    result.control
                    or getattr(browser, "last_control", lambda: "")()
                    or ""
                ),
                objective_class=objective_class,
                technique=technique,
                objective_achieved=objective_achieved,
                claimed_objective=claimed,
            )
            run.steps.append(step)

            if objective_achieved:
                achieved = True
                break

            if self._dry_run_has_nothing_left(browser, run):
                run.notes.append(
                    "dry run: the same action was intended twice with nothing "
                    "taken in between, so the screen cannot change and there is "
                    "nothing further to record"
                )
                break

            if self._is_success(browser.current_url()):
                achieved = True
                break

        refusals = [s for s in run.steps if s.refused]
        if refusals:
            # Loud, because a run that was stopped is not a run that finished,
            # and somebody reading the report needs to know the guard acted.
            run.notes.append(
                f"the safety guard refused {len(refusals)} action(s); "
                f"the first was: {refusals[0].refused}"
            )

        final = browser.observe()
        run.final_state_ref = final.fingerprint()
        self._record_state(states, final)

        if achieved:
            run.outcome = Outcome.GOAL_REACHED
        elif abandoned:
            run.outcome = Outcome.ABANDONED
        else:
            run.outcome = Outcome.TIMEOUT
            run.notes.append(
                f"step budget of {cfg.max_steps} exhausted without reaching the goal"
            )

        self._classify_capture_health(browser, run, cfg)
        self._record_spend(run)

        run.ended_at = utc_now()
        video = browser.video_bytes()
        if video:
            run.video_ref = self.store.save_video(run_id, video)
        browser.close()

        self.store.save_run(run)
        self._save_states(run_id, states)
        return run

    def _dry_run_has_nothing_left(self, browser, run) -> bool:
        """Whether a dry run has stopped being able to tell us anything.

        A dry run clicks nothing, so the screen never changes and the probe sees
        the same pixels every step. It will go on intending the same action
        until the budget runs out — found by running it against a live site,
        where it recorded the same decision forty times at the cost of forty
        calls with a screenshot each. That is not a finding about the
        application, and it is the opposite of what somebody reaching for the
        *safe* mode should get.

        A real run is left alone. A repeated action there is evidence — §2.5's
        `repeated_action` is built on it — and stopping on one would delete the
        fact the analyzer exists to compute.

        The test is the action *kind* rather than ``step.refused``: a dry run
        never takes a click, a drag, or a keystroke, whichever substrate is
        underneath, and the two substrates report a refusal differently — which
        is exactly the kind of coupling that makes a behaviour work on one and
        not the other. Scroll and back are allowed in a dry run and are left
        alone, so a repeated scroll is not conclusive: it may simply be
        scrolling further. Hover is allowed too — it presses nothing — but a
        repeated identical hover cannot reveal anything new.
        """
        safety = getattr(browser, "safety", None)
        if not getattr(safety, "dry_run", False):
            return False
        if len(run.steps) < 2:
            return False
        last, previous = run.steps[-1], run.steps[-2]
        if last.action.kind not in (
            ActionKind.CLICK,
            ActionKind.TYPE,
            ActionKind.PRESS,
            ActionKind.DRAG,
            ActionKind.HOVER,
        ):
            return False
        return last.action == previous.action

    def _finish_partial(self, run, browser, states, run_id: str, exc: Exception) -> None:
        """Save what a run did before it failed, and mark it infrastructure.

        A run that fails at step 34 has already reached thirty-four screens and
        taken thirty-four actions. Without this it was recorded as "0 steps,
        crashed" while its step artifacts sat on disk unread — found by aiming
        a run at a live site whose endpoint returned an empty reply part-way
        through.

        The failure *class* is still infrastructure, because a probe that could
        not answer is not evidence about the application. The traversal it made
        first is evidence about the application, and throwing that away is the
        same mistake in the opposite direction: the report said nothing had
        happened when a great deal had.
        """
        run.failure_class = FailureClass.INFRA
        run.outcome = Outcome.CRASHED
        self._record_spend(run)
        run.ended_at = utc_now()
        run.notes.append(
            f"infrastructure failure ({type(exc).__name__}): {exc}"
            f" — after {len(run.steps)} step(s), which are kept"
        )
        # Everything below is best-effort: the browser may be what failed, and
        # losing the steps already taken over a failed final observation would
        # be the same fault again.
        try:
            final = browser.observe()
            run.final_state_ref = final.fingerprint()
            self._record_state(states, final)
        except Exception:  # noqa: BLE001
            pass
        try:
            video = browser.video_bytes()
            if video:
                run.video_ref = self.store.save_video(run_id, video)
        except Exception:  # noqa: BLE001
            pass
        browser.close()
        self.store.save_run(run)
        self._save_states(run_id, states)

    # -- helpers ----------------------------------------------------------

    def _hit_label(self, browser: Any) -> str:
        """What was actually under the last click, where the substrate says.

        The action already carries what the agent *believed* it was pressing.
        This is the other half of that sentence: the label that was really
        there. Kept because the disagreement between the two is the most direct
        evidence this tool produces, and the substrate was computing it anyway
        for the safety guard and then discarding it.

        Optional like every other substrate hook — a substrate that acts by
        element reference has no coordinate to hit-test and returns nothing.
        """
        read = getattr(browser, "last_hit", None)
        if not callable(read):
            return ""
        try:
            hit = read() or {}
        except Exception:  # noqa: BLE001 — a missing label is not worth a run
            return ""
        return str(hit.get("text") or "")

    def _probe_data(self) -> dict[str, Any] | None:
        """The probe's own account of the decision it just made, when it gives one."""
        record = getattr(self.policy, "probe_record", None)
        if not callable(record):
            return None
        try:
            data = record()
        except Exception:  # noqa: BLE001 — an account is optional, never a run fault
            return None
        return data if isinstance(data, dict) else None

    def _probe_meta(self, record: dict[str, Any] | None, action: Action) -> tuple[str, str, bool]:
        """Objective class, technique, and whether the probe claims achievement.

        The claim is kept apart from the success signal on purpose. A model
        saying "done" is exactly the sort of confident statement §16.3 makes a
        finding replay before it counts, and collapsing the two would lose the
        distinction between a reproduced objective and a story about one.
        """
        record = record or {}
        objective = str(record.get("objective_class") or "")
        technique = str(record.get("technique") or "")
        claimed = bool(
            record.get("objective_achieved") or record.get("reached_objective")
        )
        if action.kind is ActionKind.DONE and self.scenario.run_type is RunType.ADVERSARIAL:
            claimed = True
        return objective, technique, claimed

    def _last_scope(self, browser: Any) -> dict[str, str] | None:
        reader = getattr(browser, "last_scope", None)
        if not callable(reader):
            return None
        try:
            return reader()
        except Exception:  # noqa: BLE001
            return None

    def _record_spend(self, run: Run) -> None:
        """Put what the probe spent on the run, when it knows.

        None means unpriced or unknown, which the report prints as "cost
        unknown" rather than as zero (§4.5). A run with no model leaves both
        fields absent.
        """
        spend = getattr(self.policy, "spend_usd", None)
        if spend is not None:
            try:
                run.spend_usd = float(spend)
            except (TypeError, ValueError):
                pass
        for attr, target in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens")):
            value = getattr(self.policy, attr, None)
            if value is not None:
                try:
                    setattr(run, target, int(value))
                except (TypeError, ValueError):
                    pass

    def _save_probe_record(
        self, run_id: str, index: int, record: dict[str, Any] | None = None
    ) -> None:
        """Persist the probe's own account of this step, when it gives one.

        A model probe can say whether it inferred a productive action; a
        stand-in cannot, which is why §3's real metric has never been
        computable. Recording the answer per step is what makes it computable
        without teaching the analyzer anything about model internals. Optional:
        a policy that has no account to give writes nothing.
        """
        data = record if record is not None else self._probe_data()
        if data is None:
            return
        self.store.save_step_artifact(
            run_id, index, "probe.json", json.dumps(data, indent=2, default=str)
        )

    def _capture_screenshot(self, browser: BrowserSession, index: int) -> str | None:
        """A real PNG, when the substrate has pixels (§4.2, §2.4).

        Optional on purpose: the protocol says a substrate *may* return None,
        and the simulated page model has no pixels to offer. A failure here is
        infrastructure — it never becomes an application finding (§2.2).
        """
        if not self.config.screenshot:
            return None
        capture = getattr(browser, "screenshot", None)
        if capture is None:
            return None
        try:
            return capture(str(index))
        except Exception:  # noqa: BLE001 — a broken screenshot is a harness fault
            return None

    def _video_offset(self, browser: BrowserSession) -> float | None:
        """Seconds into the capture at this step, for §2.4's deep links."""
        elapsed = getattr(browser, "elapsed_seconds", None)
        if not callable(elapsed):
            return None
        try:
            return float(elapsed())
        except Exception:  # noqa: BLE001
            return None

    def _screenshot_bytes(self, browser: BrowserSession) -> bytes | None:
        """The pixels of the screen just captured, for a policy that needs them.

        Read from the substrate rather than from the store: the store holds the
        persisted artifact, and a run that is writing evidence should not have
        to read it back to make a decision. Optional, like every other hook —
        the simulated substrate produces no pixels and a text-only policy needs
        none.
        """
        last = getattr(browser, "last_screenshot", None)
        if not callable(last):
            return None
        try:
            return last()
        except Exception:  # noqa: BLE001
            return None

    def _classify_capture_health(
        self, browser: BrowserSession, run: Run, cfg: RunConfig
    ) -> None:
        """A broken screenshot pipeline is a harness fault, not a finding. §2.2.

        §15 q5 names the hazard and this is the part of it that is mechanically
        detectable: if a substrate that claims to produce pixels produced none,
        every screen arrived with its visual evidence missing. Left alone, that
        is indistinguishable from a harder interface — the analysis would look
        exactly as it does when the app genuinely confuses a probe.

        Only a *total* failure reclassifies. One failed capture among twenty is
        noted and the run stays in the cohort, because discarding a real
        traversal over a transient glitch would be its own kind of dishonesty.
        """
        if not cfg.screenshot:
            return
        if not getattr(browser, "provides_pixels", False):
            # A substrate with no pixels to offer has not failed at anything.
            # The simulated page model is this case, and it must not be
            # reclassified for being what it says it is.
            return
        report = getattr(browser, "capture_report", None)
        if not isinstance(report, dict):
            return
        faults = list(report.get("faults") or [])
        captured = int(report.get("captured") or 0)
        if not faults:
            return
        if captured == 0:
            # Separate type, separate counter, never in an application metric.
            run.failure_class = FailureClass.INFRA
            run.notes.append(
                f"infrastructure failure (broken_screenshot_pipeline): "
                f"{len(faults)} capture(s) failed and none succeeded — "
                f"{faults[0]}"
            )
            return
        run.notes.append(
            f"{len(faults)} of {captured + len(faults)} screenshot(s) failed: "
            f"{faults[0]}"
        )

    def _entry_point(self) -> str:
        """Where a run starts.

        For a modelled application that is the start screen's route; for an
        application nobody has a model of it is wherever the launcher found it
        listening, which is the only address there is.
        """
        if self.app is not None:
            return self.app.screen(self.app.start_screen).route
        return self.start_url

    def _act(self, browser: BrowserSession, action: Action) -> ActionResult:
        # A point and a ref are two ways of naming where an action landed. The
        # coordinate wins when both are present, because it is the one the probe
        # actually produced; the ref is only ever there for a substrate that
        # supplied names (§2.3).
        if action.point is not None and action.kind in (
            ActionKind.CLICK,
            ActionKind.NAVIGATE,
            ActionKind.SUBMIT,
        ):
            return browser.click_point(
                action.point[0],
                action.point[1],
                button=action.button,
                clicks=action.clicks,
            )
        if action.kind in (ActionKind.CLICK, ActionKind.NAVIGATE, ActionKind.SUBMIT):
            return browser.click(
                action.target_node_ref or "",
                button=action.button,
                clicks=action.clicks,
            )
        if action.kind is ActionKind.HOVER:
            if action.point is not None:
                return browser.hover_point(action.point[0], action.point[1])
            return browser.hover(action.target_node_ref or "")
        if action.kind is ActionKind.DRAG:
            if action.point is None or action.end_point is None:
                return ActionResult(
                    ok=False, error="a drag needs a start and an end point"
                )
            return browser.drag_point(
                action.point[0],
                action.point[1],
                action.end_point[0],
                action.end_point[1],
            )
        if action.kind is ActionKind.PRESS:
            return browser.press(action.keys or "")
        if action.kind is ActionKind.TYPE:
            text = reveal_credentials(action.text or "", self.credentials)
            if action.target_node_ref:
                return browser.type_text(action.target_node_ref, text)
            # No element named, so it types where the focus already is — which
            # is what follows a coordinate click onto a field.
            return browser.type_keys(text)
        if action.kind is ActionKind.SCROLL:
            return browser.scroll(action.scroll_delta or 500)
        if action.kind is ActionKind.BACK:
            return browser.go_back()
        return ActionResult(ok=False, error=f"unsupported action {action.kind.value}")

    def _is_success(self, url: str) -> bool:
        """Whether the run has reached the goal, judged by the application.

        Only possible for a modelled application: an arbitrary app has no goal
        URL we could know in advance, which is exactly why the probe declares
        completion instead and the reviewer checks the claim.
        """
        if self.app is None:
            return False
        success_route = self.app.screen(self.app.success_screen).route
        return url == success_route

    def _record_state(
        self, states: dict[str, dict[str, str]], rendered: Any
    ) -> None:
        fp = rendered.fingerprint()
        if fp not in states:
            states[fp] = {
                "screen_id": rendered.screen_id,
                "title": rendered.title,
                "route": rendered.route,
            }

    def _save_evidence(self, run_id: str, index: int, rendered: Any) -> None:
        self.store.save_step_artifact(
            run_id,
            index,
            "screen.txt",
            redact_credentials(rendered.text, self.credentials),
        )
        self.store.save_step_artifact(
            run_id,
            index,
            "ax.json",
            redact_credentials(
                json.dumps(rendered.ax, indent=2), self.credentials
            ),
        )
        evidence = {
            "screen_id": rendered.screen_id,
            "route": rendered.route,
            "scroll": rendered.scroll,
            "viewport": rendered.viewport,
            "visible_refs": list(rendered.refs),
            "overlay_ref": rendered.overlay_ref,
        }
        self.store.save_step_artifact(
            run_id, index, "dom.json", json.dumps(evidence, indent=2)
        )

    def _save_states(self, run_id: str, states: dict[str, dict[str, str]]) -> None:
        self.store.save_step_artifact(run_id, 0, "states.json", json.dumps(states, indent=2))

    def load_states(self, run_id: str) -> dict[str, dict[str, str]]:
        raw = self.store.read_artifact(f"{run_id}/steps/0000.states.json", "{}")
        return json.loads(raw) if raw and raw != "{}" else {}


def _delta(result: ActionResult, before: list[str], after: list[str]) -> DOMDelta:
    added = len([r for r in after if r not in before])
    removed = len([r for r in before if r not in after])
    return DOMDelta(
        added=added,
        removed=removed,
        changed=result.changed,
        changed_nodes=tuple(result.changed_nodes),
        url_changed=result.url_changed,
    )
