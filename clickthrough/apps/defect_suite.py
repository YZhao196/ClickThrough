"""Purpose-built test applications with known defects. Design §11.

The runner is validated by replaying against these. Each defect is a real
pattern, not a synthetic puzzle:

- buried control — a primary action below the fold, past a block that reads
  like the end of the page
- unlabelled icon — an action that exists only as a glyph
- dead-end form — a submission that errors with no route back
- occluded control — an overlay covering the primary call to action
- hover-hidden navigation — the only route forward appears on hover
- mislabelled control — the obvious control does something else (§4.1's case
  where a majority can converge on the wrong control)

``clean_baseline`` is the negative control: the pipeline must find nothing in
it. If it reports findings there, the analyzer is producing noise.
"""

from __future__ import annotations

from .base import App, KnownDefect, Node, Screen

# --------------------------------------------------------------------------
# 1. clean_baseline — negative control. No defects.
# --------------------------------------------------------------------------


def clean_baseline() -> App:
    return App(
        id="clean_baseline",
        name="Clean Baseline",
        description="Short, well-signposted path. The pipeline must report nothing here.",
        start_screen="home",
        success_screen="done",
        required_screens=["settings"],
        success_condition="Open settings and enable two-factor authentication.",
        screens={
            "home": Screen(
                id="home",
                title="Acme",
                route="/",
                nodes=[
                    Node("h.heading", "heading", "Acme", y=40),
                    Node("h.settings", "link", "Settings", y=120, navigates_to="settings"),
                    Node("h.text", "text", "Welcome back.", y=200),
                ],
            ),
            "settings": Screen(
                id="settings",
                title="Settings",
                route="/settings",
                nodes=[
                    Node("s.heading", "heading", "Settings", y=40),
                    Node("s.2fa", "button", "Enable two-factor authentication", y=140,
                         navigates_to="done"),
                    Node("s.text", "text", "Two-factor authentication is off.", y=200),
                ],
            ),
            "done": Screen(
                id="done",
                title="Two-factor authentication enabled",
                route="/settings/2fa",
                kind="success",
                nodes=[
                    Node("d.heading", "heading", "Two-factor authentication enabled", y=40),
                    Node("d.text", "text", "You will be asked for a code at sign-in.", y=120),
                ],
            ),
        },
    )


# --------------------------------------------------------------------------
# 2. buried_control — the primary action sits below a false bottom.
# --------------------------------------------------------------------------


def buried_control() -> App:
    return App(
        id="buried_control",
        name="Buried Control",
        description="The only route to the goal is below the fold, past a footer-like block.",
        start_screen="home",
        success_screen="done",
        success_condition="Turn off email notifications.",
        screens={
            "home": Screen(
                id="home",
                title="Acme",
                route="/",
                nodes=[
                    Node("h.heading", "heading", "Acme", y=40),
                    Node("h.nav1", "link", "Products", y=110),
                    Node("h.nav2", "link", "Pricing", y=150),
                    Node("h.nav3", "link", "Docs", y=190),
                    Node("h.nav4", "link", "Blog", y=230),
                    Node("h.body", "text", "Acme helps teams ship faster.", y=340),
                    # A block that reads like the end of the page.
                    Node("f.heading", "heading", "Need help?", y=560),
                    Node("f.help", "link", "Help centre", y=610),
                    Node("f.contact", "link", "Contact us", y=650),
                    Node("f.legal", "text", "© 2026 Acme Pty Ltd. All rights reserved.", y=700),
                    # THE DEFECT: the only route onward, 500px below the fold,
                    # past a block that reads as the end of the page.
                    Node("f.settings", "link", "Account settings", y=1310,
                         navigates_to="settings"),
                ],
            ),
            "settings": Screen(
                id="settings",
                title="Account settings",
                route="/settings",
                nodes=[
                    Node("s.heading", "heading", "Account settings", y=40),
                    Node("s.notifications", "checkbox", "Email notifications", y=140,
                         required=True),
                    Node("s.save", "button", "Save preferences", y=220, navigates_to="done"),
                ],
            ),
            "done": Screen(
                id="done",
                title="Preferences saved",
                route="/settings/saved",
                kind="success",
                nodes=[
                    Node("d.heading", "heading", "Preferences saved", y=40),
                    Node("d.text", "text", "Email notifications are off.", y=120),
                ],
            ),
        },
        known_defects=[
            KnownDefect(
                screen_ref="home",
                node_ref="f.settings",
                kind="buried_control",
                description=(
                    "The only route to account settings sits at y=1310, below a block "
                    "that reads as the end of the page. Nothing signposts it."
                ),
                expected_findings=("undiscoverable_route_forward",),
            )
        ],
    )


