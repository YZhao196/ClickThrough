"""The code-aware reviewer, backed by a model. Design §2.7, §4.2, §4.4, §4.5.

§4.4 asks the reviewer for four things: the necessary path, the traversed path,
the divergence point, and an **attributability judgment** on each unnecessary
click and screen. The rules-based reviewer produces the first three from source
and routing — and states a fixed 0.7 confidence on the fourth because it has no
basis for anything better. That is the gap this fills.

**It may only add opinion, never originate an observation.** The findings come
from the rules reviewer; this one attaches reasoning and an attributability
call to them. That ordering is not tidiness. §4.1 makes source and routing the
correctness key precisely because a model reading a description will confidently
invent a coherent story, and §5 makes facts and opinions different types so the
facts can survive every model in the pipeline being wrong. A reviewer that could
originate findings would be a model deciding what happened, which is the failure
mode the whole architecture is arranged around avoiding.

So the rules reviewer runs first, unchanged, and this one enriches its output.
The enrichment is additive and visible: the deterministic finding keeps its
facts, and gains a ``Judgment`` carrying the model's identity, version, question
id, and confidence.

**Citations are checked, not trusted.** A cited path is verified against the
checkout before it is kept; one that does not resolve is discarded and recorded,
because §4.5 says a hallucinated route corrupts the unnecessary-click metric and
a report that cites invented code is the fastest way to lose an engineering
reader.
"""

from __future__ import annotations

import json
from typing import Any

from ..schema import (
    Attributability,
    Judgment,
    JudgmentKind,
    Provenance,
)
from .base import ReviewInput, ReviewResult, verify_citations
from .deterministic import DeterministicReviewer

IDENTITY = "claude-reviewer"

SYSTEM = """You are reviewing recorded evidence of a web application being used \
by an automated agent, to decide where an interface failed to communicate.

You are given, for one run:
  1. the source relevant to the routes the agent traversed, when a repository \
was retrieved;
  2. the routing table, which states what is *possible* and what is *minimal*;
  3. the rendered evidence for the screens the agent actually faced — what was \
on each screen as rendered, which is not the same as what the routing permits.

Findings have already been produced by a rules-based reviewer comparing source \
and routing against the render. Your job is not to find more. It is to judge \
each one:

  - `app_communicated_poorly` — a coherent path existed in source and was not \
communicated on the rendered screen.
  - `agent_erred` — the control was on screen, enabled, and labelled \
consistently; the agent missed or misread it.
  - `indeterminate` — the evidence does not settle it. Say so. An honest \
`indeterminate` is more useful than a confident guess, and the two are treated \
differently downstream.

Judge only from the evidence given. Do not speculate about screens the agent \
never faced, and do not claim a control was visible unless the render says so. \
A caption is not a control.

If you cite source, cite a file and line that appears in the retrieved source. \
A citation that does not resolve is discarded and counted against you."""

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "judgments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "finding_id": {"type": "string"},
                    "attributability": {
                        "type": "string",
                        "enum": [
                            Attributability.APP_COMMUNICATED_POORLY.value,
                            Attributability.AGENT_ERRED.value,
                            Attributability.INDETERMINATE.value,
                        ],
                    },
                    "confidence": {"type": "number"},
                    "reasoning": {"type": "string"},
                    "code_reference": {
                        "type": "string",
                        "description": (
                            "A path:line from the retrieved source, or empty."
                        ),
                    },
                },
                "required": [
                    "finding_id",
                    "attributability",
                    "confidence",
                    "reasoning",
                    "code_reference",
                ],
                "additionalProperties": False,
            },
        }
    },
    "required": ["judgments"],
    "additionalProperties": False,
}


