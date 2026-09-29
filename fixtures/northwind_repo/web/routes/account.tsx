// The marketing home and the account settings screen, which lives below it.
import { Button, Checkbox, Link, Page } from "../ui";

export function HomePage() {
  return (
    <Page title="Acme" route="/">
      <h1 data-ref="h.heading">Acme</h1>
      <nav>
        <Link data-ref="h.nav1">Products</Link>
        <Link data-ref="h.nav2">Pricing</Link>
        <Link data-ref="h.nav3">Docs</Link>
        <Link data-ref="h.nav4">Blog</Link>
      </nav>
      <p data-ref="h.body">Acme helps teams ship faster.</p>

      <footer>
        <h2 data-ref="f.heading">Need help?</h2>
        <Link data-ref="f.help">Help centre</Link>
        <Link data-ref="f.contact">Contact us</Link>
        <small data-ref="f.legal">&copy; 2026 Acme Pty Ltd. All rights reserved.</small>
      </footer>

      {/* The only route to account settings, past a block that reads as the end
          of the page. */}
      <Link data-ref="f.settings" to="/settings">Account settings</Link>
    </Page>
  );
}

export function SettingsPage() {
  return (
    <Page title="Account settings" route="/settings">
      <h1 data-ref="s.heading">Account settings</h1>
      <Checkbox data-ref="s.notifications">Email notifications</Checkbox>
      <Button data-ref="s.save" to="/settings/saved">Save preferences</Button>
    </Page>
  );
}

export function PreferencesSavedPage() {
  return (
    <Page title="Preferences saved" route="/settings/saved">
      <h1 data-ref="d.heading">Preferences saved</h1>
      <p data-ref="d.text">Email notifications are off.</p>
    </Page>
  );
}