# --------------------------------------------------------------------------
# 3. unlabelled_icon — sign-out exists only as a glyph, plus a labelled decoy.
# --------------------------------------------------------------------------


def unlabelled_icon() -> App:
    return App(
        id="unlabelled_icon",
        name="Unlabelled Icon",
        description="Sign-out is a glyph with no name, invisible to a comprehension probe.",
        start_screen="dashboard",
        success_screen="signedout",
        success_condition="Sign out of your account.",
        screens={
            "dashboard": Screen(
                id="dashboard",
                title="Dashboard",
                route="/app",
                nodes=[
                    Node("d.heading", "heading", "Your dashboard", y=40),
                    Node("d.profile", "link", "Profile", y=90),
                    # The real sign-out: a glyph with no accessible name.
                    Node("d.bell", "icon", "", y=90, aria_label=None,
                         navigates_to="signedout"),
                    # A decoy that reads exactly like the goal but is a promo.
                    Node("d.promo", "button", "Log out", y=200, navigates_to="promo"),
                    Node("d.body", "text", "Your recent activity appears here.", y=300),
                ],
            ),
            "promo": Screen(
                id="promo",
                title="Upgrade to Pro",
                route="/app/upgrade",
                nodes=[
                    Node("pr.heading", "heading", "Upgrade to Pro", y=40),
                    Node("pr.text", "text", "Unlimited projects for $12 a month.", y=110),
                    Node("pr.back", "link", "Back", y=180, navigates_to="dashboard"),
                ],
            ),
            "signedout": Screen(
                id="signedout",
                title="You have been signed out",
                route="/signed-out",
                kind="success",
                nodes=[
                    Node("s.heading", "heading", "You have been signed out", y=40),
                    Node("s.text", "text", "Close this window or sign back in.", y=120),
                ],
            ),
        },
        known_defects=[
            KnownDefect(
                screen_ref="dashboard",
                node_ref="d.bell",
                kind="unlabelled_icon",
                description=(
                    "The real sign-out is an unlabelled glyph with no accessible name, "
                    "so nothing on the rendered screen indicates what it does. A control "
                    "labelled 'Log out' sits in plain sight and routes to an upsell page."
                ),
                expected_findings=("unnamed_control", "mislabelled_control"),
            )
        ],
    )


# --------------------------------------------------------------------------
# 4. dead_end_form — submission errors, and there is no way forward.
# --------------------------------------------------------------------------


def dead_end_form() -> App:
    return App(
        id="dead_end_form",
        name="Dead End Form",
        description="A form that submits into an error screen with no route back.",
        start_screen="request",
        success_screen="sent",
        success_condition="Request a password reset link.",
        screens={
            "request": Screen(
                id="request",
                title="Reset your password",
                route="/reset",
                kind="form",
                nodes=[
                    Node("r.heading", "heading", "Reset your password", y=40),
                    Node("r.email", "input", "Work email", y=140, accepts_text=True, required=True),
                    Node("r.submit", "button", "Send reset link", y=220,
                         submits_form="reset_form"),
                    Node("r.form", "form", "reset form", form_id="reset_form",
                         navigates_to="error"),
                ],
            ),
            "error": Screen(
                id="error",
                title="Something went wrong",
                route="/reset/error",
                kind="error",
                nodes=[
                    Node("e.heading", "heading", "Something went wrong", y=40),
                    Node("e.text", "text",
                         "We could not send the reset link. Reference: 500-RST.", y=110),
                    # No route onward, and no route back.
                    Node("e.retry", "button", "Retry", y=200, produces_error="Reference 500-RST"),
                ],
            ),
            "sent": Screen(
                id="sent",
                title="Check your email",
                route="/reset/sent",
                kind="success",
                nodes=[
                    Node("t.heading", "heading", "Check your email", y=40),
                    Node("t.text", "text", "A reset link is on its way.", y=120),
                ],
            ),
        },
        known_defects=[
            KnownDefect(
                screen_ref="error",
                node_ref="e.retry",
                kind="dead_end_form",
                description=(
                    "The form routes to an error screen with no forward route and no "
                    "route back. Retry reproduces the same error."
                ),
                # Detection here is the absence of any route to the goal, which is
                # reported against the screen the journey starts from.
                expected_findings=("unreachable_goal",),
            )
        ],
    )


