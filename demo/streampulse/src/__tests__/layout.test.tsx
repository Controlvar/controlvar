import React from 'react';
import fs from 'fs';
import path from 'path';
import { render, screen } from '@testing-library/react';
import StreamPulseApp from '@/components/StreamPulseApp';
import { DEVICE_PRESETS } from '@/lib/devices';
import { resetTestState } from '@/test-utils';

/**
 * #2616: at 390 px the page scrolled sideways. jsdom does no layout, so these
 * tests pin what makes the layout hold on a phone-width screen; the measured
 * result (scrollWidth equal to clientWidth at 390 px) is in the pull request.
 *
 * - A grid without a column template gets one implicit `auto` column, which grows
 *   to the widest thing in it (576 px here) and carries every card past the
 *   screen. Below `lg` the page grid, and the right-hand column's grid, need a
 *   definite `minmax(0, 1fr)` column.
 * - The phone is 390 px wide and the page keeps a 16 px gutter, so it has to be
 *   able to shrink (`max-width: 100%`).
 * - A fieldset and a flex child do not shrink below their content unless
 *   `min-w-0`, so the preset list's long labels have to wrap.
 */
describe('StreamPulse phone-width layout', () => {
  beforeEach(resetTestState);

  function renderApp() {
    return render(<StreamPulseApp apiKey="test-key" apiUrl="http://localhost:8000" />);
  }

  it('gives the page grid a definite single column below lg', () => {
    renderApp();
    const main = screen.getByRole('main');
    expect(main).toHaveClass('grid', 'grid-cols-[minmax(0,1fr)]', 'lg:grid-cols-[auto_minmax(0,1fr)]');
  });

  it('gives the Device and Powered by Controlvar column a definite single column below xl', () => {
    renderApp();
    const column = screen.getByRole('region', { name: 'Device' }).parentElement as HTMLElement;
    expect(column).toBe(screen.getByRole('region', { name: 'Powered by Controlvar' }).parentElement);
    expect(column).toHaveClass('grid', 'min-w-0', 'grid-cols-[minmax(0,1fr)]', 'xl:grid-cols-2');
  });

  it('lets the preset list shrink and wrap its long labels, keeping the full text', () => {
    renderApp();
    const fieldset = screen.getByRole('group', { name: 'Presets' });
    expect(fieldset).toHaveClass('min-w-0');
    for (const preset of DEVICE_PRESETS) {
      const label = screen.getByRole('radio', { name: preset.label }).closest('label') as HTMLElement;
      const text = screen.getByText(preset.label, { selector: 'span' });
      expect(label).toContainElement(text);
      expect(text).toHaveClass('min-w-0', 'break-words');
      expect(text).not.toHaveClass('truncate');
    }
  });

  it('lets the phone shrink to a screen narrower than itself', () => {
    const css = fs.readFileSync(path.join(__dirname, '..', 'styles', 'globals.css'), 'utf8');
    const rule = css.match(/\n\.phone \{([^}]*)\}/);
    expect(rule).not.toBeNull();
    expect(rule![1]).toMatch(/width:\s*390px/);
    expect(rule![1]).toMatch(/max-width:\s*100%/);
  });
});
