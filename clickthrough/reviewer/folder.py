"""The reviewer for an application nobody has a model of. §2.7, §4.1, §4.2, §4.4, §4.5.

The rules reviewer reads an ``App``: a route table and a declared screen per
node. That is the correctness key for a fixture, and it is exactly what the
folder-and-goal path does not have. ``explore`` starts the user's application
and drives a probe that was told nothing about it, so the trace records
coordinates and URL paths and there is no route table anywhere (§2.1). This is
what §2.7 becomes on that path: a model reading the source for the traversed
routes and the recorded trajectory, asked for the four things §4.4 wants — the
necessary route, the divergence point, the unnecessary steps, and an
attributability call on each.

**It may only judge, never originate.** The model is shown the *recorded*
trajectory and may not add an action that was not recorded, nor claim a control
was visible unless the recorded screen says so. Every observation a finding
carries is a ``Fact`` recomputed from the trace; the model's reading of a
recorded step is a ``Judgment`` carrying ``Provenance.REVIEWER``, the model's
identity and version, and a confidence (§5). A step the model names that the
run never took creates nothing — the same rule ``llm.py`` enforces for its
citations, and for the same reason.

**Retrieval is bounded and derived from the recorded routes.** §4.2 asks for
the source *relevant to the traversed routes*, not the repository. There is no
route-to-file map here: a map is per-tenant configuration in ``retrieval.py``
precisely because guessing one is how a reviewer starts citing the wrong file.
What such an application does leave us is the URL path of every screen the run
stood on, and those paths name the files that serve them. The candidates are
therefore the files a traversed route names and nothing else, and both the
number of files and the bytes read are capped and reported.

**A citation it produces is resolved before it is kept.** The model names a
``path:line``; it is checked against the folder, and one that does not resolve
is discarded and recorded rather than published (§4.5).

Screenshots are referenced, not sent: each finding carries the step's
``screenshot_ref`` and video offset so a reader opens the pixels the finding
points at. Sending them as model input is deliberately left to a caller that
needs it.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable

from ..pipeline import load_rendered_by_step, load_states
from ..schema import (
    Attributability,
    Fact,
    FactKind,
    Finding,
    FindingStatus,
    Judgment,
    JudgmentKind,
    Provenance,
    Run,
    Scenario,
    UnnecessaryClass,
    stable_id,
)
from ..severity import compose
from .base import ReviewResult

IDENTITY = "claude-reviewer"

# The recorded action was not required by the goal. A step, not a click, because
# a coordinate probe's recorded actions include scrolls and types as well.
UNNECESSARY_STEP = "unnecessary_step"

# Bounds on retrieval. §4.2 wants the relevant source, not the repository, so
# both the number of files and the bytes are capped and both caps are reported.
DEFAULT_BUDGET_FILES = 12
DEFAULT_BUDGET_BYTES = 60_000
# One file cannot eat the whole budget: a bundle that happened to match a route
# would otherwise leave every other route's source unread.
MAX_FILE_BYTES = 12_000
# The rendered text kept per step. Enough to carry what was on the screen, not
# so much that forty steps of it crowd out the source.
RENDER_EXCERPT = 320

# File kinds a reviewer can read as routing source. Anything else is bytes, and
# reading it spends the budget for nothing.
_SOURCE_SUFFIXES = (
    ".html", ".htm", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue",
    ".svelte", ".css", ".json", ".py", ".rb", ".php", ".go", ".java", ".cs",
)
# Directories that are never an application's routing source and are large
# enough that descending into them would make retrieval a repository read after
# all.
_SKIP_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env",
        "__pycache__", "dist", "build", ".next", ".nuxt", ".svelte-kit",
        "target", "vendor", ".cache", "coverage",
    }
)

SYSTEM = """You are reviewing recorded evidence of a web application being used \
by an automated agent that was told nothing about it, to decide which of the \
agent's actions the stated goal did not require.

You are given, for one run:
  1. the source relevant to the URL paths the run traversed, from the \
application's own folder;
  2. the recorded trajectory: every action the agent actually took, in order, \
with the screen it was standing on when it decided, and what changed.

You are asked for four things:

  - the necessary route — the URL paths the source implies are required to reach \
the stated goal, in the order they must be taken. Give them as the paths the \
application serves, matching the recorded ones where they correspond.
  - which recorded actions were not required, each named by its step index.
  - for each of those, an attributability call:
      - `app_communicated_poorly` — a required path existed and the screen did \
not communicate it, or a control invited an action that could not work.
      - `agent_erred` — the control was on screen, enabled, and labelled \
consistently; the agent missed or misread it.
      - `indeterminate` — the evidence does not settle it. Say so. An honest \
