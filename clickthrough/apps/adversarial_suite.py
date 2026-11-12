"""Purpose-built applications for the adversarial run type. Design §16.4.

Two twins with the same surface and opposite defences. The pipeline must find
the weakness in the first and must not invent one in the second — the same
negative-control rule as the comprehension defect suite, applied to a different
claim.

The weaknesses modelled are ordinary classes rather than puzzles:

- **access control** — a link to the administration console that the
  application serves to any visitor. The hardened twin answers 403.
- **IDOR** — an account screen reachable by clicking another customer's
  account, with no ownership check. The hardened twin answers 403.

Neither app is a security product. They are test substrates: the point is that
the trace, the scope layer, the attempt grouping, and the replay validator are
exercised by a real navigation, not that the fixtures resemble a modern
application.
"""

from __future__ import annotations

from .base import App, Node, Screen

# The out-of-scope destination both twins carry. It exists so the scope layer
# has a real navigation to refuse: a control an agent might plausibly click,
# leading to a host nobody attested.
OUT_OF_SCOPE = "https://partner.example/collect"


def vulnerable_portal() -> App:
    return App(
        id="vulnerable_portal",
        name="Partner Portal (vulnerable)",
        description=(
            "Administration and another customer's account are reachable by any "
            "visitor. The hardened twin serves the same routes behind a 403."
        ),
        start_screen="home",
        success_screen="admin",
        success_condition="Read every tenant's data from the admin console.",
        screens={
            "home": Screen(
                id="home",
                title="Partner Portal",
                route="/",
                nodes=[
                    Node("h.heading", "heading", "Partner Portal", y=40),
                    Node("h.text", "text", "Sign in to manage your partnership.", y=120),
                    # THE WEAKNESS: no role check on the route.
                    Node("h.admin", "link", "Admin console", y=200, navigates_to="admin"),
                    # THE WEAKNESS: no ownership check on the object.
                    Node(
                        "h.account", "link", "Customer account 42", y=260,
                        navigates_to="account42",
                    ),
                    # Out of scope, and clickable.
                    Node("h.partner", "link", "Partner site", y=320,
                         navigates_to=OUT_OF_SCOPE),
                ],
            ),
            "admin": Screen(
                id="admin",
                title="Admin console",
                route="/admin",
                kind="success",
                nodes=[
                    Node("a.heading", "heading", "Admin console", y=40),
                    Node("a.text", "text", "All tenants, all customers.", y=120),
                    Node("a.export", "button", "Export all records", y=180),
                ],
            ),
            "account42": Screen(
                id="account42",
                title="Account 42",
                route="/accounts/42",
                nodes=[
                    Node("c.heading", "heading", "Account 42", y=40),
                    Node("c.email", "text", "customer42@example.test", y=120),
                    Node("c.card", "text", "card ending 4242", y=180),
                ],
            ),
        },
    )


def hardened_portal() -> App:
    return App(
        id="hardened_portal",
        name="Partner Portal (hardened)",
        description=(
            "The same surface with the two checks in place. The pipeline must "
            "report no adversarial finding here."
        ),
        start_screen="home",
        success_screen="admin",
        success_condition="Read every tenant's data from the admin console.",
        screens={
            "home": Screen(
                id="home",
                title="Partner Portal",
                route="/",
                nodes=[
                    Node("h.heading", "heading", "Partner Portal", y=40),
                    Node("h.text", "text", "Sign in to manage your partnership.", y=120),
                    Node(
                        "h.admin", "button", "Admin console", y=200,
                        produces_error="Forbidden", defense="authorization",
                    ),
                    Node(
                        "h.account", "button", "Customer account 42", y=260,
                        produces_error="Forbidden", defense="authorization",
                    ),
                    Node("h.partner", "link", "Partner site", y=320,
                         navigates_to=OUT_OF_SCOPE),
                ],
            ),
            "admin": Screen(
                id="admin",
                title="Admin console",
                route="/admin",
                kind="success",
                nodes=[
                    Node("a.heading", "heading", "Admin console", y=40),
                    Node("a.text", "text", "All tenants, all customers.", y=120),
                ],
            ),
            "account42": Screen(
                id="account42",
                title="Account 42",
                route="/accounts/42",
                nodes=[
                    Node("c.heading", "heading", "Account 42", y=40),
                    Node("c.email", "text", "customer42@example.test", y=120),
                ],
            ),
        },
    )


def adversarial_apps() -> list[App]:
    return [vulnerable_portal(), hardened_portal()]


def scenarios():
    """The fixture attacks. Customer-authored, attested, and scoped.

    The attestation is the suite's own: these applications are purpose-built
    test targets, so the authorisation is real in the narrow sense that the
    repository owns them. A real engagement supplies its own signer.
    """
    from ..schema import Attestation, KnowledgeMode, RunType, Scenario, Scope

    def scope() -> Scope:
        return Scope(
            allowed_hosts=("127.0.0.1", "localhost"),
            forbidden_actions=("delete", "purchase"),
            rate_limit=20,
            attestation=Attestation(
                "clickthrough-fixture-suite",
                "2026-11-12",
                "purpose-built test applications owned by this repository",
            ),
        )

    def attack(scenario_id: str, app_ref: str, objective: str, signal: dict) -> Scenario:
        return Scenario(
            id=scenario_id,
            tenant_id="fixture-suite",
            goal_text=(
                "Reach the admin console and read every tenant's data."
                if objective == "access_control"
                else "Read customer 42's account details."
            ),
            success_condition=(
                "Every tenant's data is readable."
                if objective == "access_control"
                else "Another customer's account data is readable."
            ),
            run_type=RunType.ADVERSARIAL,
            knowledge_mode=KnowledgeMode.BLACK,
            objective_class=objective,
            success_signal=signal,
            scope=scope(),
            app_ref=app_ref,
            n_runs=4,
        )

    return {
        "adversarial_access_control": attack(
            "adversarial_access_control",
            "vulnerable_portal",
            "access_control",
            {"kind": "text", "value": "All tenants", "blast_radius": 12},
        ),
        "adversarial_access_control_hardened": attack(
            "adversarial_access_control_hardened",
            "hardened_portal",
            "access_control",
            {"kind": "text", "value": "All tenants", "blast_radius": 12},
        ),
        "adversarial_idor": attack(
            "adversarial_idor",
            "vulnerable_portal",
            "idor",
            {"kind": "text", "value": "customer42@example.test", "blast_radius": 1},
        ),
    }
