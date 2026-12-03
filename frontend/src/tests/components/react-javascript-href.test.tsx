/**
 * The React this dashboard installs does not keep a `javascript:` address in
 * a link it renders (#1545).
 *
 * The dashboard renders a stored link's address as text, never as a link.
 * This pins how React itself treats such an address at the version in
 * frontend/package-lock.json: an `href` given to `<a>` in JSX that starts
 * with `javascript:` (in any case, or with a tab inside the word) reaches the
 * DOM as another value, in a client render and in server HTML. The control
 * sets the same values with `setAttribute`, which keeps them, so the
 * comparison itself can tell the two apart.
 */
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { render } from '@testing-library/react';

const INPUTS = ['javascript:alert(1)', ' JaVaScRiPt:alert(1)', 'java\tscript:alert(1)'];

describe('a javascript: address given to <a href> in JSX', () => {
  it.each(INPUTS)('%j: the rendered attribute is not the input', (input) => {
    const { container } = render(<a href={input}>Open</a>);
    const rendered = container.querySelector('a')?.getAttribute('href');
    if (rendered === input) throw new Error(`href kept the input: ${JSON.stringify(input)}`);
    expect(rendered).not.toBe(input);
  });

  it.each(INPUTS)('%j: the server HTML does not hold the input', (input) => {
    const html = renderToStaticMarkup(<a href={input}>Open</a>);
    expect(html).not.toContain(`href="${input}"`);
  });

  it.each(INPUTS)('%j: control, setAttribute keeps the input', (input) => {
    const a = document.createElement('a');
    a.setAttribute('href', input);
    expect(a.getAttribute('href')).toBe(input);
  });
});
