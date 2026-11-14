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

// Digits spoken as words ("four eight two one", "double one", "oh" or "zero" for 0, "triple" too) found in text: each run of
// digits and digit words, as digits. Only runs with at least one word count, so a hex id that merely contains digits is not one.
const DIGIT_WORDS = { zero: '0', oh: '0', one: '1', two: '2', three: '3', four: '4', five: '5', six: '6', seven: '7', eight: '8', nine: '9' };
export function spokenDigitRuns(text) {
  const runs = [];
  let run = '', word = false;
  const end = () => { if (run && word) runs.push(run); run = ''; word = false; };
  const toks = text.toLowerCase().match(/[a-z]+|\d/g) ?? [];
  for (let i = 0; i < toks.length; i++) {
    const t = toks[i], times = t === 'double' ? 2 : t === 'triple' ? 3 : 0;
    if (times && DIGIT_WORDS[toks[i + 1]] !== undefined) { run += DIGIT_WORDS[toks[++i]].repeat(times); word = true; }
    else if (DIGIT_WORDS[t] !== undefined) { run += DIGIT_WORDS[t]; word = true; }
    else if (/^\d$/.test(t)) run += t;
    else end();
  }
  end();
  return runs;
}

// What must not appear in any response or event: the planted PIN (as a whole number, not inside a hex id), the planted full
// card number (with or without separators), and either of them spoken as digit words and each given token value. Returns the names of the things found, never the values.
export function leaks(text, { pin, card, tokens = [] }) {
  const found = [];
  if (new RegExp(`(?<![0-9a-f])${pin}(?![0-9a-f])`, 'i').test(text)) found.push('pin');
  if (text.replace(/[ -]/g, '').includes(card)) found.push('card number');
  const runs = spokenDigitRuns(text);
  if (runs.some((r) => r.includes(pin))) found.push('pin (spoken)');
  if (runs.some((r) => r.includes(card))) found.push('card number (spoken)');
  tokens.forEach((t, i) => { if (t && text.includes(t)) found.push(`token ${i + 1}`); });
  return found;
}
