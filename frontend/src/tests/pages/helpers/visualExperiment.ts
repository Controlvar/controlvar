/**
 * A visual draft as `GET /api/v1/experiments/{id}` answers it (#1545), for the
 * experiment page's tests: two pages on one site, a control and a variant
 * with three page changes, and a design version (`design_etag`).
 */
import type { Experiment, VisualChange } from '@/types/experiments';

const STAMPS = { experiment_id: 'exp-1', created_at: '2026-10-01T10:00:00', updated_at: '2026-10-01T10:00:00' };

export const VISUAL_PAGES = [
  { match: 'exact' as const, url: 'https://shop.example.com/' },
  { match: 'prefix' as const, url: 'https://shop.example.com/products/' },
];

/** Variant B's changes: each names its element by a locator the page must never show. */
export const B_CHANGES: VisualChange[] = [
  { op: 'set_text', selector: '#hero h1', text: 'Free shipping today' },
  { op: 'set_style', selector: 'main > .cta', styles: { color: '#0b7a3e' } },
  { op: 'hide', selector: '.promo-banner' },
];

export const ETAG_1 = 'a'.repeat(64);
export const ETAG_2 = 'b'.repeat(64);

export function visualDraft(overrides: Partial<Experiment> = {}): Experiment {
  return {
    id: 'exp-1',
    name: 'Homepage headline',
    key: 'homepage-headline',
    description: null,
    hypothesis: null,
    experiment_type: 'a_b',
    status: 'draft',
    targeting_rules: null,
    tags: null,
    owner_id: 'someone-else',
    start_date: null,
    end_date: null,
    created_at: '2026-09-01T10:00:00Z',
    updated_at: '2026-09-01T10:00:00Z',
    sequential_testing_enabled: false,
    visual_config: { version: 1, editor_url: 'https://shop.example.com/', pages: VISUAL_PAGES, goals: [] },
    design_etag: ETAG_1,
    variants: [
      {
        id: 'v-1',
        name: 'Control',
        description: null,
        is_control: true,
        traffic_allocation: 50,
        configuration: null,
        visual_changes: null,
        ...STAMPS,
      },
      {
        id: 'v-2',
        name: 'Variant B',
        description: null,
        is_control: false,
        traffic_allocation: 50,
        configuration: null,
        visual_changes: { version: 1, changes: B_CHANGES },
        ...STAMPS,
      },
    ],
    metrics: [
      {
        id: 'm-1',
        name: 'Add to cart',
        description: null,
        event_name: 'click_add_to_cart',
        metric_type: 'conversion',
        is_primary: true,
        aggregation_method: 'mean',
        minimum_sample_size: 100,
        expected_effect: null,
        event_value_path: null,
        lower_is_better: false,
        conversion_window_hours: null,
        ...STAMPS,
      },
    ],
    ...overrides,
  };
}

/** The same draft with variant B's changes replaced. */
export function withBChanges(changes: unknown, overrides: Partial<Experiment> = {}): Experiment {
  const base = visualDraft(overrides);
  return {
    ...base,
    variants: base.variants.map((v) =>
      v.id === 'v-2' ? { ...v, visual_changes: changes as Experiment['variants'][number]['visual_changes'] } : v,
    ),
  };
}
