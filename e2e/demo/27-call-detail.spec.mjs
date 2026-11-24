// Source material for a later journey demo: its narration folder was removed in the demo reset; see demos/README.md
// Demo 27: the detail page of an ended call: banner, facts, flow, path, transcript. Role: supervisor. No call, no model spend, no write. The detail page also reads the call's actions, which writes an audit row.
// Needs an ended call with a path and a transcript (run demo 01 or 02 first, or set DEMO_CALL_ID). The wall lists live calls only, so the spec opens /wall/<id> as its first page.
// Run (headed, from e2e/): DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/27-call-detail.spec.mjs   (clips first: scripts/demo_narration.sh 27-call-detail)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/27-call-detail $DEMO_OUT/27-call-detail/supervisor.webm demos/27-call-detail/27-call-detail-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines } from './narrate.mjs';
import { guard, begin, getJson, pickEnded } from './sv-lib.mjs';

const ID = '27-call-detail';

test(`${ID} call detail: path, flow and transcript of an ended call`, async ({ kase }) => {
  guard({ fixtures: FIXTURES, consoleUrl: CONSOLE });
  const { context, page } = await kase.open('supervisor');
  const n = narrator(kase, loadLines(ID), { page });
  begin(kase.dir);
  try {
    await signIn(context, 'supervisor');
    const cid = FIXTURES ? process.env.DEMO_CALL_ID : await pickEnded(context, CONSOLE, { what: 'ended call with a path and a transcript', accept: async (c) => { const d = await getJson(context, CONSOLE, `/api/calls/${c.id}`); return d.path.length > 0 && d.transcript.length > 0; } });
    await page.goto(`${CONSOLE}/wall/${cid}`);
    await useRole(page, 'supervisor');
    await expect(page.getByTestId('call-detail-ended')).toBeVisible();
    // blur the call id, its short form and the trace ids so none reaches the video
    await page.evaluate(() => { for (const el of document.querySelectorAll('h1, h2, span, code, div, td')) if (!el.children.length && (/[0-9a-f]{12,}/.test(el.textContent) || /^Call [0-9a-f]{4}$/.test(el.textContent.trim()))) el.style.filter = 'blur(8px)'; });
    await expect(page.getByRole('button', { name: 'Copy call id' })).toBeVisible();
    await n.marker();
    await n.say('intro');
    await expect(page.getByText('State', { exact: true })).toBeVisible();
    await expect(page.getByText('Handled by', { exact: true })).toBeVisible();
    await n.say('facts');
    const flow = page.getByText('Arrows show how the call can move between steps.');
    await flow.scrollIntoViewIfNeeded();
    await expect(flow).toBeVisible();
    await n.say('flow');
    const step = page.getByTestId('call-detail-path-item').first();
    await step.scrollIntoViewIfNeeded();
    await expect(step).toBeVisible();
    await n.say('path');
    const note = page.getByText('Card numbers and PINs are hidden.');
    await note.scrollIntoViewIfNeeded();
    await expect(note).toBeVisible();
    await n.say('transcript');
    await page.locator('h1').scrollIntoViewIfNeeded();
    await n.say('end');
  } finally {
    n.write();
  }
});