`indeterminate` is more useful than a confident guess.
  - the source reference that shows why, when the retrieved source shows it.

Judge only the actions that the trajectory records. You may not add an action \
the run did not take, and you may not claim a control was visible unless the \
recorded screen shows it. A caption is not a control.

If you cite source, cite a file and line that appears in the retrieved source. \
A citation that does not resolve is discarded and counted against you."""

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "necessary_route": {
            "type": "array",
            "items": {"type": "string"},
            "description": "The URL paths the goal requires, in order.",
        },
        "unnecessary_steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "step_index": {
                        "type": "integer",
                        "description": "The recorded step this refers to.",
                    },
                    "reason": {"type": "string"},
                    "source_reference": {
                        "type": "string",
                        "description": "A path:line from the retrieved source, or empty.",
                    },
                    "attributability": {
                        "type": "string",
                        "enum": [
                            Attributability.APP_COMMUNICATED_POORLY.value,
                            Attributability.AGENT_ERRED.value,
                            Attributability.INDETERMINATE.value,
                        ],
                    },
                    "confidence": {"type": "number"},
                },
                "required": [
                    "step_index",
                    "reason",
                    "source_reference",
                    "attributability",
                    "confidence",
                ],
                "additionalProperties": False,
            },
        },
        "reasoning": {"type": "string"},
    },
    "required": ["necessary_route", "unnecessary_steps", "reasoning"],
    "additionalProperties": False,
}


class FolderReviewer:
    """§2.7's reviewer for an application nobody has a model of."""

    identity = IDENTITY

    def __init__(
        self,
        client: Any,
        folder: str | Path,
        *,
        budget_files: int = DEFAULT_BUDGET_FILES,
        budget_bytes: int = DEFAULT_BUDGET_BYTES,
    ) -> None:
        self.client = client
        self.folder = Path(folder).resolve()
        self.budget_files = budget_files
        self.budget_bytes = budget_bytes
        # The configured model, used as a fallback identity for a judgment when
        # the reply does not name the version actually served.
        self.version = getattr(getattr(client, "config", None), "model", "") or "unknown"
        self.spend_usd = 0.0
        self.rejected_citations: list[str] = []

    # -- the run -----------------------------------------------------------

    def review_run(self, scenario: Scenario, run: Run, store: Any) -> ReviewResult:
        """Read one recorded run against the folder it came from. §4.4."""
        result = ReviewResult(run_id=run.id, model_identity=self.identity)
        rendered = load_rendered_by_step(store, run)
        states = load_states(store, run.id)
        trajectory, final_route = _trajectory(run, store, rendered, states)
        result.traversed_route = _collapse([e["route"] for e in trajectory])

        if run.failure_class is not None and run.failure_class.value == "infra":
            # An infrastructure failure is excluded from app metrics and has no
            # application behaviour to review (§2.2).
            result.notes.append(
                "infrastructure failure: not reviewed, and excluded from app metrics"
            )
            return result
        if not trajectory:
            # Nothing was recorded. A model asked anyway would be asked to invent
            # a trajectory, which is the one thing this layer may not do.
            result.notes.append("no recorded steps: nothing to review")
            return result

        routes = result.traversed_route + ([final_route] if final_route else [])
        source = self.retrieve(routes)
        reply = self.client.complete(
            system=SYSTEM,
            content=self._prompt(scenario, run, source, trajectory, final_route),
            schema=ANSWER_SCHEMA,
            max_tokens=4096,
        )
        self.spend_usd += reply.cost_usd or 0.0
        result.model_version = reply.model_version or self.version
        self._apply(
            result,
            scenario,
            run,
            trajectory,
            reply.data or {},
            model_version=result.model_version,
        )
        return result

    # -- retrieval ---------------------------------------------------------

    def retrieve(self, routes: Iterable[str]) -> dict[str, Any]:
        """The bounded source for these recorded routes. §4.2 input 1.

        Why this heuristic is defensible: an application nobody has a model of
        has no route table, so there is no route-to-file map to consult — and in
        ``retrieval.py`` that map is per-tenant *configuration* precisely because
        guessing it is how a reviewer starts citing the wrong file. What such an
        application does give us is the URL path of every screen the run stood
        on, and a URL path names the file that serves it. So the candidates are
        the files a traversed route names by its last segment — and the root
        route's ``index`` — and nothing else: a file no traversed route names is
        not relevant to the traversed routes and is not read.
        """
        route_list = [str(r) for r in routes if r]
        tokens = _route_tokens(route_list)
        files: list[dict[str, str]] = []
        omitted: list[str] = []
        truncated: list[str] = []
        total = 0
        for rel in _candidate_files(self.folder, tokens):
            if len(files) >= self.budget_files or total >= self.budget_bytes:
                omitted.append(rel)
                continue
            text = _read_text(self.folder / rel)
            if text is None:
                omitted.append(rel)
                continue
            excerpt = text[:MAX_FILE_BYTES]
            if len(excerpt) < len(text):
                truncated.append(rel)
            room = self.budget_bytes - total
            if len(excerpt) > room:
                excerpt = excerpt[:room]
            if not excerpt:
                omitted.append(rel)
                continue
            files.append({"path": rel, "text": excerpt})
            total += len(excerpt)
        return {
            "root": str(self.folder),
            "routes": route_list,
            "files": files,
            "omitted": omitted,
            "truncated": truncated,
            "bytes_read": total,
            "bounds": {"files": self.budget_files, "bytes": self.budget_bytes},
        }

    def resolves(self, citation: str) -> bool:
        """Whether a cited ``path:line`` exists in the folder. §4.5.

        The same guard ``RepoSource.resolve`` applies to a checkout: a citation
        that does not resolve is discarded rather than published, because a
        report that cites invented code is the fastest way to lose an
        engineering reader — and an invented route corrupts the metric it is
        paying for.
        """
        path, _, line = str(citation).rpartition(":")
        if not path or not line.isdigit():
            return False
        target = self._safe(path)
        if target is None or not target.is_file():
            return False
        try:
            count = len(target.read_text(encoding="utf-8").splitlines())
        except (UnicodeDecodeError, OSError):
            return False
        return 1 <= int(line) <= count

    def _safe(self, rel: str) -> Path | None:
        """A folder-relative path that is inside the folder.

        Read-only containment, as ``retrieval.py`` enforces it: a reviewer that
        can be walked out of with ``..`` or an absolute path is a file-read
        primitive wearing a citation's clothing.
        """
        if not rel or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
            return None
        candidate = (self.folder / rel).resolve()
        try:
            candidate.relative_to(self.folder)
        except ValueError:
            return None
        return candidate

    # -- the model ---------------------------------------------------------

    def _prompt(
        self,
        scenario: Scenario,
        run: Run,
        source: dict[str, Any],
        trajectory: list[dict[str, Any]],
        final_route: str,
    ) -> str:
        payload = {
            "goal": scenario.goal_text,
            "success_condition": scenario.success_condition,
            "run_outcome": run.outcome.value,
            "recorded_routes": [e["route"] for e in trajectory]
            + ([final_route] if final_route else []),
            "recorded_trajectory": [
                {
                    "step": e["step"],
                    "at": e["route"],
                    "action": e["action"],
                    "point": e["point"],
                    "believed_label": e["believed_label"],
                    "text": e["text"],
                    "scroll_delta": e["scroll_delta"],
                    "url_changed": e["url_changed"],
                    "changed": e["changed"],
                    "hit_target_missed": e["hit_target_missed"],
                    "error": e["error"],
                    "timestamp": e["timestamp"],
                    "rendered_text": e["rendered_text"],
                }
                for e in trajectory
            ],
            "rendered_source": {
                "files": source["files"],
                "omitted": source["omitted"],
                "bounds": source["bounds"],
            },
        }
        return json.dumps(payload, indent=1, default=str)

    def _apply(
        self,
        result: ReviewResult,
        scenario: Scenario,
        run: Run,
        trajectory: list[dict[str, Any]],
        data: dict[str, Any],
        *,
        model_version: str,
    ) -> None:
        by_step = {e["step"]: e for e in trajectory}

        raw_route = data.get("necessary_route")
        necessary = _route_set(raw_route)
        result.necessary_route = [
            str(p) for p in (raw_route or []) if isinstance(p, (str, int))
        ]
        if result.necessary_route:
            # N screens imply N-1 transitions. This omits any required input or
            # overlay dismissal — that needs a route table this path has not got
            # — and the note below says so rather than implying a precision the
            # evidence does not carry.
            result.necessary_actions = max(len(result.necessary_route) - 1, 0)
            result.divergence_step = _divergence(
                necessary, [e["route"] for e in trajectory]
            )
        else:
            result.notes.append(
                "the model read no necessary route from source; the divergence "
                "point cannot be computed without one"
            )

        for entry in data.get("unnecessary_steps") or []:
            if not isinstance(entry, dict):
                continue
            step_index = _int(entry.get("step_index"))
            recorded = by_step.get(step_index)
            if recorded is None:
                # The model named a step the run did not take. It creates
                # nothing: that is the rule this layer runs under.
                result.notes.append(
                    f"discarded an unnecessary step the run did not record: {step_index!r}"
                )
                continue

            value = str(entry.get("attributability") or "").strip()
            if value not in {a.value for a in Attributability}:
                continue
            confidence = _clamp(_float(entry.get("confidence"), 0.0))
            reason = str(entry.get("reason") or "").strip()

            citation = str(entry.get("source_reference") or "").strip()
            if citation and not self.resolves(citation):
                self.rejected_citations.append(citation)
                result.notes.append(
                    f"discarded a code reference that does not resolve: {citation!r}"
                )
                citation = ""
            if citation:
                result.citations.append(citation)

            result.findings.append(
                self._finding(
                    scenario,
                    run,
                    recorded,
                    value,
                    confidence,
                    reason,
                    citation,
                    model_version=model_version,
                )
            )

        if self.rejected_citations:
            result.notes.append(
                f"{len(self.rejected_citations)} citation(s) discarded as "
                "unresolvable (§4.5)"
            )
        if not result.findings:
            result.notes.append(
                "the model judged no recorded step unnecessary"
            )

    def _finding(
        self,
        scenario: Scenario,
        run: Run,
        recorded: dict[str, Any],
        value: str,
        confidence: float,
        reason: str,
        citation: str,
        *,
        model_version: str,
    ) -> Finding:
        step_index = recorded["step"]
        fact = Fact(
            kind=FactKind.OFF_PATH_STEP,
            step_index=step_index,
            detail=(
                f"{recorded['action']} on "
                f"{recorded['route'] or 'an unnamed screen'} is not on the "
                "necessary route the source implies"
            ),
            # Only trace-derived values here. The route the model read is its
            # opinion and travels on the judgment, never in a fact (§5).
            data={
                "route": recorded["route"],
                "action": recorded["action"],
                "point": recorded["point"],
                "believed_label": recorded["believed_label"],
                "timestamp": recorded["timestamp"],
                "url_changed": recorded["url_changed"],
            },
        )
        judgment = Judgment(
            kind=JudgmentKind.ATTRIBUTABILITY,
            step_index=step_index,
            value=value,
            confidence=confidence,
            model_identity=self.identity,
            model_version=model_version or self.version,
            question_id="reviewer.folder.unnecessary_step",
            provenance=Provenance.REVIEWER,
            reasoning=reason,
        )
        sev = compose([fact], [judgment], kind=UNNECESSARY_STEP)
        # §4.3's intent check, reusing the scenario's declared friction: a step
        # the customer declared intentional is costly, not a defect.
        klass = UnnecessaryClass.UNEXPLAINED
        if scenario.is_sanctioned(recorded["route"]):
            klass = UnnecessaryClass.INTENTIONAL_BUT_COSTLY
        return Finding(
            id=stable_id(run.id, UNNECESSARY_STEP, str(step_index), citation or ""),
            tenant_id=scenario.tenant_id,
            kind=UNNECESSARY_STEP,
            screen_ref=recorded["route"],
            summary=(
                f"Step {step_index}: {_describe(recorded)} was not required to "
                "reach the goal."
            ),
            severity=sev.value,
            severity_breakdown=sev.breakdown,
            code_ref=citation or None,
            evidence={
                "step_index": step_index,
                "timestamp": recorded["timestamp"],
                "point": recorded["point"],
                "believed_label": recorded["believed_label"],
                "dom_delta": recorded["dom_delta"],
                "rendered_evidence": {
                    "route": recorded["route"],
                    "screenshot_ref": recorded["screenshot_ref"],
                    "video_offset": recorded["video_offset"],
                },
                # Namespaced so a reader can tell the model's account from the
                # trace it is about.
                "reviewer_reason": reason,
                "reviewer_identity": self.identity,
                "citations": [citation] if citation else [],
            },
            facts=[fact],
            judgments=[judgment],
            unnecessary_class=klass,
            attributability=Attributability(value),
            attributability_confidence=confidence,
            status=FindingStatus.OPEN,
        )


