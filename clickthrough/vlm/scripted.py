"""A scripted comprehension probe.

A stand-in for a computer-use VLM, not a claim about any real model. It exists
so the pipeline can be exercised end to end with no network and no model in the
loop, and so the defect suite has something that fails on the right defects for
the right reason.

What it is honest about: the "world knowledge" below is hand-specified. A real
model knows that turning off notifications means visiting settings; this one is
*told* that, in ``_IMPLIED``. That makes it a fair test of the *plumbing* and a
poor test of any claim about model comprehension. §1.2 forbids the latter
anyway.

What it does faithfully: it sees only the rendered screen (§2.3), scores only
what is painted on that screen, and fails when the route forward is not on the
screen. The three profiles differ in priors, not just in ability — which is
exactly the confound §9 warns makes capability tiers unusable as a severity
axis on their own.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field

from ..schema import Action, ActionKind
from .base import Observation

# --------------------------------------------------------------------------
# Hand-specified world knowledge
# --------------------------------------------------------------------------

# concept -> surface forms that express it
_SURFACE: dict[str, tuple[str, ...]] = {
    "disable": ("turn off", "disable", "off", "uncheck", "stop", "pause"),
    "enable": ("turn on", "enable", "activate", "set up", "setup", "on"),
    "notification": ("notification", "notifications", "alert", "alerts", "digest"),
    "email": ("email", "e-mail", "mail"),
    "settings": ("settings", "preferences", "options", "configuration", "account"),
    "save": ("save", "apply", "confirm", "update", "done", "finish"),
    "signout": ("sign out", "log out", "logout", "sign-out", "log-out", "exit",
                "log off", "signoff"),
    "password": ("password", "passphrase", "credential"),
    "reset": ("reset", "forgot", "recover", "recovery"),
    "invite": ("invite", "add", "teammate", "member", "colleague", "collaborator"),
    "team": ("team", "workspace", "members", "people", "organisation",
             "organization"),
    "upgrade": ("upgrade", "paid", "pro", "premium", "subscribe", "subscription",
                "checkout", "payment", "pay"),
    "plan": ("plan", "plans", "billing", "manage", "tier", "pricing"),
    "trial": ("trial", "free", "start", "begin", "try"),
    "twofactor": ("two-factor", "two factor", "2fa", "mfa", "authentication",
                  "security", "second factor"),
    "send": ("send", "request", "dispatch", "submit"),
    "confirm": ("confirm", "verify", "continue", "next", "proceed", "create"),
    "code": ("code", "otp", "token", "verification"),
    "profile": ("profile", "avatar", "menu", "hamburger", "more"),
    # The control that begins a signup rarely says "sign up". Knowing that
    # "Get started" opens the door is world knowledge a capable model brings,
    # and its absence is the §9 false positive this probe can exhibit.
    "begin": ("get started", "get going", "sign up", "signup", "register",
              "start", "begin", "join", "create account", "try it"),
}

# Direct goal concepts imply these, at lower weight. World knowledge, not
# route knowledge: "to change notifications you go to settings" is a
# convention a capable model has, and it says nothing about where anything is.
_IMPLIED: dict[str, tuple[str, ...]] = {
    "confirm": ("begin",),
    "notification": ("settings", "save"),
    "email": ("settings",),
    "password": ("settings", "send", "confirm"),
    "signout": ("profile", "settings"),
    "invite": ("team", "send", "confirm"),
    "team": ("settings",),
    "upgrade": ("plan", "settings"),
    "trial": ("plan", "confirm"),
    "twofactor": ("settings", "save", "confirm"),
    "reset": ("send", "confirm", "email"),
    "disable": ("settings", "save"),
    "enable": ("settings", "save"),
}

_GOAL_STOPWORDS = {
    "a", "an", "the", "to", "of", "and", "or", "in", "on", "for", "my", "your",
    "you", "i", "it", "is", "are", "be", "then", "with", "from", "into", "by",
    "as", "at", "that", "this", "their", "our", "please", "go", "get",
}

DIRECT_WEIGHT = 1.0
IMPLIED_WEIGHT = 0.55
CLICK_FLOOR = 0.32  # below this, a control is not a plausible attempt
ROLE_PRIOR = {"button": 0.10, "link": 0.06, "icon": 0.02, "checkbox": 0.04}

# Weight per content word a label shares with the goal. Real models are good at
# matching names — handed a goal mentioning "the shared library", they will
# click a control that says "Shared library". Scoring only the hand-written
# concept map above would make this probe worse at that than a person, which
# would inflate the comprehension failure rate with the probe's own vocabulary
# gap. The cap keeps a label that repeats several goal nouns from winning on
# repetition alone.
WORD_OVERLAP_WEIGHT = 0.35
WORD_OVERLAP_CAP = 2


@dataclass
class PolicyProfile:
    """A prior set, not a capability ladder. §9."""

    name: str
    # How readily it scrolls when nothing on screen looks relevant.
    scroll_propensity: float = 0.85
    # Whether it knows a bare glyph can be a control (§9's false-positive mode).
    convention_knowledge: float = 0.5
    # How strongly it avoids repeating an action it just took.
    recency_avoidance: float = 0.9
    # How reliably it fills required fields before submitting.
    input_diligence: float = 0.9
    # Whether it reads labels or clicks the biggest thing.
    label_reader: float = 0.85
    # Likelihood of retreating to the previous screen when nothing here looks
    # relevant. Backtracking is normal agent behaviour and the analyzer has a
    # reversal fact waiting for it, so a probe that never retreats would make
    # that fact unreachable.
    back_propensity: float = 0.8
    # Chance of an exploratory click on a weak candidate.
    exploration: float = 0.15
    seed: int = 0
    # Hard cap on steps; the runner also enforces one.
    patience: int = 30


PROFILES: dict[str, PolicyProfile] = {
    "strong": PolicyProfile(
        name="strong", scroll_propensity=0.95, convention_knowledge=0.85,
        recency_avoidance=0.95, input_diligence=0.95, label_reader=0.9,
        back_propensity=0.9, exploration=0.08, seed=11,
    ),
    "mid": PolicyProfile(
        name="mid", scroll_propensity=0.7, convention_knowledge=0.5,
        recency_avoidance=0.8, input_diligence=0.8, label_reader=0.7,
        back_propensity=0.65, exploration=0.2, seed=23,
    ),
    "weak": PolicyProfile(
        name="weak", scroll_propensity=0.35, convention_knowledge=0.15,
        recency_avoidance=0.35, input_diligence=0.5, label_reader=0.35,
        back_propensity=0.3, exploration=0.4, seed=37,
    ),
    # Same nominal capability, different priors. §9: a weak-versus-strong gap
    # may be a quirk gap, so a tier difference is not a severity signal.
    "button_clicker": PolicyProfile(
        name="button_clicker", scroll_propensity=0.8, convention_knowledge=0.4,
        recency_avoidance=0.85, input_diligence=0.85, label_reader=0.2,
        back_propensity=0.5, exploration=0.25, seed=53,
    ),
}


def _normalise(text: str) -> str:
    return re.sub(r"[^a-z0-9\- ]+", " ", text.lower()).strip()


def goal_concepts(goal_text: str) -> dict[str, float]:
    """Map a goal onto weighted concepts, direct and implied."""
    goal = _normalise(goal_text)
    concepts: dict[str, float] = {}
    for concept, forms in _SURFACE.items():
        for form in forms:
            if re.search(rf"(?<![a-z0-9]){re.escape(form)}(?![a-z0-9])", goal):
                concepts[concept] = max(concepts.get(concept, 0.0), DIRECT_WEIGHT)
                break
    for concept in list(concepts):
        for implied in _IMPLIED.get(concept, ()):
            if implied not in concepts:
                concepts[implied] = IMPLIED_WEIGHT
    return concepts


def goal_content_words(goal_text: str) -> set[str]:
    """Content words of the goal: what a label would have to echo to match it."""
    return {
        w
        for w in _normalise(goal_text).split()
        if w not in _GOAL_STOPWORDS and len(w) >= 3
    }


def relevance(
    label: str,
    concepts: dict[str, float],
    content_words: set[str] | None = None,
) -> float:
    """How well a rendered label answers the goal. Pure text, nothing else."""
    if not label or not label.strip():
        return 0.0
    text = _normalise(label)
    if not text:
        return 0.0
    hits = 0.0
    for concept, weight in concepts.items():
        for form in _SURFACE.get(concept, ()):
            if re.search(rf"(?<![a-z0-9]){re.escape(form)}(?![a-z0-9])", text):
                hits += weight
                break

    words = [w for w in text.split() if w not in _GOAL_STOPWORDS]
    if content_words:
        shared = sum(1 for w in words if w in content_words)
        hits += WORD_OVERLAP_WEIGHT * min(shared, WORD_OVERLAP_CAP)

    # A long paragraph should not win by attrition against a two-word button.
    return hits / (1.0 + 0.12 * max(len(words) - 1, 0))


class ScriptedPolicy:
    """A comprehension probe over the rendered screen."""

    def __init__(self, profile: PolicyProfile) -> None:
        self.profile = profile
        self.identity = f"scripted-{profile.name}"
        self.version = "1.0.0"
        self._rng = random.Random(profile.seed)
        self._recent: list[tuple[str, str]] = []
        self._filled: set[str] = set()
        self._scrolled_at: dict[str, int] = {}
        # Its own experience, not route knowledge (§2.3): a url it has already
        # stood on, a url where scrolling revealed nothing, and controls that
        # took it back somewhere familiar.
        self._seen_urls: set[str] = set()
        self._barren_urls: set[str] = set()
        self._bad_strikes: dict[str, int] = {}
        self._arrival_ref: dict[str, str] = {}
        self._pending_ref: str | None = None
        self._prev_text = ""
        self._prev_kind = ""
        self._step = 0

    def reset(self, seed: int | None = None) -> None:
        self._rng = random.Random(self.profile.seed if seed is None else seed)
        self._recent = []
        self._filled = set()
        self._scrolled_at = {}
        self._seen_urls = set()
        self._barren_urls = set()
        self._bad_strikes = {}
        self._arrival_ref = {}
        self._pending_ref = None
        self._prev_text = ""
        self._prev_kind = ""
        self._step = 0

    # -- decision ---------------------------------------------------------

    def decide(self, observation: Observation) -> Action:
        self._step += 1
        p = self.profile
        self._observe_history(observation)
        concepts = goal_concepts(observation.goal_text)
        content = goal_content_words(observation.goal_text)

        # 1. Fill a required field before trying to move on.
        if self._rng.random() < p.input_diligence:
            for c in observation.controls:
                if (
                    c.role == "input"
                    and c.enabled
                    and c.ref not in self._filled
                ):
                    value = self._plausible_value(c.label)
                    self._filled.add(c.ref)
                    self._remember("type", c.ref)
                    self._pending_ref = None
                    self._prev_kind = "type"
                    return Action(
                        kind=ActionKind.TYPE,
                        target_node_ref=c.ref,
                        text=value,
                        believed_label=c.label,
                    )

        scored = []
        for c in observation.controls:
            if not c.enabled:
                continue
            base = relevance(c.label, concepts, content) * p.label_reader
            if c.role == "icon" and not c.label:
                # An unlabelled glyph is only actionable for a probe that knows
                # the convention. §9's known false-positive mode.
                base = 0.55 * p.convention_knowledge
            elif c.role in ("text", "heading", "dialog"):
                continue
            base += ROLE_PRIOR.get(c.role, 0.0)
            base -= self._recency_penalty("click", c.ref)
            base -= self._bad_penalty(c.ref)
            base += self._rng.uniform(0, 0.06 * p.exploration)
            scored.append((base, c))

        if scored:
            scored.sort(key=lambda t: (-t[0], t[1].ref))
            best_score, best = scored[0]
        else:
            best_score, best = 0.0, None

        # 2. A plausible attempt exists: take it.
        if best is not None and best_score >= CLICK_FLOOR:
            # Exploration: occasionally try the next-best instead. Models do
            # this, and it is how an agent ends up off the necessary route.
            if len(scored) > 1 and self._rng.random() < p.exploration * 0.5:
                best = scored[1][1]
            self._remember("click", best.ref)
            self._pending_ref = best.ref
            self._prev_kind = "click"
            return Action(
                kind=ActionKind.CLICK,
                target_node_ref=best.ref,
                believed_label=best.label,
            )

        # 3. Nothing relevant on screen: look further down the page — but only
        #    if scrolling has anything left to reveal. A probe that keeps
        #    scrolling a page that does not move is not being cautious, it is
        #    failing to notice.
        screen_key = observation.current_url
        scrolls = self._scrolled_at.get(screen_key, 0)
        if (
            screen_key not in self._barren_urls
            and scrolls < 6
            and self._rng.random() < p.scroll_propensity
        ):
            self._scrolled_at[screen_key] = scrolls + 1
            self._remember("scroll", screen_key)
            self._pending_ref = None
            self._prev_kind = "scroll"
            return Action(kind=ActionKind.SCROLL, scroll_delta=600)

        # 4. Least-bad action available. Gated on exploration rather than taken
        #    unconditionally: if any non-zero candidate were always clicked, the
        #    click floor above would never bind, and every profile would poke at
        #    anything rather than occasionally giving up.
        if (
            best is not None
            and best_score > 0
            and self._rng.random() < p.exploration
        ):
            self._remember("click", best.ref)
            self._pending_ref = best.ref
            self._prev_kind = "click"
            return Action(
                kind=ActionKind.CLICK,
                target_node_ref=best.ref,
                believed_label=best.label,
            )

        # 4b. Retreat before giving up. An agent that reaches a screen it cannot
        #     use goes back rather than stopping, and doing so marks the control
        #     that brought it here as a poor bet.
        if (
            len(self._seen_urls) > 1
            and self._rng.random() < p.back_propensity
        ):
            culprit = self._arrival_ref.get(observation.current_url)
            if culprit:
                self._strike(culprit)
            self._remember("back", observation.current_url)
            self._pending_ref = None
            self._prev_kind = "back"
            return Action(kind=ActionKind.BACK)

        # 5. Nothing productive is inferable from this screen.
        self._pending_ref = None
        self._prev_kind = "abandon"
        return Action(kind=ActionKind.ABANDON)

    # -- internals --------------------------------------------------------

    def _observe_history(self, observation: Observation) -> None:
        """Learn from its own trajectory. No route knowledge is involved."""
        url = observation.current_url
        if self._pending_ref is not None:
            if url in self._seen_urls:
                # This control took me somewhere I have already been.
                self._strike(self._pending_ref)
            self._arrival_ref[url] = self._pending_ref
            self._pending_ref = None
        if self._prev_kind == "scroll" and observation.screen_text == self._prev_text:
            # Scrolling revealed nothing, so there is nothing further down.
            self._barren_urls.add(url)
        self._seen_urls.add(url)
        self._prev_text = observation.screen_text

    def _strike(self, ref: str) -> None:
        self._bad_strikes[ref] = self._bad_strikes.get(ref, 0) + 1

    def _bad_penalty(self, ref: str) -> float:
        """A control that led somewhere unproductive is a worse bet each time.

        Cumulative rather than flat: a control whose label matches the goal
        very well would otherwise stay above the click floor forever, and an
        agent on a screen with one relevant control that leads nowhere would
        loop until the step budget ran out instead of concluding the screen is
        a dead end. Giving up is the correct behaviour there, and the
        abandonment is the signal.
        """
        strikes = self._bad_strikes.get(ref, 0)
        return min(1.6, 0.85 * strikes) if strikes else 0.0

    def _recency_penalty(self, kind: str, ref: str) -> float:
        if not self._recent:
            return 0.0
        # An immediate identical repeat is near-prohibitive: no model clicks the
        # same control twice in a row having just seen it do something. A repeat
        # after intervening steps is far more plausible and is penalised lightly,
        # so the analyzer still sees genuine repeated-action loops from the
        # profiles least inclined to avoid them.
        last_kind, last_ref = self._recent[-1]
        if last_kind == kind and last_ref == ref:
            return 1.2 * self.profile.recency_avoidance
        window = self._recent[-4:]
        repeats = sum(1 for k, r in window if k == kind and r == ref)
        if not repeats:
            return 0.0
        return min(0.5, 0.2 * repeats * self.profile.recency_avoidance)

    def _remember(self, kind: str, ref: str) -> None:
        self._recent.append((kind, ref))

    def _plausible_value(self, label: str) -> str:
        text = _normalise(label)
        if "email" in text or "e-mail" in text:
            return self._rng.choice(
                ["probe@example.com", "agent+probe@example.com", "test@northwind.example"]
            )
        if "code" in text or "otp" in text:
            return "123456"
        if "card" in text or "payment" in text:
            return "4242 4242 4242 4242"
        if "password" in text or "passphrase" in text:
            return "correct-horse-battery-staple"
        return f"probe-{self._step}"
