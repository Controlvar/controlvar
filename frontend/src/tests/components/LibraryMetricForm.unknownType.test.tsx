/**
 * The library metric form with a metric of a type this dashboard does not know
 * (a newer server's, `ratio` here): the type is shown as the API sent it, never
 * as "Conversion"; nothing in the form is editable; Save is off with its reason
 * as visible text and sends nothing. A known type edits and saves as before.
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { LibraryMetricForm } from '@/components/experiments/LibraryMetricForm';
import { UNKNOWN_LIBRARY_SAVE_REFUSAL } from '@/types/experiments';
import { LibraryDraft } from '@/utils/metricLibrary';

function draft(metricType: string): LibraryDraft {
  return {
    name: 'Revenue per order',
    description: '',
    event_name: 'order',
    metric_type: metricType,
    lower_is_better: false,
    window: '',
  } as LibraryDraft;
}

function renderForm(metricType: string, onSubmit = jest.fn()) {
  render(
    <LibraryMetricForm
      idPrefix="edit"
      heading="Edit library metric"
      submitLabel="Save"
      initial={draft(metricType)}
      busy={false}
      error={null}
      onSubmit={onSubmit}
      onCancel={jest.fn()}
    />,
  );
  return onSubmit;
}

describe('the library metric form', () => {
  it('shows an unknown type as sent, never as Conversion, with nothing editable', () => {
    renderForm('ratio');
    expect(screen.getByTestId('library-metric-type-unknown')).toHaveTextContent(
      'ratio (newer than this dashboard: change it through the API)',
    );
    expect(screen.queryByTestId('library-metric-type')).toBeNull();
    // Plain text, not a <label for> pointing at a paragraph.
    expect(document.querySelector('label[for="edit-type"]')).toBeNull();
    expect(screen.getByTestId('library-metric-type-unknown')).not.toHaveTextContent('Conversion');
    expect(screen.getByTestId('library-metric-name')).toBeDisabled();
    expect(screen.getByTestId('library-metric-event')).toBeDisabled();
  });

  it('refuses Save with its reason beside the button, and sends nothing', () => {
    const onSubmit = renderForm('ratio');
    const button = screen.getByTestId('library-metric-submit');
    expect(button).toBeDisabled();
    const why = screen.getByTestId('library-metric-unknown-why');
    expect(why).toHaveTextContent(UNKNOWN_LIBRARY_SAVE_REFUSAL);
    expect(button).toHaveAttribute('aria-describedby', why.id);
    fireEvent.click(button);
    fireEvent.submit(screen.getByTestId('library-metric-form'));
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('control: a known type is editable and saves', () => {
    const onSubmit = renderForm('count');
    expect(screen.queryByTestId('library-metric-unknown-why')).toBeNull();
    expect(screen.getByTestId('library-metric-type')).toHaveValue('count');
    fireEvent.change(screen.getByTestId('library-metric-name'), { target: { value: 'Orders per user' } });
    fireEvent.click(screen.getByTestId('library-metric-submit'));
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ name: 'Orders per user', metric_type: 'count' });
  });
});
