// Demo explain-and-operate: ONE call (call1 of ai-agent-handles-a-call) followed by ONE id through the call page, Explain, Langfuse,
// the audit trail and the operator pages. Observation only: no call, no chat, no model request ($0 spend). Live only. Needs DEMO_CONFIRM=1.
// Seats, each one page load in this order: console (call page and Explain), langfuse, audit, operator (a terminal page: real commands on a
// backup copy of call-state's signed chain), operate (Quality and LLM cost). Commands run off camera first; the live chain is never touched.
// Langfuse is shared with the sibling project tenant: only /project/synapse/... pages. Its accessible names are third party: UNVERIFIED from source.
// Lines marked B2b need the graph engine wired into calls. A BLOCKER is a gap no field can show: written to blockers.json, never narrated.
import { readFileSync, writeFileSync, existsSync, cpSync, rmSync } from 'node:fs';
import { test, expect, signIn, CONSOLE, FIXTURES, ARTIFACTS } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { card, chapterCard } from './cards.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { MASK_IDS, together, fact } from './cx-voice.mjs';
import { getJson } from './sv-lib.mjs';
import { signInLangfuse, sh, tidy, term, chainFromBackup, rowOfCall, reviewIndex } from './explain-and-operate-lib.mjs';

const ID = 'explain-and-operate';
const REPO = process.env.DEMO_REPO ?? new URL('../..', import.meta.url).pathname.replace(/\/$/, '');
const PY = process.env.DEMO_PY ?? `${REPO}/.venv/bin/python`;
const KEYS = `${REPO}/.secrets/audit/callstate`; // read in place by the verifier, never copied or printed
const VERIFY = new URL('../../scripts/audit_verify.py', import.meta.url).pathname; // this checkout's verifier: DEMO_REPO may run an older one
const BACKUPS = process.env.DEMO_BACKUP_ROOT ?? `${REPO}/results/backups`;
const CALLS = `${ARTIFACTS}/graph-demo-calls.json`;
const LANGFUSE = process.env.DEMO_LANGFUSE ?? 'https://127.0.0.1:3000';
const LF_USER = process.env.DEMO_LANGFUSE_USER ?? 'admin@synapse.local';
const LF_PASSWORD_FILE = process.env.DEMO_LANGFUSE_PASSWORD_FILE ?? `${REPO}/.secrets/langfuse/admin_password`;
const BLOCKERS = {
  'B-ENGINE': 'no console screen shows that call-state ran the graph: "Flow engine" still reads the worker\'s FLOW_ENGINE (direct|langgraph); only Explain\'s API graph rows prove it',
  'B-WHO': 'no console screen names the approver on the call: Explain\'s API graph rows do (by.who); the Audit log names the approver by review id, not by call',
  'B-TIMELINE': 'no tool arguments or results, no cost per node; tool latency on a screen only for connector tools (tool.call span)',
  'B-APPROVER': 'Explain names the prompt version, not who approved it or when',
  'B-MEMSRC': 'memory is counts only (facts, open_items)',
  'B-AUDIT-ID': 'the Audit log has no call column or call filter; call-state\'s action rows (freeze_card) are not listed there; Verify chain checks the worker tools chain only',
  'B-OPTEL': 'no console screen shows operator telemetry (spans and metrics are in Jaeger and a scrape endpoint)',
};

