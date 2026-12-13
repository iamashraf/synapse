// One headless voice call on a dialed line (a studio binding's number): greeting, caller turns spoken by TTS, hang up.
// Usage: node line-call.mjs +15550100020 "first question" ["second" ...]   Exit 0: the agent answered every turn, 1 failed, 2 stack not up.
import { readFileSync, rmSync } from 'node:fs';
import { request } from 'playwright';
import { OUT, ROOT, openCall, waitQuiet, say, synth } from './lib/caller.mjs';
import { CONSOLE } from './lib/console-auth.mjs';
import { endUnended, hangUp, stackStatus } from './lib/flow.mjs';

const [number, ...turns] = process.argv.slice(2);
if (!/^\+[1-9][0-9]{6,14}$/.test(number ?? '') || !turns.length) { console.error('usage: node line-call.mjs +NUMBER "turn" ...'); process.exit(2); }
const s = stackStatus();
if (!s.ok) { console.error(`the stack is not up\n${s.text}`); process.exit(2); }
// the call page POSTs /calls with no body (the default line); this init script adds the dialed number
const init = `(() => { const f = window.fetch; window.fetch = (u, o) => (u === '/calls' && o && o.method === 'POST')
  ? f(u, { ...o, headers: { 'content-type': 'application/json' }, body: JSON.stringify({ to_number: ${JSON.stringify(number)} }) }) : f(u, o); })();`;
const wavs = turns.map(synth);
// the transcript, read as the seeded operator (scripts/seed staff): the demo roster the other e2e callers read is not made on a fresh stack
const op = readFileSync(`${ROOT}/.secrets/seed/console.env`, 'utf8').split('[operator]')[1].split('\n').map((l) => l.split('\t')).find((t) => t[0] === 'user');
const api = await request.newContext();
const signed = await api.post(`${CONSOLE}/api/login`, { data: { username: op[1], password: op[2].trim() }, headers: { origin: new URL(CONSOLE).origin } });
if (signed.status() !== 204) { console.error(`console sign-in answered ${signed.status()}`); process.exit(2); }
const said = async (id) => ((await (await api.get(`${CONSOLE}/api/calls/${id}`)).json()).transcript ?? []).filter((x) => x.who === 'agent').map((x) => x.text);
let session, code = 1;
try {
  session = await openCall({ init });
  await waitQuiet(session.page, 0, [], 60000);
  for (const [i, wav] of wavs.entries()) {
    const before = (await said(session.call.call_id)).length;
    const { end } = await say(session.page, wav);
    await waitQuiet(session.page, end, [], 90000);
    // a filler ("Let me have a look") can end before the answer starts: wait until no new agent line for 5 s (at most 40 s)
    let n = -1, still = 0;
    for (let t = 0; t < 40 && still < 5; t++) {
      await new Promise((r) => setTimeout(r, 1000));
      const m = (await said(session.call.call_id)).length;
      still = m === n && m > before ? still + 1 : 0; n = m;
    }
    await waitQuiet(session.page, 0, [], 30000);
    const reply = (await said(session.call.call_id)).slice(before).join(' ');
    console.log(`caller: ${turns[i]}\nagent: ${reply || '(no reply)'}`);
    if (!reply) throw new Error(`no reply to turn ${i + 1}`);
  }
  await hangUp(session.page);
  console.log(`line call passed: call ${session.call.call_id}`);
  code = 0;
} catch (e) {
  console.error(`line call failed: ${e.message}`);
} finally {
  if (session?.call) await endUnended([session.call]);
  await session?.context.close();
  await api.dispose();
  rmSync(`${OUT}/profile`, { recursive: true, force: true });
}
process.exit(code);
