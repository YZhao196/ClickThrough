"""A trained classifier behind the same seam. Design §6.4.

Jev is the cold-start engine, not the destination. Independent evidence
indicates that once a tenant has on the order of 1,000 labelled decisions, a
small trained classifier is hard to beat on both accuracy and cost. This module
exists so that claim is testable rather than aspirational: it implements the
same ``Judge`` protocol with no Jev-specific concepts, and the pipeline cannot
tell the difference.

It is a multinomial naive Bayes over token counts, in about a hundred lines of
stdlib. That is the point — the destination is not a large model.

Training data comes from the review UI (§7): every confirmation and dismissal
is a label. Features come from the same state text Jev is given, so the two
engines are answering from identical evidence and their agreement is
meaningful.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .base import (
    JudgeAnswer,
    JudgeRequest,
    JudgeResponse,
    QuestionKind,
    QuestionSpec,
)
from .taxonomy import ABSTAIN

IDENTITY = "trained-nb"
VERSION = "0.1.0"
CALIBRATION_PROFILE = "trained-nb-default"

# Below this many labelled examples for a question, the classifier abstains
# rather than guessing. It is a floor on evidence, not on confidence.
MIN_EXAMPLES = 20

_TOKEN = re.compile(r"[a-z0-9_]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


@dataclass
class TrainedJudge:
    """Naive Bayes over state text, one model per question id."""

    identity: str = IDENTITY
    version: str = VERSION
    # question_id -> value -> token counts
    counts: dict[str, dict[str, Counter]] = field(default_factory=dict)
    totals: dict[str, dict[str, int]] = field(default_factory=dict)
    priors: dict[str, dict[str, int]] = field(default_factory=dict)
    examples: dict[str, int] = field(default_factory=dict)
    vocabulary: set[str] = field(default_factory=set)
    trained_on: int = 0

    def profile_id(self) -> str:
        return CALIBRATION_PROFILE

    # -- training ---------------------------------------------------------

    def train(self, samples: list[tuple[str, str, str, str]]) -> None:
        """samples: (question_id, state_text, value, provenance).

        Only human labels should be passed here. A classifier trained on a
        model's own opinions learns to reproduce them, which is why the
        provenance is carried and checked.
        """
        for question_id, state, value, provenance in samples:
            if provenance != "human":
                raise ValueError(
                    "the trained judge trains on human labels only. Training on a "
                    "model's outputs teaches it to reproduce that model, not to be "
                    "right (design §6.4, §7)."
                )
            tokens = _tokens(state)
            self.vocabulary.update(tokens)
            self.counts.setdefault(question_id, {}).setdefault(value, Counter())
            self.counts[question_id][value].update(tokens)
            self.totals.setdefault(question_id, {})
            self.totals[question_id][value] = self.totals[question_id].get(value, 0) + len(tokens)
            self.priors.setdefault(question_id, {})
            self.priors[question_id][value] = self.priors[question_id].get(value, 0) + 1
            self.examples[question_id] = self.examples.get(question_id, 0) + 1
            self.trained_on += 1

    # -- answering --------------------------------------------------------

    def answer(self, request: JudgeRequest) -> JudgeResponse:
        answers = []
        for spec in request.questions:
            answers.append(self._answer_one(spec, request.state_text))
        return JudgeResponse(
            state_id=request.state_id,
            answers=answers,
            model_identity=self.identity,
            model_version=self.version,
        )

    def _answer_one(self, spec: QuestionSpec, state: str) -> JudgeAnswer:
        n = self.examples.get(spec.id, 0)
        if n < MIN_EXAMPLES:
            return JudgeAnswer(
                spec.id, ABSTAIN, 0.5,
                f"only {n} labelled example(s) for {spec.id}; the classifier abstains "
                f"below {MIN_EXAMPLES} rather than guessing.",
            )

        allowed = {o.value for o in spec.options()}
        vocab_size = max(len(self.vocabulary), 2)
        tokens = _tokens(state)
        total_prior = sum(self.priors[spec.id].values())

        best_value, best_log = None, float("-inf")
        log_probs: dict[str, float] = {}
        for value in self.priors[spec.id]:
            if value not in allowed:
                continue
            log_prob = math.log(self.priors[spec.id][value] / total_prior)
            token_total = self.totals[spec.id][value]
            counter = self.counts[spec.id][value]
            for token in tokens:
                seen = counter.get(token, 0)
                log_prob += math.log((seen + 1) / (token_total + vocab_size))
            log_probs[value] = log_prob
            if log_prob > best_log:
                best_value, best_log = value, log_prob

        if best_value is None:
            return JudgeAnswer(
                spec.id, ABSTAIN, 0.5,
                "no trained class for this question matches the supplied options",
            )

        # Normalise in log space for a probability. Note this is the classifier's
        # own confidence, which the calibration layer still has to correct: a
        # naive-Bayes posterior is not a calibrated probability.
        top = sorted(log_probs.values(), reverse=True)
        if len(top) > 1:
            denom = top[0] + math.log1p(math.exp(top[1] - top[0])) if top[0] > top[1] else top[0]
            confidence = 1.0 / (1.0 + math.exp(top[1] - top[0]))
        else:
            confidence = 1.0
        return JudgeAnswer(
            spec.id, best_value, min(max(confidence, 0.0), 1.0),
            f"naive Bayes over {n} labelled examples",
        )

    # -- persistence ------------------------------------------------------

    def save(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(
                {
                    "identity": self.identity,
                    "version": self.version,
                    "trained_on": self.trained_on,
                    "examples": self.examples,
                    "vocabulary": sorted(self.vocabulary),
                    "counts": {
                        qid: {v: dict(c) for v, c in by_value.items()}
                        for qid, by_value in self.counts.items()
                    },
                    "totals": self.totals,
                    "priors": self.priors,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: str | Path) -> "TrainedJudge":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        judge = cls(identity=raw["identity"], version=raw["version"])
        judge.trained_on = raw["trained_on"]
        judge.examples = raw["examples"]
        judge.vocabulary = set(raw["vocabulary"])
        judge.counts = {
            qid: {v: Counter(c) for v, c in by_value.items()}
            for qid, by_value in raw["counts"].items()
        }
        judge.totals = raw["totals"]
        judge.priors = raw["priors"]
        return judge
