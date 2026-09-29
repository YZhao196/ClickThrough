// Shared libraries. The card's only action is painted on hover.
import { Button, Card, Link, Page } from "../ui";

export function LibraryPage() {
  return (
    <Page title="Your libraries" route="/libraries">
      <h1 data-ref="l.heading">Your libraries</h1>

      <Card data-ref="l.card" title="Shared library — 12 documents">
        {/* Rendered only while the card is hovered. A probe that reads the
            screen without hovering sees a card with no action on it. */}
        <Button data-ref="l.open" to="/libraries/shared" className="hover-only">
          Open
        </Button>
      </Card>

      <Link data-ref="l.other">Recently deleted</Link>
    </Page>
  );
}

export function LibraryDetailPage() {
  return (
    <Page title="Shared library" route="/libraries/shared">
      <h1 data-ref="d.heading">Shared library</h1>
      <p data-ref="d.text">12 documents.</p>
    </Page>
  );
}
