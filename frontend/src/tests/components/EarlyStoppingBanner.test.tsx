import React from 'react';
import { render, screen, within } from '@testing-library/react';
import colors from 'tailwindcss/colors';
import { EarlyStoppingBanner } from '@/components/results/Sequential/EarlyStoppingBanner';
import { ConfidenceSequence, MSPRTResult } from '@/types/sequential';

const mockMSPRT: MSPRTResult = {
  lambda_ratio: 25.42,
  always_valid_p_value: 0.0394,
  can_stop: true,
  evidence_strength: 'strong_for_effect',
  boundary: 20.0,
};

// 10% -> 13% and 10% -> 7% at 10,000 users per arm, alpha 0.05, tau^2 0.001
// (run_sequential_analysis): both stop_for_effect / strong_for_effect, with
// confidence sequences 0.0157 to 0.0443 and -0.0427 to -0.0173 -- opposite
// sides of zero, and not mirror images, because the variance is larger at 13%.
const CS_UP: ConfidenceSequence = {
  lower: 0.0157,
  upper: 0.0443,
  width: 0.0287,
  sample_size: 20000,
};
const CS_DOWN: ConfidenceSequence = {
  lower: -0.0427,
  upper: -0.0173,
  width: 0.0253,
  sample_size: 20000,
};
const CS_STRADDLE: ConfidenceSequence = {
  lower: -0.0105,
  upper: 0.0105,
  width: 0.021,
  sample_size: 20000,
};

