// Team area. TeamPage and the invite form.
import { Button, Link, Page } from "../ui";

export function TeamPage() {
  return (
    <Page title="Team" route="/app/team">
      <h1 data-ref="t.heading">Team</h1>
      <nav>
        <Link data-ref="t.nav.dash" to="/app">Workspace</Link>
        <Link data-ref="t.nav.billing" to="/app/billing">Billing</Link>
      </nav>
      <p data-ref="t.text">No teammates yet.</p>
      <Link data-ref="t.docs">Read the team guide</Link>

      <footer>
        <h2 data-ref="t.help">Need help?</h2>
        <Link data-ref="t.helpcentre">Help centre</Link>
        <small data-ref="t.legal">&copy; 2026 Northwind Pty Ltd.</small>
      </footer>

      {/* The only route to /app/team/invite. It renders below the footer block,
          which reads as the end of the page. */}
      <Button data-ref="t.invite" to="/app/team/invite">Invite a teammate</Button>
    </Page>
  );
}

export function InvitePage() {
  return (
    <Page title="Invite a teammate" route="/app/team/invite">
      <h1 data-ref="i.heading">Invite a teammate</h1>
      <form action="/app/team/invite" method="post" id="invite_form">
        <label data-ref="i.email" htmlFor="email">Their email</label>
        <input id="email" name="i.email" required />
        <Button data-ref="i.send" type="submit">Send invite</Button>
      </form>
    </Page>
  );
}
