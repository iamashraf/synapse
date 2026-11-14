// The console side of the demo-1 acceptance: parsing the gateway's server-sent events, and finding what must never reach the browser.

// Parses an SSE text stream into events. A block is "id:", "event:" and "data:" lines ended by a blank line; comments
// (": ping") and the "retry:" line are skipped. `data` is parsed as JSON when it is JSON. Returns the events and the unfinished tail.
export function parseSse(text) {
  const blocks = text.split(/\r?\n\r?\n/);
  const rest = blocks.pop() ?? '';
  const events = [];
  for (const b of blocks) {
    const ev = { id: null, event: 'message', data: null };
    const data = [];
    for (const line of b.split(/\r?\n/)) {
      if (!line || line.startsWith(':') || line.startsWith('retry:')) continue;
      const i = line.indexOf(':'), k = i < 0 ? line : line.slice(0, i), v = i < 0 ? '' : line.slice(i + 1).replace(/^ /, '');
      if (k === 'id') ev.id = v;
      else if (k === 'event') ev.event = v;
      else if (k === 'data') data.push(v);
    }
    if (!data.length && ev.event === 'message') continue;
    const raw = data.join('\n');
    try { ev.data = JSON.parse(raw); } catch { ev.data = raw; }
    events.push(ev);
  }
  return { events, rest };
}

// What must not appear in any response or event: the planted PIN (as a whole number, not inside a hex id), the planted full
// card number (with or without separators) and each given token value. Returns the names of the things found, never the values.
export function leaks(text, { pin, card, tokens = [] }) {
  const found = [];
  if (new RegExp(`(?<![0-9a-f])${pin}(?![0-9a-f])`, 'i').test(text)) found.push('pin');
  if (text.replace(/[ -]/g, '').includes(card)) found.push('card number');
  tokens.forEach((t, i) => { if (t && text.includes(t)) found.push(`token ${i + 1}`); });
  return found;
}
