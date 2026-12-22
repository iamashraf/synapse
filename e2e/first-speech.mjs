// First-speech measurement: scripted spoken calls against the running stack (test posture), pass/fail on how soon the agent speaks.
// Usage: node first-speech.mjs --label before|after [--calls 10] [--slow-s N]     node first-speech.mjs --compare <a>.json <b>.json
// Exit codes: 0 pass, 1 fail, 2 inconclusive or setup error. Makes live Claude requests (about 4 turns per call); not part of the suite.
import { execFileSync } from 'node:child_process';
import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { loadavg } from 'node:os';
import { ROOT, openCall, say, speechBounds, state, synth, synthPaused, waitQuiet } from './lib/caller.mjs';
import { clearSuiteMemory } from './lib/stack.mjs';
import { THRESHOLDS, compare, splitTurn, summarize, verdict } from './lib/first-speech.mjs';
import { creds, endUnended, keypadVerify, parseTurnMetrics, resetBank, serviceLogs, stackStatus, workerContainers } from './lib/flow.mjs';

const OUT = `${ROOT}/results/first-speech`;
const ENV_KEYS = ['TTS_STREAM', 'SPEECH_STREAM_TTS', 'SPEECH_MIN_SENTENCE_LEN', 'SPEECH_FIRST_CHUNK_CHARS', 'STT_MODEL', 'SPEECH_ENDPOINTING', 'SPEECH_ENDPOINT_MIN', 'SPEECH_ENDPOINT_MAX',
  'SPEECH_DIGIT_PACE', 'SPEECH_DIGIT_MIN', 'SPEECH_DIGIT_MAX', 'SPEECH_DIGIT_WINDOW', 'SPEECH_FILLER_VARIANTS', 'SPEECH_FILLER_DELAY', 'SPEECH_VOICE'];
const METRICS = ['transcription_delay', 'end_of_turn_delay', 'llm_node_ttft', 'tts_node_ttfb'];
const LINES = { content: 'What can you help me with today?', yesno: 'Is this Synapse?', tool: 'Am I verified yet?', prime: 'I need help with my card.', slow: 'Which cards do I have?' };
const PAUSED = ['Can you tell me', 'what your name is?'];

const arg = (name) => { const i = process.argv.indexOf(name); return i < 0 ? null : process.argv[i + 1]; };
const fmt = (x) => (x == null ? '-' : x.toFixed(2));
const show = (r) => { for (const c of r.checks) console.log(`${c.status.padEnd(12)} ${c.name.padEnd(14)} value ${fmt(c.value)} limit ${fmt(c.limit)}`); console.log(`overall: ${r.overall}`); };
const exitCode = (o) => ({ pass: 0, fail: 1 })[o] ?? 2;

if (process.argv.includes('--compare')) {
  const [a, b] = process.argv.slice(process.argv.indexOf('--compare') + 1).map((f) => JSON.parse(readFileSync(f, 'utf8')).summary);
  const r = compare(a, b);
  show(r);
  process.exit(exitCode(r.overall));
}

const label = arg('--label'), calls = Number(arg('--calls') ?? 10), slowS = arg('--slow-s') == null ? null : Number(arg('--slow-s'));
if (!['before', 'after'].includes(label) || !(calls >= 1) || (slowS != null && !(slowS > 0 && slowS <= 10))) { console.error('usage: node first-speech.mjs --label before|after [--calls N] [--slow-s N] | --compare a.json b.json\n--slow-s adds a slow-tool turn: start the stack with TEST_READ_DELAY=N (STACK_MTLS=1 stack.sh up --test) and the same N here'); process.exit(2); }

// One scripted turn: say the wav, then wait up to 8 s (page clock) for the agent's audio. Gap = first "on" after the end of the caller's speech.
async function turn(page, kind, wav, slow = null) {
  const bounds = speechBounds(wav), t = await say(page, wav), end = t.start + bounds.offsetMs;
  const row = { turn: kind, gapS: null, hang: false, cutIn: false };
  let on = null;
  try {
    const h = await page.waitForFunction((e) => window.__synapse.audio.find(([x, s]) => s === 'on' && x > e)?.[0] ?? false, end,
      { timeout: Math.max(500, end + (THRESHOLDS.hangS + (slow ?? 0)) * 1000 - Date.now()), polling: 50 });
    on = await h.jsonValue();
  } catch { row.hang = true; return row; }
  row.gapS = (on - end) / 1000;
  const s = await state(page);
  row.cutIn = s.audio.some(([x, st]) => st === 'on' && x > t.start && x < end); // the agent spoke before the caller's line ended
  await waitQuiet(page, t.start);
  if (slow != null) Object.assign(row, splitTurn((await state(page)).audio, end, slow)); // gapS stays the first audio; answerGap leaves the filler out
  return row;
}

