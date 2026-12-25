import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { FlagSafetyConfig, NIL_CONFIG_ID, READ_ONLY_REASON } from '@/components/admin/safety/FlagSafetyConfig';
import { apiFetch, ApiError } from '@/services/api';
import type { FlagSafetyConfig as StoredConfig } from '@/types/safety';

jest.mock('@/services/api', () => ({
  ...jest.requireActual('@/services/api'),
  apiFetch: jest.fn(),
}));

const mockedApiFetch = apiFetch as jest.MockedFunction<typeof apiFetch>;
const CONFIG_PATH = '/api/v1/safety/feature-flags/flag-1/config';

function config(overrides: Partial<StoredConfig> = {}): StoredConfig {
  return {
    id: 'cfg-1',
    feature_flag_id: 'flag-1',
    enabled: true,
    metrics: {
      error_rate: { warning_threshold: 0.02, critical_threshold: 0.05, comparison_type: 'greater_than' },
    },
    rollback_percentage: 10,
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
    ...overrides,
  };
}

/** GET answers `stored`; POST answers `onPost(body)`. Returns the POST calls' bodies. */
function install(stored: StoredConfig, onPost?: (body: Record<string, unknown>) => unknown) {
  mockedApiFetch.mockImplementation((async (path: string, options: { method?: string; json?: unknown } = {}) => {
    expect(path).toBe(CONFIG_PATH);
    if ((options.method ?? 'GET') === 'GET') return stored;
    if (onPost) return onPost(options.json as Record<string, unknown>);
    return { ...stored, ...(options.json as object) };
  }) as unknown as typeof apiFetch);
}

const posts = () =>
  mockedApiFetch.mock.calls.filter(([, o]) => (o as { method?: string } | undefined)?.method === 'POST');
const postBody = (n = 0) => (posts()[n][1] as { json: Record<string, unknown> }).json;

function change(testId: string, value: string) {
  fireEvent.change(screen.getByTestId(testId), { target: { value } });
}

beforeEach(() => {
  mockedApiFetch.mockReset();
});

