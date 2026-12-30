/**
 * The bounds the dashboard holds a funnel's steps to (#2599) are the API's,
 * read from the stable OpenAPI snapshot.
 */
import fs from 'fs';
import path from 'path';
import { FUNNEL_EVENT_MAX, FUNNEL_MAX_STEPS, FUNNEL_MIN_STEPS } from '@/utils/funnel';

it('2 to 6 steps of at most 100 characters', () => {
  const snapshot = path.join(__dirname, '..', '..', '..', '..', 'docs', 'api', 'openapi-v1.stable.json');
  const { steps } = JSON.parse(fs.readFileSync(snapshot, 'utf8')).components.schemas.FunnelDefinition.properties;
  expect([steps.minItems, steps.maxItems, steps.items.maxLength]).toEqual([
    FUNNEL_MIN_STEPS,
    FUNNEL_MAX_STEPS,
    FUNNEL_EVENT_MAX,
  ]);
});