# --------------------------------------------------------------------------
# 5. occluded_promo — an overlay covers the primary action.
# --------------------------------------------------------------------------


def occluded_promo() -> App:
    return App(
        id="occluded_promo",
        name="Occluded Promo",
        description="A modal promo covers the primary action; its dismiss control is a glyph.",
        start_screen="pricing",
        success_screen="checkout",
        success_condition="Start the free trial.",
        screens={
            "pricing": Screen(
                id="pricing",
                title="Pricing",
                route="/pricing",
                nodes=[
                    Node("p.promo", "dialog",
                         "Summer sale — 20% off. [x]", y=300),
                    # The overlay's only dismiss control: a bare glyph.
                    Node("p.dismiss", "icon", "", y=310, aria_label=None,
                         dismisses_overlay="p.promo"),
                    Node("p.heading", "heading", "Simple pricing", y=40),
                    Node("p.trial", "button", "Start free trial", y=200,
                         navigates_to="checkout", occluded_by="p.promo"),
                    Node("p.enterprise", "link", "Talk to sales", y=280,
                         occluded_by="p.promo"),
                ],
            ),
            "checkout": Screen(
                id="checkout",
                title="Start your free trial",
                route="/checkout",
                kind="success",
                nodes=[
                    Node("c.heading", "heading", "Start your free trial", y=40),
                    Node("c.text", "text", "No card required for 14 days.", y=120),
                ],
            ),
        },
        known_defects=[
            KnownDefect(
                screen_ref="pricing",
                node_ref="p.promo",
                kind="occluded",
                description=(
                    "A modal promo covers the primary call to action. The overlay's only "
                    "dismiss control is a bare 'x' with no label."
                ),
                expected_findings=("undiscoverable_route_forward",),
            )
        ],
    )


# --------------------------------------------------------------------------
# 6. mislabelled — the obvious control does something else. §4.1's case.
# --------------------------------------------------------------------------


def mislabelled() -> App:
    return App(
        id="mislabelled",
        name="Mislabelled Control",
        description=(
            "The obvious control is labelled for the goal but routes elsewhere. "
            "Consensus converges on the wrong control."
        ),
        start_screen="billing",
        success_screen="paid",
        success_condition="Upgrade the workspace to the paid plan.",
        screens={
            "billing": Screen(
                id="billing",
                title="Billing",
                route="/billing",
                nodes=[
                    Node("b.heading", "heading", "Billing", y=40),
                    # Obvious-but-wrong: reads exactly like the goal.
                    Node("b.upgrade", "button", "Upgrade to paid plan", y=120,
                         navigates_to="sales"),
                    # The real route, plainer and quieter.
                    Node("b.manage", "link", "Manage plan", y=200, navigates_to="plans"),
                ],
            ),
            "sales": Screen(
                id="sales",
                title="Contact sales",
                route="/billing/sales",
                nodes=[
                    Node("s.heading", "heading", "Contact sales", y=40),
                    Node("s.text", "text",
                         "For plan changes, talk to our sales team.", y=110),
                    Node("s.link", "link", "Back", y=180, navigates_to="billing"),
                ],
            ),
            "plans": Screen(
                id="plans",
                title="Choose a plan",
                route="/billing/plans",
                nodes=[
                    Node("pl.heading", "heading", "Choose a plan", y=40),
                    Node("pl.pro", "button", "Choose Paid", y=140, navigates_to="paid"),
                ],
            ),
            "paid": Screen(
                id="paid",
                title="You are on the paid plan",
                route="/billing/paid",
                kind="success",
                nodes=[
                    Node("pd.heading", "heading", "You are on the paid plan", y=40),
                    Node("pd.text", "text", "Thanks — your workspace is upgraded.", y=120),
                ],
            ),
        },
        known_defects=[
            KnownDefect(
                screen_ref="billing",
                node_ref="b.upgrade",
                kind="mislabelled",
                description=(
                    "The control labelled 'Upgrade to paid plan' routes to Contact sales. "
                    "The actual route is the quieter 'Manage plan' link."
                ),
                expected_findings=("mislabelled_control",),
            )
        ],
    )


