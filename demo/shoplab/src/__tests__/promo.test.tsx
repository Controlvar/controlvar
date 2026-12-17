import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import type { NextApiRequest, NextApiResponse } from 'next';
import PromoPage from '@/pages/promo';
import PromoRedesignPage from '@/pages/promo-b';
import newsletter from '@/pages/api/newsletter';
import { trackEventMock } from '@/__mocks__/controlvar-sdk';

const ADDRESS = 'reader@example.org';
const SERVER_KEY = 'server-key-sentinel';
const saved = { ...process.env };
let fetchMock: jest.Mock;
let unexpected: unknown[];

function answer(status: number, json: unknown): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => json } as unknown as Response;
}

beforeEach(() => {
  unexpected = [];
  // A call no test set up fails the test (afterEach), whatever the code does with it.
  fetchMock = jest.fn(async (...args: unknown[]) => {
    unexpected.push(args);
    throw new Error('fetch is not mocked here');
  });
  global.fetch = fetchMock as unknown as typeof fetch;
  trackEventMock.mockClear();
});

afterEach(() => {
  process.env = { ...saved };
  expect(unexpected).toEqual([]);
});

function deferred() {
  let resolve: (value: Response) => void = () => undefined;
  const promise = new Promise<Response>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function subscribe() {
  fireEvent.change(screen.getByLabelText('Email address'), { target: { value: ADDRESS } });
  fireEvent.click(screen.getByRole('button', { name: 'Subscribe' }));
}

describe('the landing pages', () => {
  it('the landing page shows the offer, then the signup box', () => {
    render(<PromoPage />);
    const page = screen.getByTestId('promo-control');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    const offer = screen.getByRole('heading', { level: 1 });
    const box = screen.getByTestId('newsletter-signup');
    expect(page).toContainElement(box);
    expect(offer.compareDocumentPosition(box) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(page.querySelector('img, a[href^="http"]')).toBeNull();
  });

  it('the redesign shows the signup box first', () => {
    render(<PromoRedesignPage />);
    const page = screen.getByTestId('promo-redesign');
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    const box = screen.getByTestId('newsletter-signup');
    const offer = page.querySelector('section:not([data-testid])') as Element;
    expect(box.compareDocumentPosition(offer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(page.querySelector('img, a[href^="http"]')).toBeNull();
  });

  it('neither page sends an SDK event', () => {
    render(<PromoPage />);
    render(<PromoRedesignPage />);
    expect(trackEventMock).not.toHaveBeenCalled();
  });
});

describe('the signup box', () => {
  it('sends no body, so the typed address is in no request, and thanks the visitor', async () => {
    const pending = deferred();
    fetchMock.mockImplementationOnce(() => pending.promise);
    render(<PromoPage />);
    expect(screen.getByLabelText('Email address')).toHaveAttribute('type', 'email');
    expect(screen.getByLabelText('Email address')).toBeRequired();
    subscribe();
    expect(screen.getByRole('button', { name: 'Subscribe' })).toBeDisabled();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]).toEqual(['/api/newsletter', { method: 'POST', credentials: 'same-origin' }]);
    expect(JSON.stringify(fetchMock.mock.calls)).not.toContain(ADDRESS);
    await act(async () => pending.resolve(answer(200, { counted: true })));
    expect(screen.getByRole('status')).toHaveTextContent('Thanks for subscribing.');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says so when the signup did not go through', async () => {
    fetchMock.mockImplementationOnce(async () => answer(502, { error: 'not recorded' }));
    render(<PromoRedesignPage />);
    await act(async () => subscribe());
    expect(screen.getByRole('alert')).toHaveTextContent('That did not go through');
    expect(screen.getByRole('button', { name: 'Subscribe' })).toBeEnabled();
    fetchMock.mockImplementationOnce(async () => {
      throw new Error('offline');
    });
    await act(async () => subscribe());
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });

  it('says the address stays in the browser', () => {
    render(<PromoPage />);
    expect(screen.getByTestId('newsletter-signup')).toHaveTextContent('your address stays in this browser');
  });
});

interface Sent {
  status: number;
  headers: Record<string, string>;
  json: unknown;
}

function call(method: string, cookie?: string, body?: unknown): Promise<Sent> {
  const sent: Sent = { status: 0, headers: {}, json: undefined };
  const res = {
    setHeader(name: string, value: string) {
      sent.headers[name.toLowerCase()] = value;
      return res;
    },
    status(code: number) {
      sent.status = code;
      return res;
    },
    json(value: unknown) {
      sent.json = value;
      return res;
    },
  };
  const req = { method, headers: cookie === undefined ? {} : { cookie }, body, query: {} };
  return newsletter(req as unknown as NextApiRequest, res as unknown as NextApiResponse).then(() => sent);
}

describe('the newsletter route', () => {
  beforeEach(() => {
    process.env.CONTROLVAR_SERVER_API_KEY = SERVER_KEY;
  });

  it("counts the signup for the landing page test with the cookie's id, the key only in X-API-Key", async () => {
    fetchMock.mockImplementationOnce(async () => answer(201, { event_name: 'newsletter_signup', variant_id: 'v2' }));
    const sent = await call('POST', 'a=1; controlvar_uid=visitor-1', { email: ADDRESS, user_id: 'someone-else' });
    expect(sent.status).toBe(200);
    expect(sent.json).toEqual({ counted: true });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('http://localhost:8000/api/v1/tracking/track');
    expect(init.method).toBe('POST');
    expect(init.headers['X-API-Key']).toBe(SERVER_KEY);
    expect(JSON.parse(init.body)).toEqual({
      event_type: 'newsletter_signup',
      user_id: 'visitor-1',
      experiment_key: 'shoplab_landing_page',
    });
    expect(init.body).not.toContain(SERVER_KEY);
    expect(url).not.toContain(SERVER_KEY);
    expect(JSON.stringify(fetchMock.mock.calls)).not.toContain(ADDRESS);
    expect(JSON.stringify(fetchMock.mock.calls)).not.toContain('someone-else');
  });

  it('answers counted false when the API counts the signup for no variant', async () => {
    fetchMock.mockImplementationOnce(async () => answer(201, { event_name: 'newsletter_signup', variant_id: null }));
    expect((await call('POST', 'controlvar_uid=visitor-1')).json).toEqual({ counted: false });
  });

  it('answers 405 to another method and sends nothing', async () => {
    for (const method of ['GET', 'PUT', 'DELETE']) {
      const sent = await call(method, 'controlvar_uid=visitor-1');
      expect(sent.status).toBe(405);
      expect(sent.headers.allow).toBe('POST');
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('answers 400 without a usable visitor id and sends nothing', async () => {
    for (const cookie of [undefined, '', 'other=1', 'controlvar_uid=', `controlvar_uid=${'x'.repeat(256)}`, 'controlvar_uid=a\u0001b']) {
      const sent = await call('POST', cookie, { user_id: 'visitor-from-the-body' });
      expect(sent.status).toBe(400);
      expect(sent.json).toEqual({ error: 'no visitor id' });
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('answers 503 without the server key and sends nothing', async () => {
    delete process.env.CONTROLVAR_SERVER_API_KEY;
    const sent = await call('POST', 'controlvar_uid=visitor-1');
    expect(sent.status).toBe(503);
    expect(sent.json).toEqual({ error: 'not configured' });
    process.env.CONTROLVAR_SERVER_API_KEY = '';
    expect((await call('POST', 'controlvar_uid=visitor-1')).status).toBe(503);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('answers 502 when the API does not record it, echoing nothing it said', async () => {
    fetchMock.mockImplementationOnce(async () => answer(429, { detail: 'slow down visitor-1' }));
    fetchMock.mockImplementationOnce(async () => {
      throw new Error('unreachable');
    });
    for (let i = 0; i < 2; i += 1) {
      const sent = await call('POST', 'controlvar_uid=visitor-1');
      expect(sent.status).toBe(502);
      expect(sent.json).toEqual({ error: 'not recorded' });
    }
  });
});