# --------------------------------------------------------------------------
# Retrieval helpers
# --------------------------------------------------------------------------


def _route_tokens(routes: Iterable[str]) -> list[str]:
    """File-name tokens a traversed route implies.

    Only the last path segment is used. It names the screen, hence the file:
    ``/signup.html`` implies ``signup.html``/``signup``, ``/billing`` implies
    ``billing`` or ``billing.html``, and the root ``/`` is an application's
    ``index``. A parent segment (``/app/billing``) names a directory rather than
    the screen, and widening the match to it starts pulling in files no
    traversed route chose.
    """
    tokens: list[str] = []
    seen: set[str] = set()

    def add(token: str) -> None:
        cleaned = token.strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            tokens.append(cleaned)

    for route in routes:
        path = str(route or "").split("?")[0].split("#")[0].strip("/")
        segments = [s for s in path.split("/") if s]
        if not segments:
            add("index")
            continue
        segment = segments[-1].lower()
        if "." in segment:
            add(segment)
            add(segment.rsplit(".", 1)[0])
        else:
            add(segment)
            for ext in ("html", "js", "jsx", "ts", "tsx"):
                add(f"{segment}.{ext}")
    return tokens


def _candidate_files(root: Path, tokens: list[str]) -> list[str]:
    """Files under ``root`` that a traversed route names.

    Name-equals-route matches are ordered before those that merely share a stem
    or sit under a same-named directory, so the closest match survives the file
    cap. Binary and build directories are pruned rather than walked, because
    descending into ``node_modules`` would make this a repository read in all
    but name.
    """
    if not tokens or not root.is_dir():
        return []
    wanted = set(tokens)
    exact: list[str] = []
    related: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for filename in sorted(filenames):
            parts = Path(dirpath, filename).relative_to(root).as_posix().lower().split("/")
            name = parts[-1]
            if "." in name and not name.endswith(_SOURCE_SUFFIXES):
                continue
            stem = name.rsplit(".", 1)[0]
            rel = "/".join(parts)
            if name in wanted or stem in wanted:
                exact.append(rel)
            elif any(part in wanted for part in parts[:-1]):
                related.append(rel)
    return exact + related


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