async function oneCall(wavs, c) {
  const rows = [], clickAt = Date.now(); // Node clock before openCall: includes the browser start
  const call = await openCall();
  const mine = { callId: call.call.call_id, rows };
  try {
    const { page } = call;
    try { await waitQuiet(page, 0, [], 30000); } catch { rows.push({ turn: 'greeting', gapS: null, hang: true, cutIn: false }); return mine; }
    const s = await state(page);
    const joined = s.seen.find(([, agents]) => agents.length)?.[0], on = s.audio.find(([, st]) => st === 'on')?.[0];
    rows.push({ turn: 'greeting', gapS: joined && on ? (on - joined) / 1000 : null, hang: false, cutIn: false, clickToAudioS: on ? (on - clickAt) / 1000 : null });
    const turns = [['content', wavs.content], ['yesno', wavs.yesno], ['tool', wavs.tool], ['paused', wavs.paused]];
    if (slowS != null) turns.push(['prime', wavs.prime], ['slow', wavs.slow]);  // prime: the hand-off to the card team happens here, so its line is not heard in the slow turn
    for (const [kind, wav] of turns) {
      if (kind === 'tool' && !(await keypadVerify(page, c)).verified) throw new Error('keypad verify failed');
      const r = await turn(page, kind, wav, kind === 'slow' ? slowS : null);
      rows.push(r);
      if (r.hang) break; // the agent is not answering: end the call
    }
  } finally {
    await call.context.close();
    rmSync(call.profile, { recursive: true, force: true });
    await endUnended([call.call]);
  }
  return mine;
}

function serverSplit(ids) {
  try {
    const lines = serviceLogs('agent').split('\n').filter((l) => l.includes('turn_metrics') && ids.some((id) => l.includes(id)));
    const m = parseTurnMetrics(lines);
    return { turns: m.length, ...Object.fromEntries(METRICS.map((k) => [k, summarize(m.map((x) => x[k]).filter(Number.isFinite)).p50])) };
  } catch (e) { return { unavailable: `agent logs not readable: ${e.message}` }; }
}

function environment() {
  try {
    const env = JSON.parse(execFileSync('podman', ['inspect', '--format', '{{json .Config.Env}}', workerContainers()[0]], { encoding: 'utf8', timeout: 30000 }));
    return Object.fromEntries(ENV_KEYS.map((k) => [k, env.find((e) => e.startsWith(`${k}=`))?.slice(k.length + 1) ?? 'not set']));
  } catch { return 'not visible'; }
}

let wavs, c;
try {
  const s = stackStatus();
  if (!s.ok) throw new Error(`start the stack with STACK_MTLS=1 scripts/stack.sh up --test\n${s.text}`);
  await resetBank();
  clearSuiteMemory('C1002');
  wavs = { content: synth(LINES.content), yesno: synth(LINES.yesno), tool: synth(LINES.tool), paused: synthPaused(PAUSED, 600), ...(slowS != null ? { prime: synth(LINES.prime), slow: synth(LINES.slow) } : {}) };
  c = creds('C1002');
} catch (e) { console.error(`setup error: ${e.message}`); process.exit(2); }

const load = loadavg()[0], started = new Date(), perCall = [], errors = [];
for (let i = 0; i < calls; i++) {
  try { perCall.push(await oneCall(wavs, c)); } catch (e) { errors.push(`call ${i + 1}: ${e.message}`); }
}
const rows = perCall.flatMap((p, i) => p.rows.map((r) => ({ call: i + 1, callId: p.callId, ...r })));
const gaps = (kinds) => rows.filter((r) => kinds.includes(r.turn) && r.gapS != null).map((r) => r.gapS);
const slowRows = rows.filter((r) => r.turn === 'slow' && r.answerGap != null);
const measures = { greeting: gaps(['greeting']), content: gaps(['content', 'yesno']), tool: gaps(['tool']), slow: slowRows.map((r) => r.answerGap - slowS), hangs: rows.filter((r) => r.hang).length, cutIns: rows.filter((r) => r.turn === 'paused' && r.cutIn).length };
const summary = { greeting: summarize(measures.greeting), content: summarize(measures.content), tool: summarize(measures.tool), paused: summarize(gaps(['paused'])), slow: summarize(measures.slow), fillerFired: slowRows.length ? slowRows.filter((r) => r.fillerFired).length / slowRows.length : null, slowS, hangs: measures.hangs, cutIns: measures.cutIns };
const result = verdict(measures, { load });
const report = { label, startedUtc: started.toISOString(), load1m: load, calls, environment: environment(), errors, summary, serverP50S: serverSplit(perCall.map((p) => p.callId)), verdict: result, rows };
mkdirSync(OUT, { recursive: true });
const file = `${OUT}/${label}-${started.toISOString().replace(/[:.]/g, '-')}.json`;
writeFileSync(file, JSON.stringify(report, null, 1));

console.log(`load ${fmt(load)}, ${perCall.length}/${calls} calls, errors: ${errors.length ? errors.join('; ') : 'none'}`);
for (const k of ['greeting', 'content', 'tool', 'paused', ...(slowS != null ? ['slow'] : [])]) console.log(`${k.padEnd(9)} n=${summary[k].n} p50=${fmt(summary[k].p50)} p95=${fmt(summary[k].p95)} max=${fmt(summary[k].max)}`);
if (slowS != null) console.log(`slow: answerGap minus the ${slowS}s tool delay, filler excluded; filler fired in ${fmt(summary.fillerFired)} of slow turns (not gated)`);
console.log(`hangs ${summary.hangs}, cut-ins ${summary.cutIns}; server p50 ${JSON.stringify(report.serverP50S)}`);
show(result);
console.log(`saved ${file}`);
process.exit(exitCode(result.overall));
