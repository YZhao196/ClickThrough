// The tenant's app, checked out under the monorepo subpath apps/northwind.
// Config paths are relative to that subpath, so this file is `web/routes/team.tsx`.
import { Button, Page } from "../../ui";

export function TeamPage() {
  return (
    <Page title="Team" route="/app/team">
      <h1 data-ref="t.heading">Team</h1>
      <p data-ref="t.text">No teammates yet.</p>
      {/* The only route to inviting, below the block that reads as the page end. */}
      <Button data-ref="t.invite" to="/app/team/invite">Invite a teammate</Button>
    </Page>
  );
}
