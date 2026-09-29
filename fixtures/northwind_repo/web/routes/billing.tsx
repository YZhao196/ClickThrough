// Billing area: the plan chooser, checkout, and the sales diversion.
import { Button, Link, Page } from "../ui";

export function BillingPage() {
  return (
    <Page title="Billing" route="/app/billing">
      <h1 data-ref="b.heading">Billing</h1>
      <p data-ref="b.plan">You are on the Free plan.</p>

      {/* Labelled for the goal, wired to the sales diversion instead. */}
      <Button data-ref="b.upgrade" to="/app/billing/sales">Upgrade to paid plan</Button>

      {/* The actual route forward, plainer and quieter. */}
      <Link data-ref="b.manage" to="/app/billing/plans">Manage plan</Link>
    </Page>
  );
}

export function SalesPage() {
  return (
    <Page title="Contact sales" route="/app/billing/sales">
      <h1 data-ref="sl.heading">Contact sales</h1>
      <p data-ref="sl.text">Plan changes above 50 seats are handled by our sales team.</p>
      <Link data-ref="sl.back" to="/app/billing">Back to billing</Link>
    </Page>
  );
}

export function PlansPage() {
  return (
    <Page title="Choose a plan" route="/app/billing/plans">
      <h1 data-ref="pl.heading">Choose a plan</h1>
      <Button data-ref="pl.pro" to="/app/billing/checkout">Choose Paid</Button>
    </Page>
  );
}

export function CheckoutPage() {
  return (
    <Page title="Checkout" route="/app/billing/checkout">
      <h1 data-ref="c.heading">Checkout</h1>
      <form action="/app/billing/checkout" method="post" id="pay_form">
        <label data-ref="c.card" htmlFor="card">Card number</label>
        <input id="card" name="c.card" required />
        <Button data-ref="c.pay" type="submit">Pay and upgrade</Button>
      </form>
    </Page>
  );
}

export function PaidPage() {
  return (
    <Page title="Upgrade complete" route="/app/billing/paid">
      <h1 data-ref="p.heading">Upgrade complete</h1>
      <p data-ref="p.text">Your workspace is on the paid plan.</p>
    </Page>
  );
}
