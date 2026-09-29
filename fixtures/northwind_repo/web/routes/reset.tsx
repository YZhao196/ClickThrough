// Password reset. The form routes into an error screen with no way back.
import { Button, Page } from "../ui";

export function ResetRequestPage() {
  return (
    <Page title="Reset your password" route="/reset">
      <h1 data-ref="r.heading">Reset your password</h1>
      <form action="/reset" method="post" id="reset_form">
        <label data-ref="r.email" htmlFor="email">Work email</label>
        <input id="email" name="r.email" required />
        <Button data-ref="r.submit" type="submit">Send reset link</Button>
      </form>
    </Page>
  );
}

export function ResetErrorPage() {
  return (
    <Page title="Something went wrong" route="/reset/error">
      <h1 data-ref="e.heading">Something went wrong</h1>
      <p data-ref="e.text">We could not send the reset link. Reference: 500-RST.</p>
      {/* No forward route, no route back. Retry reproduces the failure. */}
      <Button data-ref="e.retry" onClick={retryReset}>Retry</Button>
    </Page>
  );
}

export function ResetSentPage() {
  return (
    <Page title="Check your email" route="/reset/sent">
      <h1 data-ref="t.heading">Check your email</h1>
      <p data-ref="t.text">A reset link is on its way.</p>
    </Page>
  );
}
