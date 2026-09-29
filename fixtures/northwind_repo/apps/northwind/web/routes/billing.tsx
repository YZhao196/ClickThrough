// Also under apps/northwind. The monorepo config excludes this file from the
// readable scope, so retrieval must report it as out of scope rather than
// returning it or dropping it silently.
import { Link, Page } from "../../ui";

export function BillingPage() {
  return (
    <Page title="Billing" route="/app/billing">
      <h1 data-ref="b.heading">Billing</h1>
      <Link data-ref="b.manage" to="/app/billing/plans">Manage plan</Link>
    </Page>
  );
}
