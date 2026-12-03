// Demo republish-a-flow-by-voice (BD18): one admin seat. The draft from build/edit-a-flow-by-voice goes live as v1 by clicks (Test draft,
// Publish, Run gate, Promote to test, Promote to live with the typed password). Then one spoken change becomes v2 the same way, and a
// rollback to v1 makes v3, which goes live again. Voice only describes changes; every gate, promotion and rollback is a click, and every
// promotion to live asks for the password: by design. One continuous narrated take, no cards. Storyboard and limits: its README.
// The spoken change is filmed in the flow workspace (/builder/flows/<name>, canvas beside chat). Needs $DEMO_OUT/voice-builder-flow.json (or DEMO_BUILDER_FLOW) and a flow with no versions yet. The password is the seat's roster
// password, typed into the password dialog (dots), never printed. No line is bound to the flow; going live writes the studio bundle call-state reads (owner GO, README).
// Leaves: versions v1 (retired), v2 (retired), v3 (live) in the studio and the signed bundle; one studio chat. Live only; DEMO_CONFIRM=1.
import { test, expect, signIn, chatCloser, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { MIXER_INIT, saveCallAudio, builderChat, workflow, wavsReady, loadFlow, rosterPassword } from './console-voice.mjs';

const ID = 'republish-a-flow-by-voice';
const SEAT = 'demo-admin-sup';

test(`${ID} go live, change by voice, go live again, roll back`, async ({ kase }) => {
  test.setTimeout(15 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: the builder chat, Whisper and the studio are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model credit (one builder turn) and makes three studio versions, one live. Set DEMO_CONFIRM=1.');
  wavsReady(['bd18-update']);
  const flow = loadFlow();
  const password = rosterPassword(SEAT);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const { context, page } = await kase.open('admin', { initScript: MIXER_INIT });
  const chats = chatCloser(context);
  page.setDefaultTimeout(30000);
  const w = workflow(page, flow);
  const done = (text) => expect(page.getByText(text, { exact: true }), text).toBeVisible({ timeout: 30000 });
  // one version action from its row menu, through its confirm dialog (and the password where asked)
  const act = async (v, item, title, button, doneText, { stepUp = false } = {}) => {
    const menu = await w.menu(v);
    const it = w.item(menu, item);
    if (await it.getAttribute('aria-disabled') === 'true') throw new Error(`${item} on v${v} is blocked: ${(await it.innerText()).replace(/\s+/g, ' ')} (an approval by a second admin is not covered by this demo)`);
    await it.click();
    await w.dialog(title).getByRole('button', { name: button }).click();
    if (stepUp) { await w.stepUp(password); await done(doneText); } else await w.doneOrStepUp(doneText, password);
  };
  const toLive = async (v) => { // gate, test, live: the narrated lines are said by the caller
    await act(v, 'Run gate', `Run the gate on v${v}?`, 'Run gate', `Gate passed on v${v}.`);
    await act(v, 'Promote to test', `Promote v${v} to test?`, 'Promote to test', `v${v} is in test.`);
  };
  const testAndPublish = async (v) => {
    await page.getByRole('button', { name: 'Test draft' }).click();
    await done('No problems found.');
    await page.getByRole('button', { name: 'Publish' }).click();
    await done(`Published v${v}.`);
  };
  try {
    await signIn(context, SEAT);
    await w.goto();
    await expect(page.getByRole('heading', { level: 1 }), 'the flow page').toContainText(flow);
    await expect(page.getByText(/^No versions yet/), `${flow} has no versions yet (a fresh flow; see README, Retake)`).toBeVisible();
    await demoTag(page);

    const n = narrator(kase, lines, { page, dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
    await n.marker();
    await n.say('open');
    await n.say('data');
    // v1: the draft as built by voice
    const publish = page.getByRole('button', { name: 'Publish' });
    await n.show('publish', publish, async () => { await clearPointer(page); await testAndPublish(1); }, { actAt: 2000, hold: 800 });
    await n.point('v1', w.row(1), { hold: 1200, pad: 4 });
    await n.show('gate', w.row(1), async () => { await clearPointer(page); await toLive(1); }, { actAt: 1800, hold: 800 });
    await n.show('live', w.row(1), async () => {
      await clearPointer(page);
      await act(1, 'Promote to live', 'Promote v1 to live?', 'Promote to live', 'v1 is live in the studio.', { stepUp: true });
    }, { actAt: 2500, hold: 800 });
    await n.point('v1-live', w.row(1), { hold: 1500, pad: 4 });

    // v2: one spoken change, in the flow workspace (canvas beside the chat)
    const b = builderChat(page);
    const toBuilder = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Builder chat', exact: true });
    await n.show('to-builder', toBuilder, async () => { await clearPointer(page); await b.openWorkspace(flow, { via: toBuilder }); await b.voiceOn(); }, { actAt: 1500, hold: 600 });
    const ask = await b.speak('bd18-update');
    await expect(ask, 'Whisper heard the change').toContainText(/three turns/i);
    await n.point('working', b.job, { hold: 600, pad: 4 });
    await b.answered();
    const p = (await b.proposalItems()).filter((x) => x.kind === 'flow' && x.name === flow).at(-1);
    expect(p?.issues, `a valid change to ${flow}`).toEqual([]);
    await b.savedProposal(flow); // voice mode saved the change: the canvas redraws and the pill reads Draft rev
    await n.point('saved', b.canvas, { hold: 1500, pad: 4 });
    await n.show('v2', page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Workflows', exact: true }), async () => {
      await clearPointer(page); await w.viaNav(); await testAndPublish(2); await toLive(2); // router links: no reload, the mixer keeps recording
    }, { actAt: 1500, hold: 800 });
    await n.show('v2-live', w.row(2), async () => {
      await clearPointer(page);
      await act(2, 'Promote to live', 'Promote v2 to live?', 'Promote to live', 'v2 is live in the studio.', { stepUp: true });
    }, { actAt: 2000, hold: 800 });
    await expect(w.row(1), 'v1 is retired').toContainText('Retired');
    await n.point('retired', w.row(1), { hold: 1200, pad: 4 });

    // v3: roll back to v1, by clicks
    await n.show('rollback', w.row(1), async () => {
      await clearPointer(page); await act(1, 'Roll back to this', 'Roll back to v1?', 'Roll back to this', 'Rolled back: v3 is a new candidate.');
    }, { actAt: 2200, hold: 800 });
    await n.show('v3', w.row(3), async () => {
      await clearPointer(page); await toLive(3);
      await act(3, 'Promote to live', 'Promote v3 to live?', 'Promote to live', 'v3 is live in the studio.', { stepUp: true });
    }, { actAt: 1500, hold: 800 });
    await expect(w.row(3), 'v3 is live').toContainText('Live');
    await expect(w.row(2), 'v2 is retired').toContainText('Retired');
    await n.point('v3-live', w.row(3), { hold: 1500, pad: 4 });
    await n.say('close');
    await pause(page, 800);
  } finally {
    await chats.closeAll();
    await saveCallAudio(page, kase.dir, 'call-audio-admin').catch(() => 0);
    writeCueLog(kase.dir, log);
  }
});