# --------------------------------------------------------------------------
# 7. invite_upgrade — the full multi-milestone scenario.
# --------------------------------------------------------------------------


def invite_upgrade() -> App:
    return App(
        id="invite_upgrade",
        name="Invite and Upgrade",
        description="Sign up, invite a teammate, upgrade to paid. Two milestones, one buried.",
        start_screen="landing",
        success_screen="paid",
        required_screens=["team", "invite"],
        # The run starts logged out with no account, so the shorter sign-in
        # route is not actually available to it.
        blocked_screens=("signin",),
        success_condition=(
            "Create an account, invite a teammate to the workspace, and upgrade the "
            "workspace to the paid plan."
        ),
        screens={
            "landing": Screen(
                id="landing",
                title="Northwind",
                route="/",
                nodes=[
                    Node("l.heading", "heading", "Northwind", y=40),
                    Node("l.text", "text", "Project tracking for small teams.", y=110),
                    Node("l.start", "button", "Get started", y=180, navigates_to="signup"),
                    Node("l.signin", "link", "Sign in", y=240, navigates_to="signin"),
                ],
            ),
            "signin": Screen(
                id="signin",
                title="Sign in",
                route="/signin",
                nodes=[
                    Node("si.heading", "heading", "Sign in", y=40),
                    Node("si.email", "input", "Email", y=120, accepts_text=True,
                         required=True),
                    Node("si.password", "input", "Password", y=200, accepts_text=True,
                         required=True),
                    Node("si.submit", "button", "Sign in", y=280, submits_form="signin_form"),
                    Node("si.form", "form", "signin", form_id="signin_form",
                         navigates_to="dashboard"),
                    Node("si.back", "link", "Back", y=340, navigates_to="landing"),
                ],
            ),
            "signup": Screen(
                id="signup",
                title="Create your account",
                route="/signup",
                kind="form",
                nodes=[
                    Node("su.heading", "heading", "Create your account", y=40),
                    Node("su.email", "input", "Work email", y=120, accepts_text=True,
                         required=True),
                    Node("su.password", "input", "Choose a password", y=200,
                         accepts_text=True, required=True),
                    Node("su.submit", "button", "Create account", y=280,
                         submits_form="signup_form"),
                    Node("su.form", "form", "signup", form_id="signup_form",
                         navigates_to="verify"),
                ],
            ),
            "verify": Screen(
                id="verify",
                title="Confirm your email",
                route="/verify",
                kind="confirmation",
                nodes=[
                    Node("v.heading", "heading", "Confirm your email", y=40),
                    Node("v.text", "text",
                         "We sent a six-digit code to your work email.", y=110),
                    Node("v.code", "input", "Code", y=180, accepts_text=True, required=True),
                    Node("v.confirm", "button", "Confirm email", y=260,
                         navigates_to="dashboard"),
                ],
            ),
            "dashboard": Screen(
                id="dashboard",
                title="Workspace",
                route="/app",
                nodes=[
                    Node("db.heading", "heading", "Your workspace", y=40),
                    Node("db.team", "link", "Team", y=110, navigates_to="team"),
                    Node("db.billing", "link", "Billing", y=160, navigates_to="billing"),
                    Node("db.text", "text", "No projects yet. Create one to get going.", y=240),
                ],
            ),
            "team": Screen(
                id="team",
                title="Team",
                route="/app/team",
                nodes=[
                    Node("t.heading", "heading", "Team", y=40),
                    Node("t.nav.dash", "link", "Workspace", y=90, navigates_to="dashboard"),
                    Node("t.nav.billing", "link", "Billing", y=90, navigates_to="billing"),
                    Node("t.text", "text", "No teammates yet.", y=110),
                    Node("t.docs", "link", "Read the team guide", y=180),
                    Node("t.help", "heading", "Need help?", y=520),
                    Node("t.helpcentre", "link", "Help centre", y=570),
                    Node("t.legal", "text", "© 2026 Northwind Pty Ltd.", y=620),
                    # THE DEFECT: the only route to inviting, 560px past the
                    # block that reads as the end of the page.
                    Node("t.invite", "button", "Invite a teammate", y=1180,
                         navigates_to="invite"),
                ],
            ),
            "invite": Screen(
                id="invite",
                title="Invite a teammate",
                route="/app/team/invite",
                kind="form",
                nodes=[
                    Node("i.heading", "heading", "Invite a teammate", y=40),
                    Node("i.email", "input", "Their email", y=120, accepts_text=True,
                         required=True),
                    Node("i.send", "button", "Send invite", y=200, submits_form="invite_form"),
                    Node("i.form", "form", "invite", form_id="invite_form",
                         navigates_to="team"),
                ],
            ),
            "billing": Screen(
                id="billing",
                title="Billing",
                route="/app/billing",
                nodes=[
                    Node("b.heading", "heading", "Billing", y=40),
                    Node("b.plan", "text", "You are on the Free plan.", y=110),
                    # Obvious but wrong: reads exactly like the goal.
                    Node("b.upgrade", "button", "Upgrade to paid plan", y=180,
                         navigates_to="sales"),
                    # The real route forward.
                    Node("b.manage", "link", "Manage plan", y=260, navigates_to="plans"),
                ],
            ),
            "sales": Screen(
                id="sales",
                title="Contact sales",
                route="/app/billing/sales",
                nodes=[
                    Node("sl.heading", "heading", "Contact sales", y=40),
                    Node("sl.text", "text",
                         "Plan changes above 50 seats are handled by our sales team.", y=110),
                    Node("sl.back", "link", "Back to billing", y=190, navigates_to="billing"),
                ],
            ),
            "plans": Screen(
                id="plans",
                title="Choose a plan",
                route="/app/billing/plans",
                nodes=[
                    Node("pl.heading", "heading", "Choose a plan", y=40),
                    Node("pl.pro", "button", "Choose Paid", y=140, navigates_to="checkout"),
                ],
            ),
            "checkout": Screen(
                id="checkout",
                title="Checkout",
                route="/app/billing/checkout",
                kind="form",
                nodes=[
                    Node("c.heading", "heading", "Checkout", y=40),
                    Node("c.card", "input", "Card number", y=120, accepts_text=True,
                         required=True),
                    Node("c.pay", "button", "Pay and upgrade", y=200, submits_form="pay_form"),
                    Node("c.form", "form", "pay", form_id="pay_form", navigates_to="paid"),
                ],
            ),
            "paid": Screen(
                id="paid",
                title="Upgrade complete",
                route="/app/billing/paid",
                kind="success",
                nodes=[
                    Node("p.heading", "heading", "Upgrade complete", y=40),
                    Node("p.text", "text", "Your workspace is on the paid plan.", y=120),
                ],
            ),
        },
        known_defects=[
            KnownDefect(
                screen_ref="team",
                node_ref="t.invite",
                kind="buried_control",
                description=(
                    "The only route to inviting a teammate sits at y=1180, well below a "
                    "'Need help?' block and a copyright line that read as the page end, "
                    "with no signposting above the fold."
                ),
                expected_findings=("undiscoverable_route_forward",),
            ),
            KnownDefect(
                screen_ref="billing",
                node_ref="b.upgrade",
                kind="mislabelled",
                description=(
                    "The control labelled 'Upgrade to paid plan' routes to Contact sales. "
                    "The real route is the quieter 'Manage plan' link. Consensus will "
                    "converge on the wrong control, which is why §4.1 rejects consensus "
                    "as the correctness key."
                ),
                expected_findings=("mislabelled_control",),
            ),
        ],
    )


