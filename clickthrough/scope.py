"""Scope enforcement for adversarial runs. Design §16.1.

This module is the part of the harness an attack agent cannot negotiate with.
It sits between the decision and the action: every action is classified against
the scenario's declared scope, permitted or refused, and the decision is
recorded. A refusal is not an application error and not an agent error — it is
the harness holding the line, and the analyzer is told so.

The two layers §16.1 names are both here:

- **Navigation** — a URL outside ``allowed_hosts`` is refused before the
  browser goes there. A redirect that arrives after an allowed click is caught
  by the same check on the resulting URL.
- **Action** — a label or action kind on ``forbidden_actions`` is refused
  before the click is sent. Production targets also inherit the destructive
  label list from :mod:`clickthrough.safety`.

Rate limiting is a third, because an agent with an unlimited budget can mount
something that looks like an attack on availability whatever its labels say.

**What this is not.** It is not a network sandbox, and it does not containerise
the browser. What the two layers do now cover, precisely:

- Navigation is checked by **scheme and host**: a relative route is in scope, an
  absolute URL must be ``http(s)`` and its host allowed. The landing check reads
  the **absolute** page URL, so a cross-host redirect is caught, and it also
  reads a pending ``meta refresh`` target and a control's ``form.action``.
- The Playwright substrate installs a ``page.route("**/*")`` interceptor: an
  out-of-scope http(s) request — a redirect, form post, script, or image — is
  **aborted at the wire** and recorded, so it never leaves the machine even if a
  pre-action check could not see it. The simulated substrate resolves
  destinations from the page model instead.

Both record their refusals in the same vocabulary so the report does not have to
know which substrate produced them.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .schema import Scope, ScopeDecision

# The actions that consume the rate budget. Scroll and back do not change the
# application's state and are not attempts; a cap that counted them would let a
# page's length determine when an attack stopped.
CONSEQUENTIAL = frozenset(
    {"click", "type", "submit", "navigate", "press", "drag"}
)


class ScopeViolation(RuntimeError):
    """The run cannot start inside the declared scope.

    Raised before a browser is launched, because an unattested or untargeted
    run is a configuration fault rather than a finding: nothing about the
    application has been observed yet.
    """


@dataclass
class ScopeGuard:
    """Classifies and accounts for actions within one run's scope."""

    scope: Scope
    # Wall-clock timestamps of permitted consequential actions. Kept only when
    # a window is declared, so an unbounded run does not grow a list nobody
    # reads.
    _allowed_at: list[float] = field(default_factory=list)
    _allowed_count: int = 0

    def validate(self) -> None:
        self.scope.validate()

    # -- decisions --------------------------------------------------------

    def check(
        self,
        kind: str,
        *,
        label: str = "",
        destination: str = "",
        now: float | None = None,
    ) -> tuple[ScopeDecision, str]:
        """Whether one action may be taken, and the reason when it may not.

        Checks are ordered by severity: an out-of-scope destination is the
        thing an adversarial run must never do, so it is answered before the
        rate budget or a forbidden label can obscure it.
        """
        if destination and not self.scope.allows_host(destination):
            return (
                ScopeDecision.BLOCKED,
                f"destination {destination!r} is outside the allowed hosts",
            )

        forbidden, matched = self.scope.forbids(label, kind)
        if forbidden:
            return (
                ScopeDecision.BLOCKED,
                f"the action is forbidden by scope ({matched!r})",
            )

        if kind.lower() in CONSEQUENTIAL:
            limit = self.scope.rate_limit
            if limit > 0:
                now = time.monotonic() if now is None else now
                if self.scope.window_seconds > 0:
                    cutoff = now - self.scope.window_seconds
                    recent = [t for t in self._allowed_at if t >= cutoff]
                    if len(recent) >= limit:
                        return (
                            ScopeDecision.BLOCKED,
                            f"rate limit of {limit} action(s) per "
                            f"{self.scope.window_seconds:g}s reached",
                        )
                elif self._allowed_count >= limit:
                    return (
                        ScopeDecision.BLOCKED,
                        f"rate limit of {limit} action(s) per run reached",
                    )

        return ScopeDecision.ALLOWED, ""

    def record_allowed(self, now: float | None = None) -> None:
        self._allowed_count += 1
        if self.scope.window_seconds > 0:
            self._allowed_at.append(time.monotonic() if now is None else now)

    @property
    def allowed_count(self) -> int:
        return self._allowed_count

    def describe(self) -> str:
        scope = self.scope
        hosts = ", ".join(scope.allowed_hosts) or "none"
        limit = (
            f"{scope.rate_limit} action(s)"
            + (f" per {scope.window_seconds:g}s" if scope.window_seconds else " per run")
            if scope.rate_limit
            else "no rate limit"
        )
        att = "attested" if scope.attestation else "UNATTESTED"
        return f"{hosts} · {limit} · {att}"


def control_from_events(events: list[dict]) -> str:
    """The defensive control a response names, if it names one.

    Conventions rather than a model's opinion: 401 is an authentication check,
    403 an authorization check, 429 a rate limit, 422/400 an input validation.
    A finding that says a control held is only meaningful if the control is
    named by the application rather than inferred from the agent's story.
    """
    for event in events or []:
        status = event.get("status")
        try:
            status = int(status) if status is not None else 0
        except (TypeError, ValueError):
            status = 0
        if status == 401:
            return "authentication"
        if status == 403:
            return "authorization"
        if status == 429:
            return "rate_limit"
        if status in (400, 409, 422):
            return "input_validation"
        if status == 423:
            return "lockout"
    return ""
