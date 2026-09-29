// The signed-in dashboard. Sign-out is a glyph with no accessible name, and a
// decoy carries the wording.
import { Glyph, Link, Page } from "../ui";

export function DashboardPage() {
  return (
    <Page title="Your dashboard" route="/app">
      <h1 data-ref="d.heading">Your dashboard</h1>
      <Link data-ref="d.profile" to="/app/profile">Profile</Link>

      {/* No label, no aria-label, no text: nothing names this control. */}
      <Glyph data-ref="d.bell" icon="power" to="/signed-out" />

      {/* Reads exactly like the goal, routes to the upsell. */}
      <Link data-ref="d.promo" to="/app/upgrade">Log out</Link>

      <p data-ref="d.body">Your recent activity appears here.</p>
    </Page>
  );
}

export function UpgradePage() {
  return (
    <Page title="Upgrade to Pro" route="/app/upgrade">
      <h1 data-ref="pr.heading">Upgrade to Pro</h1>
      <p data-ref="pr.text">Unlimited projects for $12 a month.</p>
      <Link data-ref="pr.back" to="/app">Back</Link>
    </Page>
  );
}

export function SignedOutPage() {
  return (
    <Page title="You have been signed out" route="/signed-out">
      <h1 data-ref="s.heading">You have been signed out</h1>
      <p data-ref="s.text">Close this window or sign back in.</p>
    </Page>
  );
}
