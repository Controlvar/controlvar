import React from 'react';
import NewsletterSignup from '@/components/NewsletterSignup';

/**
 * The landing page's redesign: the newsletter signup first, then the season's offer.
 * A split URL test's variant page; a visitor the test puts in the redesign is sent here
 * from /promo by ShopLab's server (src/proxy.ts).
 */
export default function PromoRedesignPage() {
  return (
    <div data-testid="promo-redesign" className="mx-auto max-w-3xl space-y-8">
      <h1 className="text-4xl font-extrabold tracking-tight">Trail notes, every week</h1>
      <NewsletterSignup />
      <section className="rounded-2xl bg-gradient-to-br from-emerald-800 via-teal-700 to-sky-600 px-8 py-10 text-white">
        <p className="mb-3 text-sm font-semibold uppercase tracking-widest text-white/80">New season</p>
        <p className="text-lg text-white/85">Packs, boots and layers built for long days outside.</p>
      </section>
    </div>
  );
}
