import React, { useState } from 'react';

type State = 'idle' | 'sending' | 'thanks' | 'error';

/**
 * The landing pages' newsletter signup box. Subscribing asks ShopLab's server
 * (src/pages/api/newsletter.ts) to count the signup for the landing page test; the
 * request carries no body, so the address typed here never leaves the browser.
 */
export default function NewsletterSignup() {
  const [state, setState] = useState<State>('idle');

  const onSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setState('sending');
    try {
      const answer = await fetch('/api/newsletter', { method: 'POST', credentials: 'same-origin' });
      setState(answer.ok ? 'thanks' : 'error');
    } catch {
      setState('error');
    }
  };

  return (
    <section
      aria-labelledby="newsletter-heading"
      data-testid="newsletter-signup"
      className="rounded-2xl border border-neutral-200 bg-white p-6 shadow-sm"
    >
      <h2 id="newsletter-heading" className="text-xl font-bold">
        Get the ShopLab newsletter
      </h2>
      <p className="mt-1 text-sm text-neutral-600">New gear and trail notes, once a week.</p>
      {state === 'thanks' ? (
        <p role="status" className="mt-4 font-semibold text-emerald-700">
          Thanks for subscribing.
        </p>
      ) : (
        <form onSubmit={onSubmit} aria-label="Newsletter signup" className="mt-4 flex flex-wrap items-end gap-3">
          <div className="flex min-w-[14rem] flex-1 flex-col">
            <label htmlFor="newsletter-email" className="text-sm font-medium">
              Email address
            </label>
            <input
              id="newsletter-email"
              name="email"
              type="email"
              required
              autoComplete="email"
              className="mt-1 rounded-md border border-neutral-300 px-3 py-2"
            />
          </div>
          <button type="submit" disabled={state === 'sending'} className="btn bg-accent-600 px-5 py-2 text-white">
            Subscribe
          </button>
        </form>
      )}
      {state === 'error' && (
        <p role="alert" className="mt-3 text-sm text-red-700">
          That did not go through. Please try again.
        </p>
      )}
      <p className="mt-3 text-xs text-neutral-500">
        ShopLab is a demo: your address stays in this browser, and only the signup is counted.
      </p>
    </section>
  );
}