class ClaudeReviewer:
    """A ``Reviewer`` that adds attributability reasoning to the rules output."""

    identity = IDENTITY

    def __init__(self, client: Any, *, rules: Any = None, repo: Any = None) -> None:
        self.client = client
        self.version = getattr(getattr(client, "config", None), "model", "") or "unknown"
        self.rules = rules or DeterministicReviewer()
        self.repo = repo
        self.spend_usd = 0.0
        self.rejected_citations: list[str] = []

    def review(self, review_input: ReviewInput) -> ReviewResult:
        result = self.rules.review(review_input)
        if not result.findings:
            # Nothing to attribute. Asking anyway would invite the model to
            # produce an opinion about a finding that does not exist, and the
            # whole point of this layer is that it adds to observations rather
            # than making them.
            return result

        reply = self.client.complete(
            system=SYSTEM,
            content=self._prompt(review_input, result),
            schema=REVIEW_SCHEMA,
            max_tokens=4096,
        )
        self.spend_usd += reply.cost_usd or 0.0
        result.model_identity = self.identity
        result.model_version = reply.model_version
        self._apply(result, review_input, reply.data or {})

        # Everything kept must resolve. The model's citations were filtered
        # above; this is the guard that makes filtering a requirement rather
        # than a courtesy.
        verify_citations(review_input.app, result, repo=self.repo)
        return result

    # -- prompt -----------------------------------------------------------

    def _prompt(self, ri: ReviewInput, result: ReviewResult) -> str:
        payload = {
            "goal": ri.scenario.goal_text,
            "success_condition": ri.scenario.success_condition,
            "necessary_route": result.necessary_route,
            "traversed_route": result.traversed_route,
            "divergence_step": result.divergence_step,
            "sanctioned_frictions": [
                {"screen": sf.screen_ref, "intent": sf.description}
                for sf in ri.scenario.sanctioned_frictions
            ],
            "route_table": ri.route_table,
            "rendered_evidence": _rendered_summary(ri),
            "findings_to_judge": [
                {
                    "finding_id": f.id,
                    "kind": f.kind,
                    "screen": f.screen_ref,
                    "summary": f.summary,
                    "code_reference": f.code_ref,
                    "facts": [
                        {"kind": fact.kind.value, "detail": fact.detail}
                        for fact in f.facts
                    ],
                }
                for f in result.findings
            ],
        }
        retrieved = (ri.retrieved_source or {}).get("retrieved")
        if retrieved:
            payload["retrieved_source"] = retrieved
        else:
            payload["retrieved_source"] = {
                "note": (
                    "No repository was retrieved. The model below is what "
                    "supplied the source, so attribute from routing and the "
                    "render, and do not cite a code reference."
                ),
                "screens": (ri.retrieved_source or {}).get("screens", {}),
            }
        return json.dumps(payload, indent=1, default=str)

    # -- applying the answer ----------------------------------------------

    def _apply(
        self, result: ReviewResult, ri: ReviewInput, data: dict[str, Any]
    ) -> None:
        by_id = {f.id: f for f in result.findings}
        seen: set[str] = set()
        for entry in data.get("judgments") or []:
            if not isinstance(entry, dict):
                continue
            finding = by_id.get(str(entry.get("finding_id") or ""))
            if finding is None or finding.id in seen:
                # The model answered about a finding that does not exist, or
                # answered twice. Neither creates a finding: that is the rule
                # this layer runs under.
                continue
            seen.add(finding.id)

            value = str(entry.get("attributability") or "").strip()
            if value not in {a.value for a in Attributability}:
                continue
            confidence = _clamp(_float(entry.get("confidence"), 0.0))
            reasoning = str(entry.get("reasoning") or "").strip()

            citation = str(entry.get("code_reference") or "").strip()
            if citation and not self._citation_resolves(citation):
                self.rejected_citations.append(citation)
                result.notes.append(
                    f"discarded a code reference that does not resolve: {citation!r}"
                )
                citation = ""
            if citation:
                finding.code_ref = citation
                finding.evidence = {**finding.evidence, "reviewer_source_ref": citation}

            finding.judgments.append(
                Judgment(
                    kind=JudgmentKind.ATTRIBUTABILITY,
                    step_index=0,
                    value=value,
                    confidence=confidence,
                    model_identity=self.identity,
                    model_version=result.model_version,
                    question_id=f"reviewer.attributability.{finding.kind}",
                    provenance=Provenance.REVIEWER,
                    reasoning=reasoning,
                )
            )
            # The finding's headline attribution is replaced only when the model
            # actually reached a view. A model that abstained leaves the rules
            # reviewer's call standing rather than silently downgrading it.
            if value != Attributability.INDETERMINATE.value or confidence >= 0.5:
                finding.attributability = Attributability(value)
                finding.attributability_confidence = confidence

        unreviewed = sorted(set(by_id) - seen)
        if unreviewed:
            result.notes.append(
                f"{len(unreviewed)} finding(s) left with the rules reviewer's "
                "attribution: the model returned no judgment for them"
            )
        if self.rejected_citations:
            result.notes.append(
                f"{len(self.rejected_citations)} citation(s) discarded as "
                "unresolvable (§4.5)"
            )

    def _citation_resolves(self, citation: str) -> bool:
        return self.repo is not None and self.repo.resolve(citation)


def _rendered_summary(ri: ReviewInput) -> list[dict[str, Any]]:
    """The rendered evidence, condensed to what a judgment needs.

    §4.2 makes this input mandatory because source alone will conclude "a clear
    path existed, the agent should have found it" while the render made the path
    near-invisible. So the summary keeps exactly the fields that carry that:
    what was on screen, at what scroll, under what overlay.
    """
    out: list[dict[str, Any]] = []
    for index, evidence in sorted((ri.rendered_by_step or {}).items()):
        out.append(
            {
                "step": index,
                "screen": evidence.get("screen_id"),
                "route": evidence.get("route"),
                "scroll": evidence.get("scroll"),
                "viewport": evidence.get("viewport"),
                "visible_refs": evidence.get("visible_refs"),
                "overlay_ref": evidence.get("overlay_ref"),
                "screenshot_ref": evidence.get("screenshot_ref"),
            }
        )
    return out


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))
