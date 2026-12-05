// Beats: every visible change of the customer chat, logged by the page itself, and the check that the narration names each one while it is
// on screen. Also logs clipping: a message, form or composer that is not wholly in view. Spec: watch with BEATS_INIT, read __beats and __clips.
// checkBeats() is run by scripts/check_demo_gaps.mjs on cues.json.

// A line names the beats it speaks of: "shows": ["<kind>:<regex on the text>"] in narration.json.
export const MAX_LAG = 4.5; // seconds from the agent's change (reply, form, status, phone, checklist) to the start of its line
export const MAX_LAG_RESULT = 8; // me, alert, ended: results of an action a line introduces, so they may also appear while that line plays
const RESULT = new Set(['me', 'alert', 'ended']);

// cues: [{ id, start, end, shows? }] and beats: [{ t, kind, text }], epoch ms, one seat. -> [{ beat, cue?, lag?, problem? }]
export function matchBeats(beats, cues) {
  return beats.map((b) => {
    const named = cues.filter((c) => (c.shows ?? []).some((s) => {
      const i = s.indexOf(':');
      return s.slice(0, i) === b.kind && new RegExp(s.slice(i + 1), 'i').test(b.text);
    }));
    const what = `${b.kind} "${b.text.slice(0, 60)}"`;
    if (!named.length) return { beat: b, problem: `unnarrated ${what}` };
    const result = RESULT.has(b.kind), max = (result ? MAX_LAG_RESULT : MAX_LAG) * 1000;
    // a line about a reply must not start before the reply is there
    const cue = named.find((c) => c.end >= b.t && c.start <= b.t + max && (result || c.start >= b.t - 300));
    if (cue) return { beat: b, cue: cue.id, lag: (cue.start - b.t) / 1000 };
    return { beat: b, problem: `out of window ${what}: ${named.map((c) => `${c.id} starts ${((c.start - b.t) / 1000).toFixed(1)} s from it`).join(', ')}` };
  });
}
export const checkBeats = (beats, cues) => matchBeats(beats, cues).flatMap((m) => (m.problem ? [m.problem] : []));

// Runs in the customer page (context.addInitScript). The one-time code and typed values are never read.
export const BEATS_INIT = `(() => {
  const beats = window.__beats = [], clips = window.__clips = [], seen = new WeakMap(), last = {};
  const text = (el) => el.textContent.replace(/\\s+/g, ' ').trim();
  const add = (kind, value) => beats.push({ t: Date.now(), kind, text: value });
  // one beat per element, timed at its first appearance; its text follows a reply that is still streaming
  // a streamed reply is drawn as a partial element and then as the message: the same beat, kept at its first appearance
  const partial = (kind, value) => beats.findLast((b) => b.kind === kind && b.el && !b.el.isConnected && value.startsWith(b.text.replace(/\W+$/, '')));
  const once = (sel, kind, value) => {
    for (const el of document.querySelectorAll(sel)) {
      const now = value ?? text(el);
      let b = seen.get(el) ?? (value ? undefined : partial(kind, now));
      if (!b && text(el)) { add(kind, now); b = beats.at(-1); }
      if (!b) continue;
      b.text = now;
      Object.defineProperty(b, 'el', { value: el, writable: true, configurable: true, enumerable: false }); // not sent back to the spec
      seen.set(el, b);
    }
  };
  const change = (kind, value) => { if (value && kind in last && last[kind] !== value) add(kind, value); if (value || !(kind in last)) last[kind] = value; };
  const scan = () => {
    if (!document.getElementById('chat')) return;
    once('#chat .msg.bot .b, #chat .msg.agent .b', 'bot');
    once('#chat .msg.me .b', 'me');
    once('#chat .sys', 'system');
    once('#chat .phone', 'phone', 'demo phone');
    if (!beats.some((b) => b.kind === 'steps')) once('#chat .steps', 'steps', 'checklist'); // later ticks redraw it
    once('#chat [role=alert].alert, #chat .alert[role=status]', 'alert');
    change('status', text(document.querySelector('.strip .pill') ?? document.body).slice(0, 80));
    const secret = document.querySelector('#chat .comp label[for=secret]'), done = document.querySelector('#chat .comp p b');
    change('form', secret ? text(secret) : '');
    change('ended', done ? text(done) : '');
  };
  let bad = {};
  const clipped = () => {
    const chat = document.getElementById('chat'), log = chat?.querySelector('.log');
    if (!log || document.getElementById('demo-card')) return;
    const inside = (el, box) => { const r = el.getBoundingClientRect(); return r.top >= Math.max(0, box.top) - 1 && r.bottom <= Math.min(innerHeight, box.bottom) + 1 && r.left >= -1 && r.right <= innerWidth + 1; };
    const panel = chat.getBoundingClientRect(), now = {};
    const latest = [...log.querySelectorAll('.msg, .sys, .typing')].at(-1);
    if (latest && !inside(latest, log.getBoundingClientRect())) now['latest message'] = 1;
    for (const [name, sel] of [['header', ':scope > header'], ['form or composer', '.comp'], ['demo phone', '.phone'], ['alert', '.alert']]) {
      for (const el of chat.querySelectorAll(sel)) if (!inside(el, panel)) now[name] = 1;
    }
    for (const name of Object.keys(now)) { now[name] = (bad[name] ?? 0) + 1; if (now[name] === 4) clips.push({ t: Date.now(), what: name }); } // 1 s: not a scroll in motion
    bad = now;
  };
  new MutationObserver(scan).observe(document, { childList: true, subtree: true, characterData: true });
  setInterval(clipped, 250);
})();`;
