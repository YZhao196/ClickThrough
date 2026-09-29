"""What a probe is not allowed to do. Design §2.3; `SHIP.md` §1.2.

The product points an autonomous agent at somebody's real application and has it
click things. A goal like "check out" or "clean up the workspace" is a sequence
of consequential actions chosen by a model that does not know what is behind
them, and nothing in the design stops one of those actions being a purchase or a
deletion. This module is the stop.

**It is a deny-list, not a proof, and saying otherwise would be the dangerous
part.** It refuses a click whose control reads as destructive. It cannot know
that a control labelled "Continue" deletes an account, and it will not claim to.
What it does is make the *obvious* irreversible action impossible to take by
accident, and make a run that was stopped say so plainly rather than quietly
having done something.

Three independent defences, weakest to strongest:

1. **The probe's own account** — the description it gave of what it thought it
   was clicking. Cheap, and only as good as the model's honesty.
2. **What is actually under the point** — read from the live page *before* the
   click, by the same hit test the evidence uses. This is the real one: it reads
   the control that would be clicked, not the control the model believed in.
3. **Dry run** — nothing is clicked at all. The traversal is recorded as intent.
   The only mode that is safe on an application with real consequences, and the
   one to use the first time anybody points this at production.

A refusal is not an application failure and not an agent error. It is the
harness declining to act, and the analyzer is told so, because counting it as a
dead end would report our own guard as the interface failing to communicate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

# Labels whose control is treated as consequential. Matched case-insensitively
# as substrings, because the alternative — an exact list — misses "Delete this
# workspace" and "Permanently remove".
#
# **Deliberately narrower than it first was.** The first version also refused
# "reset", "cancel" and "disable", and the browser substrate's own test caught
# what that did: `dead_end_form`'s route forward is "Send reset link", so the
# guard refused the one action the goal required. Those three words are on
# ordinary, harmless controls — "Cancel" closes a dialog, "Reset password" asks
# for an email, "Disable notifications" is a setting — and a guard that blocks
# the goal's own path is worse than one that misses a borderline case, because
# it silently changes what the run measured and nothing says so. Words belong
# here only when they are destructive on their own; anything softer is a
# per-application decision, which is what `--deny` is for.
DEFAULT_DENY: tuple[str, ...] = (
    "delete",
    "remove",
    "destroy",
    "erase",
    "wipe",
    "revoke",
    "deactivate",
    "close account",
    "delete account",
    # Bare "cancel" is a dialog's dismiss button and belongs nowhere near this
    # list; the phrases it appears in are the consequential ones.
    "cancel plan",
    "cancel subscription",
    "cancel membership",
    "cancel account",
    "unsubscribe",
    "terminate",
    "pay",
    "purchase",
    "buy",
    "checkout",
    "confirm payment",
    "transfer",
    "send money",
    "withdraw",
    "publish",
    "deploy",
    "discard",
    "clear all",
    # Submitting a form creates state on somebody else's system — a ticket, a
    # message, a request — and it is the one thing a folder-and-goal run can do
    # that is neither reversible from here nor visible to the person afterwards.
    # Found by aiming a run at a live support page: nothing above covered "Send
    # message" or "Submit a ticket", so the guard would have let an agent file a
    # real ticket on a production site. Phrases rather than bare words, for the
    # reason above — "Send reset link" is a goal's own path, and the bare "send"
    # would refuse it. A goal that genuinely ends in a submission says so with
    # `--allow`, which is the point of having the two lists.
    "send message",
    "send a note",
    "send feedback",
    "send enquiry",
    "submit ticket",
    "submit a ticket",
    "create ticket",
    "submit request",
    "submit application",
    "submit form",
    "post comment",
)


@dataclass(frozen=True)
class Verdict:
    """Whether an action may be taken, and on whose authority."""

    allowed: bool
    reason: str = ""
    matched: str = ""

    @property
    def refused(self) -> bool:
        return not self.allowed


@dataclass(frozen=True)
class SafetyPolicy:
    """What this run may and may not do."""

    deny: tuple[str, ...] = DEFAULT_DENY
    allow: tuple[str, ...] = ()
    dry_run: bool = False

    @classmethod
    def build(
        cls,
        *,
        deny: Iterable[str] | None = None,
        allow: Iterable[str] | None = None,
        dry_run: bool = False,
        replace: bool = False,
    ) -> "SafetyPolicy":
        """A policy from what the operator asked for.

        ``deny`` adds to the default list; ``replace=True`` swaps it out, for
        somebody whose application legitimately says "delete" everywhere and who
        would rather name the few things that matter than fight the defaults.
        """
        extra = tuple(d.strip().lower() for d in (deny or ()) if d and d.strip())
        base = extra if replace else DEFAULT_DENY + tuple(
            d for d in extra if d not in DEFAULT_DENY
        )
        return cls(
            deny=base,
            allow=tuple(a.strip().lower() for a in (allow or ()) if a and a.strip()),
            dry_run=dry_run,
        )

    def verdict(self, *labels: str | None) -> Verdict:
        """Judge an action by every label available for it.

        More than one is passed because the two sources disagree in useful ways:
        the model may describe a click as "continue" while the control under the
        point says "Delete workspace". Any label that reads as destructive is
        enough to refuse — the guard is not trying to decide which source to
        believe, only whether anything about this action is alarming.
        """
        if self.dry_run:
            return Verdict(False, "dry run: nothing is clicked", "")

        joined = " ".join(label for label in labels if label).strip().lower()
        if not joined:
            # Nothing to judge. An unnamed control is not evidence of safety,
            # but refusing every one would make the unlabelled-control defect —
            # a defect this product exists to find — impossible to observe.
            # Recorded, not refused; the reviewer reads the render either way.
            return Verdict(True, "no label to judge", "")

        for allowed in self.allow:
            if allowed and allowed in joined:
                return Verdict(True, f"explicitly allowed ({allowed!r})", allowed)
        for denied in self.deny:
            if denied and denied in joined:
                return Verdict(
                    False,
                    f"the control reads as consequential ({denied!r})",
                    denied,
                )
        return Verdict(True, "", "")

    def describe(self) -> str:
        if self.dry_run:
            return "dry run — every action is recorded and none is taken"
        return (
            f"{len(self.deny)} label(s) refused, "
            f"{len(self.allow)} explicitly allowed"
        )


def combine_labels(*sources: Sequence[str] | str | None) -> list[str]:
    """Every non-empty label from the sources, for a single verdict."""
    out: list[str] = []
    for source in sources:
        if not source:
            continue
        if isinstance(source, str):
            out.append(source)
        else:
            out.extend(part for part in source if part)
    return out