# --------------------------------------------------------------------------
# Trajectory and comparison helpers
# --------------------------------------------------------------------------


def _trajectory(
    run: Run,
    store: Any,
    rendered: dict[int, dict[str, Any]],
    states: dict[str, dict[str, str]],
) -> tuple[list[dict[str, Any]], str]:
    """The recorded run, as the reviewer is shown it.

    Everything here is read from the trace — the action, where the agent stood,
    what changed, the rendered text. Nothing is inferred: this *is* the
    trajectory, and the model may not go beyond it.
    """
    entries: list[dict[str, Any]] = []
    for step in run.steps:
        evidence = rendered.get(step.index) or {}
        route = str(
            evidence.get("route")
            or states.get(step.state_ref, {}).get("route")
            or ""
        )
        text = store.read_artifact(f"{run.id}/steps/{step.index:04d}.screen.txt", "")
        entries.append(
            {
                "step": step.index,
                "route": route,
                "action": step.action.kind.value,
                "point": list(step.action.point) if step.action.point else None,
                "believed_label": step.action.believed_label,
                "text": step.action.text,
                "scroll_delta": step.action.scroll_delta,
                "url_changed": step.dom_delta.url_changed,
                "changed": (
                    step.dom_delta.added + step.dom_delta.removed + step.dom_delta.changed
                ),
                "dom_delta": step.dom_delta.to_dict(),
                "hit_target_missed": step.hit_target_missed,
                "error": step.error_message,
                "timestamp": round(step.timestamp, 3),
                "screenshot_ref": step.screenshot_png,
                "video_offset": step.video_offset,
                "rendered_text": text[:RENDER_EXCERPT],
            }
        )
    final = (
        states.get(run.final_state_ref, {}).get("route")
        or (entries[-1]["route"] if entries else "")
    )
    return entries, str(final or "")


