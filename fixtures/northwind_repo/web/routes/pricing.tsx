// Public pricing page. A modal promo covers the primary call to action and its
// only dismiss control is a bare glyph.
import { Button, Glyph, Link, Modal, Page } from "../ui";

export function PricingPage() {
  return (
    <Page title="Pricing" route="/pricing">
      <h1 data-ref="p.heading">Simple pricing</h1>
      <Button data-ref="p.trial" to="/checkout">Start free trial</Button>
      <Link data-ref="p.enterprise" to="/contact">Talk to sales</Link>

      <Modal data-ref="p.promo" title="Summer sale — 20% off">
        <Glyph data-ref="p.dismiss" icon="close" dismisses="p.promo" />
      </Modal>
    </Page>
  );
}

export function CheckoutPage() {
  return (
    <Page title="Start your free trial" route="/checkout">
      <h1 data-ref="c.heading">Start your free trial</h1>
      <p data-ref="c.text">No card required for 14 days.</p>
    </Page>
  );
}
