/**
 * The seven places that list the known warehouses, enabled or not: the
 * module's notice and the no-connector text (common.tsx), and the five core
 * profile pages that stand in for the warehouse screens
 * (frontend/src/modules-stub/pages/warehouse/), which cannot import the
 * module and so carry a copy of its notice.
 */
import fs from 'fs';
import path from 'path';
import { NO_CONNECTOR_TEXT, WAREHOUSE_MODULE_NOTICE } from '@modules/components/warehouse/common';
import { WAREHOUSE_NAMES } from '@modules/services/warehouse';

const REPO_ROOT = path.resolve(__dirname, '..', '..', '..', '..', '..');
const STUBS = path.join(REPO_ROOT, 'frontend', 'src', 'modules-stub', 'pages', 'warehouse');
const STUB_PAGES = ['index', 'connections/new', 'connections/[id]', 'sources/new', 'sources/[id]'];

describe('the known warehouses', () => {
  it.each(Object.values(WAREHOUSE_NAMES))('%s is named in the module notice and the no-connector text', (name) => {
    expect(WAREHOUSE_MODULE_NOTICE.description).toContain(name);
    expect(NO_CONNECTOR_TEXT).toContain(name);
  });

  it.each(STUB_PAGES)('the core page stub %s carries the module notice exactly', (page) => {
    const source = fs.readFileSync(path.join(STUBS, `${page}.tsx`), 'utf8');
    expect(source).toContain(`'${WAREHOUSE_MODULE_NOTICE.description}'`);
  });

  it('reads every stub page there is', () => {
    const found: string[] = [];
    const walk = (dir: string, prefix: string) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (entry.isDirectory()) walk(path.join(dir, entry.name), `${prefix}${entry.name}/`);
        else if (entry.name.endsWith('.tsx')) found.push(`${prefix}${entry.name.replace(/\.tsx$/, '')}`);
      }
    };
    walk(STUBS, '');
    expect(found.sort()).toEqual([...STUB_PAGES].sort());
  });
});
