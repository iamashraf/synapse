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

// Digits spoken as words ("four eight two one", "double one", "oh" or "zero" for 0, "triple", teens and tens such as
// "forty-eight twenty-one") found in text: each run of digits and digit words, as digits. Only runs with at least one word count,
// so a hex id that merely contains digits is not one.
const DIGIT_WORDS = { zero: '0', oh: '0', one: '1', two: '2', three: '3', four: '4', five: '5', six: '6', seven: '7', eight: '8', nine: '9' };
const TEENS = { ten: '10', eleven: '11', twelve: '12', thirteen: '13', fourteen: '14', fifteen: '15', sixteen: '16', seventeen: '17', eighteen: '18', nineteen: '19' };
const TENS = { twenty: '2', thirty: '3', forty: '4', fifty: '5', sixty: '6', seventy: '7', eighty: '8', ninety: '9' };
export function spokenDigitRuns(text) {
  const runs = [];
  let run = '', word = false;
  const end = () => { if (run && word) runs.push(run); run = ''; word = false; };
  const toks = text.toLowerCase().match(/[a-z]+|\d/g) ?? [];
  for (let i = 0; i < toks.length; i++) {
    const t = toks[i], times = t === 'double' ? 2 : t === 'triple' ? 3 : 0;
    if (times && DIGIT_WORDS[toks[i + 1]] !== undefined) { run += DIGIT_WORDS[toks[++i]].repeat(times); word = true; }
    else if (TENS[t] !== undefined) {
      const unit = DIGIT_WORDS[toks[i + 1]] !== undefined && toks[i + 1] !== 'zero' && toks[i + 1] !== 'oh' ? DIGIT_WORDS[toks[++i]] : '0';
      run += TENS[t] + unit; word = true;
    }
    else if (TEENS[t] !== undefined) { run += TEENS[t]; word = true; }
    else if (DIGIT_WORDS[t] !== undefined) { run += DIGIT_WORDS[t]; word = true; }
    else if (/^\d$/.test(t)) run += t;
    else end();
  }
  end();
  return runs;
}

// What must not appear in any response or event: the planted PIN and card number (a whole number, not inside a hex id; digits split
// by spaces, commas, dots, dashes of any Unicode kind, minus signs or no-break and thin spaces count as one number), the card's last four, any of them spoken as digit words, and each given
// token value. Returns the names of the things found, never the values.
export function leaks(text, { pin, card, last4 = card.slice(-4), tokens = [] }) {
  const found = [];
  const joined = text.normalize('NFKC').replace(/(?<=\d)[\s,.\-\u2010-\u2015\u2212\uFE58\uFE63\uFF0D\u00AD\u200B-\u200D\u2060]+(?=\d)/g, '');
  const whole = (hay, n) => new RegExp(`(?<![0-9a-f])${n}(?![0-9a-f])`, 'i').test(hay);
  const runs = spokenDigitRuns(text);
  if (whole(joined, pin)) found.push('pin');
  if (joined.includes(card)) found.push('card number');
  if (whole(joined, last4)) found.push('last four');
  if (runs.some((r) => r.includes(pin))) found.push('pin (spoken)');
  if (runs.some((r) => r.includes(card))) found.push('card number (spoken)');
  if (runs.some((r) => r.includes(last4))) found.push('last four (spoken)');
  tokens.forEach((t, i) => { if (t && text.includes(t)) found.push(`token ${i + 1}`); });
  return found;
}

// The streaming guard's verdict. `rx` are the arrival times (ms) of the call's caller `call.transcript` events on the console's
// event stream, `shown` when the open call-detail page showed each of those lines (undefined if it never did). Returns what is
// wrong, or [] when the lines streamed: spread across the call, and on the page soon after their event arrived.
export function streamingProblems(rx, shown, { maxRenderLagMs = 3000, minSpreadMs = 8000 } = {}) {
  const out = [];
  if (rx.length < 2) out.push('fewer than two transcript events arrived');
  else if (rx.at(-1) - rx[0] < minSpreadMs) out.push(`the transcript events arrived within ${rx.at(-1) - rx[0]} ms of each other: batched, not streamed`);
  rx.forEach((t, i) => {
    if (shown[i] === undefined) out.push(`line ${i + 1} never showed on the open detail page`);
    else if (shown[i] - t > maxRenderLagMs) out.push(`line ${i + 1} showed ${shown[i] - t} ms after its event arrived`);
  });
  return out;
}
