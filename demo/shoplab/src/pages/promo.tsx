import React from 'react';
import NewsletterSignup from '@/components/NewsletterSignup';

/**
 * The landing page, as a campaign link opens it: the season's offer, then the newsletter
 * signup. It is a split URL test's control page: ShopLab's server (src/proxy.ts) sends
 * each visitor the test puts in the redesign to /promo-b. Nothing in ShopLab links here.
 */
export default function PromoPage() {
  return (
    <div data-testid="promo-control" className="mx-auto max-w-3xl space-y-8">
      <section className="rounded-2xl bg-gradient-to-br from-emerald-800 via-teal-700 to-sky-600 px-8 py-14 text-white">
        <p className="mb-3 text-sm font-semibold uppercase tracking-widest text-white/80">New season</p>
        <h1 className="text-4xl font-extrabold tracking-tight">Gear up for the season</h1>
        <p className="mt-4 text-lg text-white/85">
          Packs, boots and layers built for long days outside. Subscribe below for trail notes and
          new arrivals.
        </p>
      </section>
      <NewsletterSignup />
    </div>
  );
}
