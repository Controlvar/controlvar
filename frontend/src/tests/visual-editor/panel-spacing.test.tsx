/**
 * A Spacing below 0 in the Page changes step (#1545): the step says so in
 * the API's own words and does not save it; 0 and above save as before.
 */
import { act, fireEvent, screen } from '@testing-library/react';
import { negativeSpacing } from '@/visual-editor/changes';
import { count, message, SITE } from './panel-env';
import { designEnv, designSession, openPanel, settle, writes } from './panel-design-env';

const HEADING = { selector: 'main > h1', matches: 1, tag: 'h1', text: 'Spring sale', text_only: true, attributes: {}, styles: {}, in_picture: false };

describe('Spacing below 0', () => {
  it.each(['-4px', '0 -1px', '-.5em', 'calc(-1 * 8px)', '4px, -2px'])('%s is below 0', (value) => {
    if (!negativeSpacing(value)) throw new Error(`'${value}' not refused`);
  });

  it.each(['0', '4px', '0 8px', 'calc(100% - 2px)', 'var(--gap)', '1e-2px'])('%s is not', (value) => {
    if (negativeSpacing(value)) throw new Error(`'${value}' refused`);
  });

  it("says so in the API's words, and Save stays off until it is 0 or more", async () => {
    const t = designEnv(designSession());
    await openPanel(t);
    act(() => {
      t.self.dispatchEvent(message({ cv: 1, type: 'picked', ...HEADING }, SITE, t.parent));
    });
    fireEvent.click(screen.getByRole('button', { name: 'Style' }));
    fireEvent.change(screen.getByLabelText('Spacing'), { target: { value: '-4px' } });
    expect(screen.getByTestId('visual-editor-spacing-refused')).toHaveTextContent('Spacing cannot be less than 0.');
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await settle();
    count('writes', writes(t.calls).length, 0);
    fireEvent.change(screen.getByLabelText('Spacing'), { target: { value: '4px' } });
    expect(screen.queryByTestId('visual-editor-spacing-refused')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await settle();
    count('writes', writes(t.calls).length, 1);
  });
});