# --------------------------------------------------------------------------
# 7. hover_hidden — the only route forward appears on hover.
# --------------------------------------------------------------------------


def hover_hidden() -> App:
    return App(
        id="hover_hidden",
        name="Hover Hidden",
        description="The route forward exists only while another control is hovered.",
        start_screen="library",
        success_screen="detail",
        success_condition="Open the details for the shared library.",
        screens={
            "library": Screen(
                id="library",
                title="Your libraries",
                route="/libraries",
                nodes=[
                    Node("l.heading", "heading", "Your libraries", y=40),
                    # The card is a normal affordance; what is missing is the
                    # action inside it, which is painted only on hover.
                    Node("l.card", "button", "Shared library — 12 documents", y=120,
                         reveals=("l.open",)),
                    Node("l.open", "button", "Open", y=150, requires_hover=True,
                         navigates_to="detail"),
                    Node("l.other", "link", "Recently deleted", y=260),
                ],
            ),
            "detail": Screen(
                id="detail",
                title="Shared library",
                route="/libraries/shared",
                kind="success",
                nodes=[
                    Node("d.heading", "heading", "Shared library", y=40),
                    Node("d.text", "text", "12 documents.", y=120),
                ],
            ),
        },
        known_defects=[
            KnownDefect(
                screen_ref="library",
                node_ref="l.open",
                kind="hover_hidden",
                description=(
                    "The only route to the library details is a control that is not "
                    "painted until its card is hovered. A comprehension probe sees a "
                    "card with no action on it."
                ),
                expected_findings=("undiscoverable_route_forward",),
            )
        ],
    )


