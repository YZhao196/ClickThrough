"""Reviewer seam and its fixed input contract. Design §4.

Why source is the key (§4.1): consensus cannot establish correctness. If eight
of ten agents click the obvious-but-wrong control, consensus records that click
as expected and marks the screen clean. Customer-declared paths encode the
team's assumptions about their own product, which is frequently the thing that
is wrong.

**The reviewer is the only component with repository knowledge. It runs
strictly downstream of the trace and never influences a test agent.**
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..apps.base import App
from ..schema import Episode, Finding, Run, Scenario
from ..analyzer import RunAnalysis


@dataclass
class ReviewInput:
    """The three fixed inputs of §4.2. Nothing else is passed to a reviewer."""

    scenario: Scenario
    app: App
    run: Run
    analysis: RunAnalysis
    episodes: list[Episode] = field(default_factory=list)
    # 1. Retrieved source relevant to the traversed routes — not the whole
    #    repository.
    retrieved_source: dict[str, Any] = field(default_factory=dict)
    # 2. Routing/route table for the app.
    route_table: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # 3. Rendered evidence for the screens faced: what was on each screen, as
    #    rendered, per step. Mandatory — see §4.2 on the mis-attribution bias
    #    that follows from source-only review.
    rendered_by_step: dict[int, dict[str, Any]] = field(default_factory=dict)

    @property
    def necessary_route(self) -> list[str]:
        return self.app.minimal_route()

    @property
    def sanctioned_screens(self) -> set[str]:
        return {sf.screen_ref for sf in self.scenario.sanctioned_frictions}

    def source_citation(self, screen_id: str, node_ref: str) -> str | None:
        """Where this control lives in the repository, when one was retrieved.

        Returns None when retrieval is not configured, so the caller falls back
        to the model reference it has always used. The distinction matters: a
        finding that cites ``web/routes/team.tsx:11`` is making a claim about
        source, and a finding that cites ``team:t.invite`` is making a claim
        about the fixture model. They should not look alike.
        """
        retrieved = self.retrieved_source.get("retrieved") or {}
        citations = retrieved.get("citations") or {}
        return citations.get(f"{screen_id}:{node_ref}")

    @property
    def retrieval_identity(self) -> str:
        retrieved = self.retrieved_source.get("retrieved") or {}
        return str((retrieved.get("repo") or {}).get("ref") or "")


@dataclass
class ReviewResult:
    """Reviewer output per run. §4.4."""

    run_id: str
    necessary_route: list[str] = field(default_factory=list)
    necessary_actions: int = 0
    traversed_route: list[str] = field(default_factory=list)
    divergence_step: int | None = None
    findings: list[Finding] = field(default_factory=list)
    # Every code reference the reviewer cited. Verified before the result is
    # accepted, so a hallucinated route cannot corrupt the metric (§4.5).
    citations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    model_identity: str = ""
    model_version: str = ""


@runtime_checkable
class Reviewer(Protocol):
    identity: str
    version: str

    def review(self, review_input: ReviewInput) -> ReviewResult:
        """Produce the necessary path, unnecessary clicks and screens, and
        attributability for one run. §4.4."""


class HallucinatedReference(Exception):
    """A reviewer cited something that does not exist in the repository."""


def verify_citations(app: App, result: ReviewResult, repo: Any = None) -> None:
    """Assert every cited code reference resolves. §11.

    Retrieval quality is load-bearing: a hallucinated route corrupts the
    unnecessary-click metric (§4.5). An unresolvable citation is treated as a
    hard failure rather than a footnote, because a report that cites invented
    code is the fastest way to lose an engineering reader.

    Two kinds of citation resolve here, and they are not interchangeable. A
    model reference (``team:t.invite``) resolves against the fixture app; a
    source reference (``web/routes/team.tsx:11``) resolves against the checkout
    and only when one was actually retrieved. A source reference with no
    checkout behind it is exactly the unresolvable citation this refuses.
    """
    known: set[str] = set()
    for screen in app.all_screens():
        for node in screen.nodes:
            known.add(node.ref)
            known.add(f"{screen.id}:{node.ref}")
            known.add(screen.id)
    for citation in result.citations:
        if citation in known:
            continue
        if repo is not None and repo.resolve(citation):
            continue
        raise HallucinatedReference(
            f"reviewer cited {citation!r}, which does not resolve in "
            f"{app.id!r} or in the retrieved source"
        )
