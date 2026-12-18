/**
 * ShopLab's proxy (what Next.js 16 calls middleware): splits the landing page, /promo,
 * by a split URL test. Each visitor is sent to their variant's page or served /promo, as
 * src/lib/server/splitUrl.ts decides, and only within ShopLab's own origin. It runs on
 * ShopLab's server with the server's API key (src/lib/server/controlvar.ts); without
 * one, /promo is served unsplit.
 */
import { NextResponse, type NextRequest } from 'next/server';
import { API_URL } from '@/lib/env';
import { serverApiKey } from '@/lib/server/controlvar';
import { createSplitter, fetchHttp, type SplitAnswer, type SplitRequest, type Splitter } from '@/lib/server/splitUrl';

let splitter: Splitter | null = null;

function shared(): Splitter {
  if (splitter === null) {
    splitter = createSplitter({
      apiUrl: API_URL,
      apiKey: serverApiKey(),
      http: fetchHttp,
      clock: () => performance.now() / 1000,
      newId: () => crypto.randomUUID(),
      log: (line) => console.warn(line),
    });
  }
  return splitter;
}

function splitRequest(request: NextRequest): SplitRequest {
  const headers = request.headers;
  const purpose = `${headers.get('sec-purpose') ?? ''}${headers.get('purpose') ?? ''}`;
  return {
    method: request.method,
    protocol: request.nextUrl.protocol,
    host: headers.get('host') ?? '',
    path: request.nextUrl.pathname,
    query: request.nextUrl.search.slice(1),
    cookie: headers.get('cookie') ?? '',
    userAgent: headers.get('user-agent'),
    prefetch: purpose.toLowerCase().includes('prefetch'),
    dataRequest: headers.has('x-nextjs-data'),
  };
}

function response(answer: SplitAnswer): NextResponse {
  if (answer.status === 302) {
    return new NextResponse(null, { status: 302, headers: answer.headers });
  }
  const next = NextResponse.next();
  if (answer.entry) next.headers.set('Cache-Control', 'private');
  for (const [name, value] of answer.headers) next.headers.append(name, value);
  return next;
}

export async function proxy(request: NextRequest): Promise<NextResponse> {
  try {
    return response(await shared().answer(splitRequest(request)));
  } catch {
    console.warn('split_url_failed status=error');
    return NextResponse.next();
  }
}

export const config = {
  matcher: ['/promo'],
};