describe('EarlyStoppingBanner', () => {
  it('renders the banner with data-testid', () => {
    render(
      <EarlyStoppingBanner msprtResult={mockMSPRT} recommendedAction="stop_for_effect" />
    );
    expect(screen.getByTestId('early-stopping-banner')).toBeInTheDocument();
  });

  it('shows green banner for stop_for_effect when the variant is better', () => {
    render(
      <EarlyStoppingBanner
        msprtResult={mockMSPRT}
        recommendedAction="stop_for_effect"
        confidenceSequence={CS_UP}
        lowerIsBetter={false}
      />
    );
    const banner = screen.getByTestId('early-stopping-banner');
    expect(banner.className).toContain('bg-green-50');
    expect(screen.getByTestId('action-label')).toHaveTextContent(
      /ready to stop/i
    );
  });

  it('shows amber banner for stop_for_futility', () => {
    render(
      <EarlyStoppingBanner msprtResult={mockMSPRT} recommendedAction="stop_for_futility" />
    );
    const banner = screen.getByTestId('early-stopping-banner');
    expect(banner.className).toContain('bg-amber-50');
    expect(screen.getByTestId('action-label')).toHaveTextContent(
      /consider stopping/i
    );
  });

  it('shows blue banner for continue', () => {
    render(
      <EarlyStoppingBanner msprtResult={mockMSPRT} recommendedAction="continue" />
    );
    const banner = screen.getByTestId('early-stopping-banner');
    expect(banner.className).toContain('bg-blue-50');
    expect(screen.getByTestId('action-label')).toHaveTextContent(
      /continue testing/i
    );
  });

  it('displays lambda ratio and boundary', () => {
    render(
      <EarlyStoppingBanner msprtResult={mockMSPRT} recommendedAction="stop_for_effect" />
    );
    const lambda = screen.getByTestId('lambda-display');
    expect(lambda).toHaveTextContent('25.42');
    expect(lambda).toHaveTextContent('20.0');
  });

  it('displays evidence detail with p-value', () => {
    render(
      <EarlyStoppingBanner msprtResult={mockMSPRT} recommendedAction="stop_for_effect" />
    );
    const detail = screen.getByTestId('evidence-detail');
    expect(detail).toHaveTextContent(/strong evidence for effect/i);
    expect(detail).toHaveTextContent('0.0394');
  });

  it('renders without msprtResult (null)', () => {
    render(
      <EarlyStoppingBanner msprtResult={null} recommendedAction="continue" />
    );
    expect(screen.getByTestId('early-stopping-banner')).toBeInTheDocument();
    expect(screen.getByTestId('action-label')).toHaveTextContent(
      /continue testing/i
    );
    expect(screen.queryByTestId('lambda-display')).not.toBeInTheDocument();
    expect(screen.queryByTestId('evidence-detail')).not.toBeInTheDocument();
  });

  it('has correct aria role', () => {
    render(
      <EarlyStoppingBanner msprtResult={mockMSPRT} recommendedAction="continue" />
    );
    expect(screen.getByRole('status')).toBeInTheDocument();
  });

  // #1147: the mSPRT is two-sided, so stop_for_effect fires for a variant that
  // is worse as readily as for one that is better. The banner says which.
  describe('stop_for_effect follows the direction of the change (#1147)', () => {
    const banner = (
      confidenceSequence: ConfidenceSequence | null,
      lowerIsBetter?: boolean
    ) =>
      render(
        <EarlyStoppingBanner
          msprtResult={mockMSPRT}
          recommendedAction="stop_for_effect"
          confidenceSequence={confidenceSequence}
          lowerIsBetter={lowerIsBetter}
        />
      );

    it('a higher-is-better metric with a worse variant (10% -> 7%) shows harm, not ship', () => {
      banner(CS_DOWN, false);
      const el = screen.getByTestId('early-stopping-banner');
      const label = screen.getByTestId('action-label');
      expect(label).not.toHaveTextContent(/ready to stop/i);
      expect(label).not.toHaveTextContent(/significant effect detected/i);
      expect(el.className).not.toContain('bg-green-50');
      expect(el.className).toContain('bg-red-50');
      expect(label).toHaveTextContent(/significantly worse/i);
      expect(el).toHaveAttribute('data-direction', 'worse');
      // Words as well as colour.
      expect(screen.getByTestId('action-detail')).toHaveTextContent(/do not ship/i);
    });

    it('a higher-is-better metric with a better variant (10% -> 13%) shows ready to stop', () => {
      banner(CS_UP, false);
      const el = screen.getByTestId('early-stopping-banner');
      expect(el).toHaveAttribute('data-direction', 'better');
      expect(el.className).toContain('bg-green-50');
      expect(screen.getByTestId('action-label')).toHaveTextContent(
        /ready to stop.*significantly better/i
      );
      expect(screen.queryByTestId('action-detail')).not.toBeInTheDocument();
    });

    it('a lower-is-better metric (bounce, latency) with a negative difference shows success', () => {
      banner(CS_DOWN, true);
      const el = screen.getByTestId('early-stopping-banner');
      expect(el).toHaveAttribute('data-direction', 'better');
      expect(el.className).toContain('bg-green-50');
      expect(screen.getByTestId('action-label')).toHaveTextContent(/ready to stop/i);
    });

    it('a lower-is-better metric with a positive difference shows harm', () => {
      banner(CS_UP, true);
      const el = screen.getByTestId('early-stopping-banner');
      expect(screen.getByTestId('action-label')).not.toHaveTextContent(/ready to stop/i);
      expect(el.className).toContain('bg-red-50');
      expect(screen.getByTestId('action-label')).toHaveTextContent(/significantly worse/i);
      expect(el).toHaveAttribute('data-direction', 'worse');
    });

    it('a confidence sequence that straddles zero shows a neutral message', () => {
      banner(CS_STRADDLE, false);
      const el = screen.getByTestId('early-stopping-banner');
      expect(el).toHaveAttribute('data-direction', 'unclear');
      expect(el.className).toContain('bg-slate-50');
      expect(el.className).not.toContain('bg-green-50');
      expect(el.className).not.toContain('bg-red-50');
      expect(screen.getByTestId('action-label')).toHaveTextContent(/direction unclear/i);
      expect(screen.getByTestId('action-label')).not.toHaveTextContent(/ready to stop/i);
    });

    it.each([
      ['a bound at exactly zero', { ...CS_UP, lower: 0 }],
      ['a missing confidence sequence', null],
    ])('%s is neutral, not a ship message', (_label, cs) => {
      banner(cs, false);
      expect(screen.getByTestId('early-stopping-banner')).toHaveAttribute(
        'data-direction',
        'unclear'
      );
      expect(screen.getByTestId('action-label')).not.toHaveTextContent(/ready to stop/i);
    });

    it('does not guess when it cannot tell whether higher or lower is better', () => {
      banner(CS_DOWN, undefined);
      const el = screen.getByTestId('early-stopping-banner');
      expect(el).toHaveAttribute('data-direction', 'unknown');
      expect(el.className).toContain('bg-slate-50');
      expect(screen.getByTestId('action-label')).toHaveTextContent(/direction unknown/i);
      expect(screen.getByTestId('action-label')).not.toHaveTextContent(/ready to stop/i);
      expect(screen.getByTestId('action-detail')).toHaveTextContent(/not a conversion/i);
      expect(screen.getByTestId('action-detail')).toHaveTextContent(/share of users/i);
    });

    it('leaves the other actions as they were, whatever the direction', () => {
      render(
        <EarlyStoppingBanner
          msprtResult={mockMSPRT}
          recommendedAction="continue"
          confidenceSequence={CS_DOWN}
          lowerIsBetter={false}
        />
      );
      const el = screen.getByTestId('early-stopping-banner');
      expect(el.className).toContain('bg-blue-50');
      expect(el).not.toHaveAttribute('data-direction');
      expect(screen.getByTestId('action-label')).toHaveTextContent(/continue testing/i);
    });
  });
});