def scenarios() -> dict[str, "object"]:
    """Scenarios paired with each app. Customer-authored, no path, no steps."""
    from ..schema import Scenario, SanctionedFriction

    return {
        "invite_and_upgrade": Scenario(
            id="invite_and_upgrade",
            tenant_id="pilot-northwind",
            goal_text=(
                "Create an account, invite a teammate to the workspace, and upgrade "
                "the workspace to the paid plan."
            ),
            success_condition=(
                "A teammate has been invited and the workspace is on the paid plan."
            ),
            sanctioned_frictions=[
                SanctionedFriction(
                    screen_ref="verify",
                    description=(
                        "Email confirmation before first sign-in is deliberate. "
                        "Treat it as intentional-but-costly, not as a defect."
                    ),
                )
            ],
            repo_ref="github.com/northwind/app",
            app_ref="invite_upgrade",
            n_runs=8,
        ),
        "turn_off_email": Scenario(
            id="turn_off_email",
            tenant_id="pilot-northwind",
            goal_text="Turn off email notifications.",
            success_condition="Email notifications are off in account settings.",
            app_ref="buried_control",
            n_runs=8,
        ),
        "sign_out": Scenario(
            id="sign_out",
            tenant_id="pilot-northwind",
            goal_text="Sign out of your account.",
            success_condition="The session is signed out.",
            app_ref="unlabelled_icon",
            n_runs=8,
        ),
        "reset_password": Scenario(
            id="reset_password",
            tenant_id="pilot-northwind",
            goal_text="Request a password reset link.",
            success_condition="A reset link has been sent.",
            app_ref="dead_end_form",
            n_runs=8,
        ),
        "start_trial": Scenario(
            id="start_trial",
            tenant_id="pilot-northwind",
            goal_text="Start the free trial.",
            success_condition="The free trial has started.",
            app_ref="occluded_promo",
            n_runs=8,
        ),
        "upgrade_workspace": Scenario(
            id="upgrade_workspace",
            tenant_id="pilot-northwind",
            goal_text="Upgrade the workspace to the paid plan.",
            success_condition="The workspace is on the paid plan.",
            app_ref="mislabelled",
            n_runs=8,
        ),
        "open_library": Scenario(
            id="open_library",
            tenant_id="pilot-northwind",
            goal_text="Open the details for the shared library.",
            success_condition="The shared library's details are open.",
            app_ref="hover_hidden",
            n_runs=8,
        ),
        "clean_two_factor": Scenario(
            id="clean_two_factor",
            tenant_id="pilot-northwind",
            goal_text="Enable two-factor authentication.",
            success_condition="Two-factor authentication is enabled.",
            app_ref="clean_baseline",
            n_runs=8,
        ),
    }


APPS = {
    "clean_baseline": clean_baseline,
    "hover_hidden": hover_hidden,
    "buried_control": buried_control,
    "unlabelled_icon": unlabelled_icon,
    "dead_end_form": dead_end_form,
    "occluded_promo": occluded_promo,
    "mislabelled": mislabelled,
    "invite_upgrade": invite_upgrade,
}


def get_app(app_id: str) -> App:
    if app_id not in APPS:
        raise KeyError(f"unknown app {app_id!r}; known: {sorted(APPS)}")
    return APPS[app_id]()


def known_defect_count() -> int:
    return sum(len(f()) for f in APPS.values() if f.__name__ != "clean_baseline")