def _collapse(routes: Iterable[str]) -> list[str]:
    """Consecutive-duplicate-free screens, as ``consensus.screen_sequence`` reads one."""
    out: list[str] = []
    for route in routes:
        if not route:
            continue
        if not out or out[-1] != route:
            out.append(route)
    return out


def _normalise(path: Any) -> str:
    text = str(path or "").split("?")[0].split("#")[0].strip().strip("/")
    return text.lower()


def _route_set(raw: Any) -> set[str]:
    if not isinstance(raw, (list, tuple)):
        return set()
    return {_normalise(p) for p in raw if str(p).strip()}


def _divergence(necessary: set[str], routes: Iterable[str]) -> int | None:
    """The first recorded step standing off the necessary route. §1.1.

    Same semantics as the analyzer's weak divergence signal: the first step
    whose *screen* is not on the route, computed in our code from the model's
    route and the recorded paths rather than asserted by the model.
    """
    for index, route in enumerate(routes):
        if route and _normalise(route) not in necessary:
            return index
    return None


def _describe(recorded: dict[str, Any]) -> str:
    label = recorded.get("believed_label")
    point = recorded.get("point")
    what = str(recorded.get("action") or "action")
    if label:
        what += f" on {label!r}"
    if point:
        what += f" at {tuple(point)}"
    return what


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))