/**
 * The banner's small secondary text, the evidence line and the lambda ratio's
 * caption, meets WCAG AA's 4.5:1 on the banner's tint in every banner. Both
 * were the banner's colour at 80% and 70% opacity, which axe measured under
 * 4.5:1 on the green banner. jsdom computes no styles, so the colours are read
 * from the Tailwind classes and Tailwind's palette: a line's colour is the
 * nearest `text-<colour>-<shade>` above it, faded by every `opacity-<n>` on the
 * way up to the banner, over the banner's `bg-<colour>-<shade>`. The dashboard
 * has no dark theme (nothing here has a `dark:` class), so this one pair is the
 * pair in either colour scheme; a `dark:` class would need its own pair here.
 */
describe('the secondary text meets 4.5:1 on every banner', () => {
  const palette = colors as unknown as Record<string, Record<string, string>>;
  const rgb = (hex: string) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const channel = (c: number) => {
    const s = c / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  const luminance = ([r, g, b]: number[]) => 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
  const contrast = (a: number[], b: number[]) => {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const shade = (el: Element, prefix: 'text' | 'bg') =>
    Array.from(el.classList)
      .map((c) => new RegExp(`^${prefix}-([a-z]+)-(\\d+)$`).exec(c))
      .find((m): m is RegExpExecArray => m !== null);

  /** The line's colour as drawn (faded by every opacity up to the banner) and the banner's tint. */
  function drawn(line: HTMLElement, banner: HTMLElement): { fg: number[]; bg: number[] } {
    const bgClass = shade(banner, 'bg');
    if (!bgClass) throw new Error(`the banner has no bg-<colour>-<shade>: ${banner.className}`);
    const bg = rgb(palette[bgClass[1]][bgClass[2]]);
    let text: number[] | null = null;
    let opacity = 1;
    for (let el: HTMLElement | null = line; el; el = el.parentElement) {
      for (const c of Array.from(el.classList)) {
        const m = /^opacity-(\d+)$/.exec(c);
        if (m) opacity *= Number(m[1]) / 100;
      }
      const t = shade(el, 'text');
      if (!text && t) text = rgb(palette[t[1]][t[2]]);
      if (el === banner) break;
    }
    if (!text) throw new Error(`no text colour above "${line.textContent}"`);
    const fg = (text as number[]).map((c, i) => c * opacity + bg[i] * (1 - opacity));
    return { fg, bg };
  }

  const BANNERS: Array<[string, Omit<React.ComponentProps<typeof EarlyStoppingBanner>, 'msprtResult'>]> = [
    ['better (green)', { recommendedAction: 'stop_for_effect', confidenceSequence: CS_UP, lowerIsBetter: false }],
    ['worse (red)', { recommendedAction: 'stop_for_effect', confidenceSequence: CS_DOWN, lowerIsBetter: false }],
    ['direction unclear (slate)', { recommendedAction: 'stop_for_effect', confidenceSequence: CS_STRADDLE, lowerIsBetter: false }],
    ['direction unknown (slate)', { recommendedAction: 'stop_for_effect', confidenceSequence: CS_UP }],
    ['futility (amber)', { recommendedAction: 'stop_for_futility' }],
    ['continue (blue)', { recommendedAction: 'continue' }],
  ];

  it.each(BANNERS)('%s', (_, props) => {
    render(<EarlyStoppingBanner msprtResult={mockMSPRT} {...props} />);
    const banner = screen.getByTestId('early-stopping-banner');
    expect(banner.outerHTML).not.toMatch(/\bdark:/);
    const lines = [
      screen.getByTestId('evidence-detail'),
      within(screen.getByTestId('lambda-display')).getByText(/^Lambda ratio/),
    ];
    const under = lines
      .map((line) => {
        const { fg, bg } = drawn(line, banner);
        return { text: line.textContent, ratio: Math.floor(contrast(fg, bg) * 100) / 100 };
      })
      .filter((l) => l.ratio < 4.5)
      .map((l) => `${l.text}: ${l.ratio}:1`);
    expect(under).toEqual([]);
  });
});
