import React from 'react';
import table from '@/content/home-quotes.json';
import { docsUrl } from '@/services/docs';
import { CodeLine } from '@/components/homepage/CodeLine';

/**
 * A homepage sentence that quotes a docs page, rendered from
 * `content/home-quotes.json` (#1459 SPEC A).
 *
 * The words live in that table, not here, so the page and the two tests that
 * hold the words to docs/ (`tests/content/home-quotes.test.tsx` and its Python
 * reader, which runs on a docs-only pull request) read the same thing. To
 * change a quoted sentence, change its row, and the page it quotes if the page
 * is what moved.
 */

/**
 * The docs pages a quote may link, each a `docsUrl` call with a literal page.
 * `docs-links.test.ts` checks only such calls, and refuses any other, so a
 * link built from a row's `page` would be a link nothing checks. A quote that
 * links a page missing here does not render: it throws. (This comment names
 * no call of its own: the scan reads comments too.)
 */
const LINKS: Readonly<Record<string, string>> = {
  'self-hosting/aws-install': docsUrl('self-hosting/aws-install'),
  'api/warehouse-analytics': docsUrl('api/warehouse-analytics'),
};

type Part = string | { link: string; page: string };
const ROWS: ReadonlyArray<{ id: string; parts?: Part[]; code?: string[] }> = table.quotes;

/**
 * A sentence renders as a `<span>`; a code row (lines of a docs page's code
 * block) as a `<code>` of its lines, for a `<pre>` to hold. Each line is a
 * `CodeLine`: when the `<pre>` wraps, it breaks only at a space or right after
 * a `(`, and the rest of the line is indented under its start. The `code`
 * element's `textContent` is the table's lines joined by newlines.
 */
export function Quote({ id }: { id: string }) {
  const row = ROWS.find((q) => q.id === id);
  if (!row) {
    throw new Error(`content/home-quotes.json has no quote with the id ${id}`);
  }
  if (row.code) {
    const lines = row.code;
    return (
      <code data-quote={id}>
        {lines.map((line, i) => (
          <CodeLine key={i} text={line} last={i === lines.length - 1} />
        ))}
      </code>
    );
  }
  if (!row.parts) {
    throw new Error(`the quote ${id} has neither parts nor code`);
  }
  return (
    <span data-quote={id}>
      {row.parts.map((part, i) => {
        if (typeof part === 'string') {
          return <React.Fragment key={i}>{part}</React.Fragment>;
        }
        if (!Object.prototype.hasOwnProperty.call(LINKS, part.page)) {
          throw new Error(`the quote ${id} links docs/${part.page}.md, which Quote's LINKS does not list`);
        }
        return (
          <a key={i} href={LINKS[part.page]} className="text-blue-700 underline">
            {part.link}
          </a>
        );
      })}
    </span>
  );
}
