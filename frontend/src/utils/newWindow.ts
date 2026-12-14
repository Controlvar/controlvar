/**
 * A new window whose address is not known when the user clicks (#1545): it is
 * opened empty during the click, because a browser may block a window opened
 * later, and then sent to its address or closed.
 */

/** An empty new window, opened now; null when the browser blocked it. */
export function openEmptyWindow(): Window | null {
  const win = window.open('', '_blank');
  if (!win) return null;
  win.opener = null;
  return win;
}

/**
 * Sends `win` to `url`, through a link in the window's own page, and answers
 * true. A `url` that is not an http or https address is not sent: the answer
 * is false and the window is left as it is.
 */
export function sendWindow(win: Window, url: string): boolean {
  let protocol: string;
  try {
    protocol = new URL(url).protocol;
  } catch {
    return false;
  }
  if (protocol !== 'http:' && protocol !== 'https:') return false;
  try {
    const link = win.document.createElement('a');
    link.href = url;
    link.rel = 'noopener noreferrer';
    win.document.body.appendChild(link);
    link.click();
  } catch {
    win.location.replace(url);
  }
  return true;
}