describe('FlagSafetyConfig', () => {
  it('a superuser saves: only the changed fields go, the answer is shown', async () => {
    const p95 = { warning_threshold: 500, critical_threshold: 1000, comparison_type: 'greater_than' };
    install(
      config({ metrics: { error_rate: config().metrics.error_rate, p95_latency: p95 } }),
      // The server's answer differs from the edit (it stored 0.075).
      () => ({
        ...config(),
        metrics: {
          error_rate: { warning_threshold: 0.02, critical_threshold: 0.075, comparison_type: 'greater_than' },
          p95_latency: p95,
        },
      }),
    );
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    change('safety-config-error_rate-critical', '0.08');
    fireEvent.click(screen.getByTestId('safety-config-save'));

    await waitFor(() => expect(posts()).toHaveLength(1));
    // `metrics` replaces the stored map, so the unchanged metric goes too; the unchanged top-level fields are left out.
    expect(postBody()).toEqual({
      metrics: {
        error_rate: { warning_threshold: 0.02, critical_threshold: 0.08, comparison_type: 'greater_than' },
        p95_latency: p95,
      },
    });
    expect(await screen.findByText('Saved.')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Saved.');
    // Re-rendered from the response, not from the edit.
    expect(screen.getByTestId('safety-config-error_rate-critical')).toHaveValue('0.075');
    expect(screen.getByTestId('safety-config-p95_latency-critical')).toHaveValue('1000');
  });

  it('a stored metric named __proto__ is kept on save', async () => {
    const stored = JSON.parse(
      '{"error_rate":{"warning_threshold":0.02,"critical_threshold":0.05,"comparison_type":"greater_than"},' +
        '"__proto__":{"warning_threshold":1,"critical_threshold":2,"comparison_type":"greater_than"}}',
    );
    install(config({ metrics: stored }));
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    change('safety-config-error_rate-critical', '0.09');
    fireEvent.click(screen.getByTestId('safety-config-save'));
    await waitFor(() => expect(posts()).toHaveLength(1));
    const sent = postBody().metrics as Record<string, unknown>;
    expect(Object.keys(sent).sort()).toEqual(['__proto__', 'error_rate']);
  });

  it('a superuser saves the rollback percentage as a number', async () => {
    install(config());
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    change('safety-config-rollback', '0');
    fireEvent.click(screen.getByTestId('safety-config-save'));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(postBody()).toEqual({ rollback_percentage: 0 });
    expect(screen.getByText(/0 turns the flag off for every user, targeting-rule matches included/)).toBeInTheDocument();
  });

  it('a rollback percentage outside 0 to 100 is refused before it is sent', async () => {
    install(config());
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    change('safety-config-rollback', '150');
    fireEvent.click(screen.getByTestId('safety-config-save'));
    expect(await screen.findByTestId('safety-config-rollback-error')).toHaveTextContent('0 to 100');
    expect(posts()).toHaveLength(0);
  });

  it('a viewer reads: the same data, nothing to edit, the reason, and no save', async () => {
    install(config());
    render(<FlagSafetyConfig flagId="flag-1" canEdit={false} />);
    expect(await screen.findByTestId('safety-config-read-only')).toHaveTextContent(READ_ONLY_REASON);
    expect(screen.getByTestId('safety-config-error_rate-critical')).toHaveValue('0.05');
    expect(screen.getByTestId('safety-config-error_rate-critical')).toBeDisabled();
    expect(screen.getByTestId('safety-config-rollback')).toBeDisabled();
    expect(screen.getByTestId('safety-config-enabled')).toBeDisabled();
    expect(screen.queryByTestId('safety-config-save')).not.toBeInTheDocument();
    // Not even a forced submit sends anything.
    fireEvent.submit(screen.getByTestId('safety-config-editor'));
    expect(posts()).toHaveLength(0);
  });

  it('a flag on the global defaults says so, and a flag with its own configuration does not', async () => {
    install(config({ id: NIL_CONFIG_ID }));
    const first = render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    expect(await screen.findByTestId('safety-config-defaults')).toHaveTextContent(
      'This flag has no safety configuration of its own; it is checked against the global defaults',
    );
    expect(screen.getByRole('link', { name: 'global defaults' })).toHaveAttribute('href', '/admin/safety');
    expect(screen.queryByTestId('safety-config-own')).not.toBeInTheDocument();
    first.unmount();

    install(config());
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    expect(await screen.findByTestId('safety-config-own')).toBeInTheDocument();
    expect(screen.queryByTestId('safety-config-defaults')).not.toBeInTheDocument();
  });

  it('a flag on the global defaults sends every field on its first save', async () => {
    install(config({ id: NIL_CONFIG_ID }));
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    fireEvent.click(screen.getByTestId('safety-config-save'));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(Object.keys(postBody()).sort()).toEqual(['enabled', 'metrics', 'rollback_percentage']);
  });

  it('an unknown metric name is shown as not measured, kept on save, and never offered', async () => {
    const odd = { warning_threshold: 1, critical_threshold: 2, comparison_type: 'greater_than' };
    install(config({ metrics: { error_rate: config().metrics.error_rate, conversion_rate: odd } }));
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    const note = await screen.findByTestId('safety-config-unmeasured');
    expect(note).toHaveTextContent('conversion_rate');
    expect(note).toHaveTextContent('not measured');
    expect(screen.queryByTestId('safety-config-row-conversion_rate')).not.toBeInTheDocument();

    change('safety-config-error_rate-critical', '0.09');
    fireEvent.click(screen.getByTestId('safety-config-save'));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect((postBody().metrics as Record<string, unknown>).conversion_rate).toEqual(odd);
  });

  it('a refused value is shown at its field and the edit is kept', async () => {
    // The shape FastAPI answers: loc starts with "body".
    const refused = new ApiError({
      status: 422,
      detail: [
        {
          type: 'less_than_equal',
          loc: ['body', 'metrics', 'error_rate', 'critical_threshold'],
          msg: 'Input should be a finite number',
        },
      ],
    });
    install(config(), () => {
      throw refused;
    });
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    change('safety-config-error_rate-critical', '0.5');
    fireEvent.click(screen.getByTestId('safety-config-save'));

    const error = await screen.findByTestId('safety-config-error_rate-critical-error');
    expect(error).toHaveTextContent('Input should be a finite number');
    expect(screen.getByTestId('safety-config-error_rate-critical')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('safety-config-error_rate-critical').getAttribute('aria-describedby')).toContain(error.id);
    expect(screen.getByTestId('safety-config-error_rate-critical')).toHaveValue('0.5');
    expect(screen.queryByTestId('safety-config-error')).not.toBeInTheDocument();
  });

  it('a 422 at the rollback percentage, and one that fits no field, are placed apart', async () => {
    install(config(), () => {
      throw new ApiError({
        status: 422,
        detail: [
          { type: 'x', loc: ['body', 'rollback_percentage'], msg: 'Input should be less than or equal to 100' },
          { type: 'x', loc: ['body', 'something_else'], msg: 'Not understood' },
        ],
      });
    });
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    change('safety-config-rollback', '5');
    fireEvent.click(screen.getByTestId('safety-config-save'));
    expect(await screen.findByTestId('safety-config-rollback-error')).toHaveTextContent('less than or equal to 100');
    expect(screen.getByTestId('safety-config-error')).toHaveTextContent('Not understood');
  });

  it('a 403 is shown above the form and the edit is kept', async () => {
    install(config(), () => {
      throw new ApiError({ status: 403, detail: 'The user does not have enough privileges' });
    });
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    await screen.findByTestId('safety-config-save');
    change('safety-config-rollback', '7');
    fireEvent.click(screen.getByTestId('safety-config-save'));
    expect(await screen.findByTestId('safety-config-error')).toHaveTextContent('does not have enough privileges');
    expect(screen.getByTestId('safety-config-rollback')).toHaveValue(7);
    expect(screen.getByTestId('safety-config-save')).not.toBeDisabled();
    expect(screen.queryByTestId('safety-config-rollback-error')).not.toBeInTheDocument();
  });

  describe('the Comparison select (#2614)', () => {
    it('shows labels, offers the same stored values, and keeps room for the longest label', async () => {
      install(config());
      render(<FlagSafetyConfig flagId="flag-1" canEdit />);
      const select = (await screen.findByTestId('safety-config-error_rate-comparison')) as HTMLSelectElement;
      expect(Array.from(select.options).map((o) => [o.value, o.text])).toEqual([
        ['greater_than', 'greater than'],
        ['less_than', 'less than'],
        ['equal_to', 'equal to'],
      ]);
      expect(select.selectedOptions[0].text).toBe('greater than');
      // The third column (Comparison) is never narrower than 10rem: at 1440 px it was 121 px and
      // cut "greater_than" to "greater_tha".
      expect(screen.getByTestId('safety-config-grid-error_rate').className).toContain('minmax(10rem,1fr)');
    });

    it.each([
      ['less_than', 'less than'],
      ['equal_to', 'equal to'],
    ])('choosing the option for %s ("%s") saves the stored value, as before', async (stored, label) => {
      install(config());
      render(<FlagSafetyConfig flagId="flag-1" canEdit />);
      const select = (await screen.findByTestId('safety-config-error_rate-comparison')) as HTMLSelectElement;
      fireEvent.change(select, { target: { value: stored } });
      expect(select.selectedOptions[0].text).toBe(label);
      fireEvent.click(screen.getByTestId('safety-config-save'));
      await waitFor(() => expect(posts()).toHaveLength(1));
      expect(postBody().metrics).toEqual({
        error_rate: { warning_threshold: 0.02, critical_threshold: 0.05, comparison_type: stored },
      });
    });

    it('a stored value the page has no label for is shown as stored, and kept on save', async () => {
      const odd = { warning_threshold: 0.02, critical_threshold: 0.05, comparison_type: 'not_equal' };
      install(config({ metrics: { error_rate: odd } }));
      render(<FlagSafetyConfig flagId="flag-1" canEdit />);
      const select = (await screen.findByTestId('safety-config-error_rate-comparison')) as HTMLSelectElement;
      expect(select.selectedOptions[0]).toHaveProperty('text', 'not_equal');
      change('safety-config-error_rate-critical', '0.09');
      fireEvent.click(screen.getByTestId('safety-config-save'));
      await waitFor(() => expect(posts()).toHaveLength(1));
      expect((postBody().metrics as Record<string, { comparison_type: string }>).error_rate.comparison_type).toBe(
        'not_equal',
      );
    });
  });

  it('shows a failed load with a way to try again', async () => {
    mockedApiFetch.mockRejectedValueOnce(new ApiError({ status: 500, detail: 'down' }));
    render(<FlagSafetyConfig flagId="flag-1" canEdit />);
    expect(await screen.findByTestId('safety-config-load-error')).toHaveTextContent('down');
    expect(screen.getByTestId('safety-config-editor')).toBeInTheDocument();
  });
});