test(`${ID} one call by one id: call page, Explain, Langfuse, audit, operate`, async ({ kase }) => {
  test.setTimeout(20 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: live only; this demo reads a recorded call, Langfuse and a backup.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this reads the live console and signs in to the shared Langfuse. Set DEMO_CONFIRM=1.');
  if (!existsSync(CALLS)) throw new Error(`refused: ${CALLS} is missing. Run ai-agent-handles-a-call first.`);
  const callId = JSON.parse(readFileSync(CALLS, 'utf8')).call1;
  if (!/^[0-9a-f]{32}$/.test(callId ?? '')) throw new Error(`refused: no call1 id in ${CALLS}`);
  if (!existsSync(LF_PASSWORD_FILE)) throw new Error(`missing the Langfuse password file (set DEMO_LANGFUSE_PASSWORD_FILE): ${LF_PASSWORD_FILE}`);
  const absent = [PY, KEYS].filter((p) => !existsSync(p));
  if (absent.length || sh('command -v jq perl').code !== 0) throw new Error(`refused: the offline check needs jq, perl, ${PY} and ${KEYS}. Set DEMO_REPO to the main checkout.`);
  const ref6 = callId.slice(-6);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const opts = { dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 };
  const mark = async (p) => { await p.evaluate(() => { document.body.style.paddingBottom = '64px'; }); await demoTag(p); };
  const missing = [];
  let ch = 0;
  const seat = async (name) => {
    const s = await kase.open(name, { initScript: MASK_IDS });
    s.page.setDefaultTimeout(30000);
    return s;
  };
  const consoleSeat = async (name, path) => {
    const s = await seat(name);
    await signIn(s.context, 'supervisor');
    await s.page.goto(`${CONSOLE}${path}`);
    await mark(s.page);
    await s.page.bringToFront();
    const n = narrator(kase, lines, { page: s.page, seat: name, ...opts });
    await n.marker();
    return { ...s, n };
  };
  const nav = (p, name) => p.getByRole('navigation', { name: 'Main' }).getByRole('link', { name, exact: true });

  try {
    // ---- seat 1: the call page and Explain
    const con = await consoleSeat('console', `/wall/${callId}`);
    const s = con.page, ns = con.n;
    const api = (path) => getJson(con.context, CONSOLE, path);
    const detail = await api(`/api/calls/${callId}`);
    expect(detail.state, 'call1 has ended').toBe('ended');
    expect(detail.trace_url, 'the call has a trace link').toMatch(/\/project\/synapse\/traces\/[0-9a-f]{32}$/);
    // checked before anything is narrated, so a missing backup stops the take at once
    const chain = chainFromBackup(BACKUPS, detail.ended_at);
    if (!chain) throw new Error(`refused: no backup under ${BACKUPS} newer than call1. Run scripts/backup.sh (README, owner steps).`);
    // call-state writes to the callstate/ subfolder; a check from the volume root must reach its rows
    const root = chain.replace(/\/callstate$/, '');
    const rootCheck = sh(`"${PY}" "${VERIFY}" verify --log-dir "${root}" --key-dir "$KEYS"`, { env: { KEYS } });
    expect(rootCheck.out, `no rows verified from ${root}: audit_verify.py did not reach call-state's callstate/ chain`).toMatch(/^ok rows=[1-9]/m);
    const ex = await api(`/api/calls/${callId}/explain`);
    const graph = ex.graph ?? []; // B2b: call-state's node records (no console screen renders them)
    expect.soft(graph.length, 'call-state ran the graph').toBeGreaterThan(0);
    expect.soft(graph.some((x) => x.node === 'order_review__wait' && x.status === 'done' && x.by?.kind === 'staff' && x.by.who), 'the approval names the staff member').toBe(true);
    const agentNodes = graph.filter((x) => x.agent);
    expect.soft(agentNodes.length > 0 && agentNodes.every((x) => x.prompt?.prompt_version && typeof x.duration_ms === 'number'), 'agent nodes carry prompt version and duration').toBe(true);
    expect.soft(graph.some((x) => x.tool === 'freeze_card'), 'the freeze node names its tool').toBe(true);

    await test.step('1 the call by its id', async () => {
      await card(s, { title: 'One call, one id', subtitle: 'The call from the second demo, followed through every record. Synthetic data.', tag: 'Demo data' }, { n: ns, say: ['cold', 'title'] });
      await chapterCard(s, ns, { num: ++ch, title: 'The call', subtitle: 'Opened by its id' }, { ms: 2400 });
      await expect(s.getByTestId('call-detail-ended')).toBeVisible();
      const path = s.getByRole('list', { name: 'Path taken' });
      await expect(path.getByTestId('call-detail-path-item').first()).toBeVisible();
      expect.soft(detail.flow, 'the call ended in the second flow').toMatch(/^general_line/); // B2b
      await ns.point('path', path, { hold: 2200 });
      const actions = s.getByRole('region', { name: 'Account actions' });
      await expect(actions.locator('[data-testid="call-actions-row"][data-action="freeze_card"]')).toContainText('Done');
      await ns.point('actions', actions, { hold: 2200 });
      const refusals = s.getByTestId('call-refusals');
      await expect(refusals.getByTestId('call-refusals-row').first()).toBeVisible();
      await ns.point('refusals', refusals, { hold: 2000 });
      const tid = fact(s, 'Trace id'), open = s.getByRole('link', { name: 'Open trace' });
      await expect(open).toBeVisible();
      await tid.dt.evaluate((el) => el.scrollIntoView({ block: 'center' }));
      await ns.point('trace-id', together(tid.dt, tid.dd, open), { hold: 2000, pad: 2 });
    });

    await test.step('2 explain each reply', async () => {
      await chapterCard(s, ns, { num: ++ch, title: 'Explain each reply', subtitle: 'What went in, what was allowed, what it cost' }, { ms: 2400 });
      const table = s.getByRole('table', { name: 'Turns to explain' });
      await expect(table).toBeVisible();
      await ns.point('table', table, { hold: 2500 });
      const dialog = s.getByRole('dialog');
      // open the reply that holds the data, point at its section; when no reply holds it, say nothing and record the gap
      const why = async (cue, section, has) => {
        const turn = ex.turns.find(has);
        if (!turn) { missing.push(`Explain: no reply with ${cue}`); return; }
        const row = s.locator(`[data-testid="call-explain-row"][data-seq="${turn.seq ?? 'after'}"]`);
        await row.getByRole('button', { name: /^(Why the AI replied as it did at |What happened after the last reply)/ }).click();
        await clearPointer(s);
        const region = dialog.getByRole('region', { name: section });
        await region.scrollIntoViewIfNeeded();
        await ns.point(cue, region, { hold: 2000 });
        await dialog.getByRole('button', { name: 'Close' }).click();
      };
      const decided = (re) => (t) => t.decisions.some((d) => re.test(`${d.action} ${d.reason ?? ''}`));
      await why('prompt', 'Prompt in use', (t) => t.prompt?.version != null); // B2b for graph moves
      await why('steps', 'Flow steps', (t) => t.steps.some((x) => x.event)); // B2b
      await why('policy', 'Checks and actions', (t) => t.decisions.some((d) => d.policy_sha256));
      await why('guard', 'Checks and actions', decided(/^guard_flag/));
      await why('worker', 'Agent worker', (t) => t.worker.some((w) => w.action === 'tools.call' || w.action === 'turn.model'));
      await why('knowledge', 'Knowledge used', (t) => (t.grounding?.sources?.length ?? 0) > 0);
      await why('timing', 'Timings', (t) => t.timing?.llm_ttft_s?.length > 0);
      await why('whole', 'For the whole call', () => true);
      const cost = s.getByRole('region', { name: 'LLM cost' });
      await expect(cost.getByRole('table', { name: 'Cost by role' })).toBeVisible();
      await cost.evaluate((el) => { el.style.scrollMarginTop = '64px'; el.scrollIntoView({ block: 'start' }); });
      await ns.point('cost-call', cost, { hold: 2500 });
      // the post-call reviewer has only a candidate prompt (status no_prompt): a missing review is an expected gap, never narrated
      if (ex.review?.status !== 'ok') missing.push(`Explain: no post-call review (expected: the reviewer prompt is a candidate; status ${ex.review?.status ?? 'none'})`);
      for (const [cue, testid] of [['observers', 'explain-observers'], ...(ex.review?.status === 'ok' ? [['post-review', 'explain-review']] : [])]) {
        const box = s.getByTestId(testid);
        if (await box.count()) { await box.scrollIntoViewIfNeeded(); await ns.point(cue, box, { hold: 2500 }); } else missing.push(`Explain: no ${testid}`);
      }
      await kase.shot(s, '01-explain');
    });

    // ---- seat 2: Langfuse
    const lf = await seat('langfuse');
    const l = lf.page;
    await signInLangfuse(l, expect, { base: LANGFUSE, user: LF_USER, passwordFile: LF_PASSWORD_FILE });
    const sessionUrl = `${LANGFUSE}/project/synapse/sessions/${callId}`;
    const traceUrl = `${LANGFUSE}${new URL(detail.trace_url).pathname}`; // never the org or project picker: sibling project shares this Langfuse
    const span = (name) => l.getByText(name, { exact: true });
    const search = l.getByPlaceholder('Search').first();
    const visible = (re) => l.getByText(re).filter({ visible: true }).first();
    await l.goto(sessionUrl);
    await expect(async () => { await l.reload(); await expect(visible(/^\d+ traces?$/)).toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 240000, intervals: [10000] });
    await mark(l);
    await l.bringToFront();
    const nl = narrator(kase, lines, { page: l, seat: 'langfuse', ...opts });
    await nl.marker();
    await test.step('3 the same id in Langfuse', async () => {
      await chapterCard(l, nl, { num: ++ch, title: 'The same id in Langfuse', subtitle: 'The session is named by the call id' }, { ms: 2400 });
      await expect(visible(/^\$\d/), 'the session shows a cost').toBeVisible();
      await nl.point('lf-session', together(visible(/^\d+ traces?$/), visible(/tokens$/), visible(/^\$\d/)), { hold: 2500, pad: 6 });
      await l.goto(traceUrl);
      await expect(async () => { await l.reload(); await expect(span('agent_session').first()).toBeVisible({ timeout: 10000 }); }).toPass({ timeout: 240000, intervals: [10000] });
      await mark(l);
      await nl.point('lf-agent', span('agent_session').first(), { hold: 2000, pad: 4 });
      // search the span tree, open the first hit; a span that is not there is recorded, never narrated
      const find = async (cue, text, hit = span(text)) => {
        await search.fill(text);
        await pause(l, 1500);
        if (!(await hit.count())) { missing.push(`Langfuse: no ${text} span on the call's trace`); return false; }
        await hit.first().click();
        await clearPointer(l);
        if (cue) await nl.point(cue, hit.first(), { hold: 2500, pad: 4 });
        return true;
      };
      if (await find('lf-llm', 'llm_request')) await nl.point('lf-tokens', l.getByRole('group', { name: 'Entity metrics' }).last(), { hold: 2500, pad: 4 });
      await find('lf-tool', 'request_freeze');
      await find('lf-action', 'freeze_card', l.getByText(/POST \/calls\/\{call_id\}\/action\/freeze_card/));
      await find(null, 'tool.call'); // connector tools only (connector_tools.py): the demo flow has none, so no line
      // B2b: under the graph the call-state NodeRecord spans are flow.node; the direct engine writes flow.transition
      if (!(await find('lf-node', 'flow.node'))) await find('lf-transition', 'flow.transition');
      await kase.shot(l, '02-trace');
    });

    // ---- seat 3: the Audit log
    const audit = await consoleSeat('audit', '/audit');
    const a = audit.page, na = audit.n;
    await test.step('4 the audit trail', async () => {
      await chapterCard(a, na, { num: ++ch, title: 'The audit trail', subtitle: 'The same id, then the signed log' }, { ms: 2400 });
      const seen = (await getJson(audit.context, CONSOLE, '/api/audit?action=calls.watch&limit=100')).items;
      expect(seen.some((r) => r.call_id === callId), 'the audit rows of our own reads carry call1\'s id (B-AUDIT-ID: not a column)').toBe(true);
      const resource = a.getByLabel('Resource', { exact: true });
      await na.show('a-filter', resource, async () => { await resource.fill(`call:~${ref6}`); await a.getByRole('button', { name: 'Apply filters' }).click(); }, { actAt: 2000, hold: 1200 });
      const rows = a.getByRole('table', { name: 'Audit log' }).getByRole('row').filter({ hasText: `call:~${ref6}` });
      await expect(rows.first(), 'call1\'s refusals are in the Audit log').toBeVisible();
      await na.point('a-rows', rows.first(), { hold: 2500, pad: 4 });
      const verify = a.getByRole('button', { name: 'Verify chain' });
      await na.show('a-verify', verify, () => verify.click(), { actAt: 1500, hold: 800 });
      const banner = a.getByText('Chain verified.');
      if (await banner.waitFor({ timeout: 15000 }).then(() => true, () => false)) await na.point('a-verified', banner, { hold: 2000 });
      else missing.push('Audit log: Verify chain did not say "Chain verified." (the tools chain needs the demo overlay)');
      // who decided the replacement order: the console's own rows name the person, by review id, not by call (B-WHO, B-AUDIT-ID)
      const approvals = (await getJson(audit.context, CONSOLE, '/api/audit?action=approval.approve&outcome=success&limit=100')).items;
      const during = (r) => Date.parse(r.ts) >= Date.parse(detail.started_at) && Date.parse(r.ts) <= Date.parse(detail.ended_at);
      const at = approvals.findIndex(during);
      if (at < 0) missing.push('Audit log: no approval.approve row during call1');
      else {
        await a.getByRole('button', { name: 'Clear' }).click();
        await resource.fill('');
        await a.getByLabel('Action', { exact: true }).fill('approval.approve');
        await a.getByRole('button', { name: 'Apply filters' }).click();
        const who = a.getByRole('table', { name: 'Audit log' }).getByRole('row').filter({ hasText: approvals[at].ts }).filter({ hasText: 'success' }).first();
        await expect(who).toBeVisible();
        await who.scrollIntoViewIfNeeded();
        await na.point('a-who', who, { hold: 2500, pad: 4 });
      }
      await kase.shot(a, '03-audit');
    });

    // ---- seat 4: the signed chain, offline, on a copy of the backup
    const work = `${kase.dir}/scratch`;
    rmSync(work, { recursive: true, force: true });
    cpSync(chain, `${work}/copy`, { recursive: true });
    cpSync(chain, `${work}/tampered`, { recursive: true });
    const row = rowOfCall(`${work}/copy`, callId);
    expect(row, 'call-state\'s signed chain has rows for call1').toBeTruthy();
    const flip = row.decision === 'deny' ? 'allow' : 'deny';
    const run = (cmd, shown = cmd) => ({ cmd: shown, ...sh(cmd, { cwd: work, env: { KEYS } }) });
    const verifyCmd = (dir) => run(`"${PY}" "${VERIFY}" verify --log-dir ${dir} --key-dir "$KEYS"; echo "exit $?"`,
      `python audit_verify.py verify --log-dir ${dir} --key-dir "$KEYS"; echo "exit $?"`);
    const listRows = `cat copy/audit-*.jsonl | jq -r 'select(.call_id=="${callId}") | [.seq,.action,.decision,.rule_id] | @tsv'`;
    const shots = {
      rows: run(`${listRows} | tail -14`),
      ok: verifyCmd('copy'),
      edit: run(`perl -pi -e 's/("decision": ?)"${row.decision}"/$1"${flip}"/ if $. == ${row.line}' tampered/${row.file} && ! cmp -s copy/${row.file} tampered/${row.file}`,
        `perl -pi -e 's/("decision": ?)"${row.decision}"/$1"${flip}"/ if $. == ${row.line}' tampered/${row.file}`),
      broken: verifyCmd('tampered'),
    };
    expect(shots.rows.out.trim(), 'rows of call1').not.toBe('');
    expect.soft(run(listRows).out, 'the freeze is in the signed chain').toMatch(/freeze/); // UNVERIFIED action names
    expect(shots.ok.out, 'the copy verifies').toMatch(/^ok rows=[1-9]\d* segments=\d+\nexit 0$/m);
    expect(shots.edit.code, 'the tampered copy differs').toBe(0);
    expect(shots.broken.out, 'the edit is caught at its line').toContain(`broken mac ${row.file}:${row.line} `);
    writeFileSync(`${kase.dir}/outputs.json`, JSON.stringify(Object.fromEntries(Object.entries(shots).map(([k, v]) => [k, { cmd: tidy(v.cmd), out: tidy(v.out), code: v.code }])), null, 2));
    const op = (await kase.open('operator')).page;
    await op.setContent('<!doctype html><title>Terminal</title><body style="margin:0"></body>');
    await op.bringToFront();
    const no = narrator(kase, lines, { page: op, seat: 'operator', ...opts });
    await no.marker();
    await test.step('4b verify offline', async () => {
      for (const [key, cmdCue, outCue] of [['rows', 't-rows', null], ['ok', 't-verify', 't-ok'], ['edit', 't-edit', null], ['broken', null, 't-broken']]) {
        await term(op, { cmd: tidy(shots[key].cmd), out: tidy(shots[key].out) });
        if (cmdCue) await no.point(cmdCue, op.locator('#term-cmd'), { hold: 2000 });
        if (outCue) await no.point(outCue, op.locator('#term-out'), { hold: 2500 });
      }
      await kase.shot(op, '04-broken');
    });

    // ---- seat 5: operate
    const opsSeat = await consoleSeat('operate', '/quality');
    const q = opsSeat.page, nq = opsSeat.n;
    await test.step('5 operate', async () => {
      await chapterCard(q, nq, { num: ++ch, title: 'Operate', subtitle: 'Quality review and cost across calls' }, { ms: 2400 });
      const reviews = (await getJson(opsSeat.context, CONSOLE, '/api/reviews?state=all')).reviews;
      const i = reviewIndex(reviews, callId);
      expect(i, 'call1 is in the Quality list').toBeGreaterThan(-1);
      await q.getByRole('group', { name: 'Show calls' }).getByRole('button', { name: 'All' }).click();
      await expect(q.getByText(`${reviews.length} ${reviews.length === 1 ? 'call' : 'calls'}`, { exact: true }), 'the All list has loaded').toBeVisible();
      const qrow = q.getByRole('table', { name: 'Calls to review' }).locator('tbody tr').nth(i);
      await nq.show('q-row', qrow, async () => { await clearPointer(q); await qrow.click(); }, { actAt: 1500, hold: 1000, pad: 2 });
      await expect(q, 'the review opened is call1').toHaveURL(new RegExp(`/quality/${callId}$`));
      const review = q.getByRole('complementary', { name: 'Review' });
      await nq.point('q-review', review, { hold: 2500 });
      await kase.shot(q, '05-quality');
      const link = nav(q, 'LLM cost');
      await nq.show('c-open', link, async () => { await clearPointer(q); await link.click(); }, { actAt: 1200, hold: 800 });
      const byRole = q.getByRole('table', { name: 'Cost by role' });
      await expect(byRole).toBeVisible();
      await nq.point('c-roles', byRole, { hold: 2500 });
      await kase.shot(q, '06-cost');
      await card(q, { title: 'One id, every record', subtitle: 'Call page, Explain, trace, audit trail, quality and cost.', tag: 'Demo data' }, { n: nq, say: 'close', keep: true });
      await pause(q, 800);
    });
  } finally {
    writeCueLog(kase.dir, log);
    writeFileSync(`${kase.dir}/blockers.json`, JSON.stringify({ ...BLOCKERS, ...(missing.length ? { missing } : {}) }, null, 2));
  }
});
