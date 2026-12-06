// Demo edit-a-flow-by-voice: one admin seat. By voice, the admin asks for a hand-off on the flow build-a-flow-by-voice made; voice mode saves it; then "Undo that." restores the draft.
// Needs $DEMO_OUT/voice-builder-flow.json from build-a-flow-by-voice (or DEMO_BUILDER_FLOW). Nothing is published.
// Leaves: one studio chat (two turns), two saved proposals, the draft at a higher revision with its first body. Live only; DEMO_CONFIRM=1.
import { test, expect, signIn, chatCloser, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { MIXER_INIT, saveCallAudio, builderChat, wavsReady, loadFlow } from './console-voice.mjs';

const ID = 'edit-a-flow-by-voice';
const SEAT = 'demo-admin-sup';

test(`${ID} change a flow by voice, then undo it`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: the builder chat, Whisper and the studio are live only; this demo has no fixture path.');
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model credit (two builder turns) and changes a studio draft. Set DEMO_CONFIRM=1.');
  wavsReady(['bd17-edit', 'bd17-undo']);
  const flow = loadFlow();
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const { context, page } = await kase.open('admin', { initScript: MIXER_INIT });
  const chats = chatCloser(context);
  page.setDefaultTimeout(30000);
  const getDraft = async () => { const r = await page.request.get(`${CONSOLE}/api/studio/drafts/flow/${flow}`); expect(r.status(), `the draft of ${flow}`).toBe(200); return r.json(); };
  try {
    await signIn(context, SEAT);
    const start = await getDraft();
    const b = builderChat(page);
    await b.openWorkspace(flow);
    await expect(b.rev, 'the canvas shows the saved draft').toHaveText(`Draft rev ${start.rev}`);
    await demoTag(page);

    const n = narrator(kase, lines, { page, dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
    await n.marker();
    await n.say('open');
    await n.say('data');
    await n.show('voice-on', b.mic, async () => { await clearPointer(page); await b.voiceOn(); }, { actAt: 1800, hold: 600 });

    const ask = await b.speak('bd17-edit');
    await expect(ask, 'Whisper heard the change').toContainText(/two turns/i);
    await n.point('heard', ask, { hold: 800, pad: 4 });
    await n.point('working', b.job, { hold: 600, pad: 4 });
    await b.answered();
    const edit = (await b.proposalItems()).filter((x) => x.kind === 'flow' && x.name === flow).at(-1);
    expect(edit, `the assistant proposed a change to ${flow}`).toBeTruthy();
    expect(edit.base_rev, 'an edit of the saved draft, not a new flow').toBe(start.rev);
    expect(edit.issues, 'the change has no problems').toEqual([]);
    await b.savedProposal(flow);
    await b.openSaved();
    const card = b.proposal(flow);
    await n.point('diff', card, { hold: 2000, pad: 4 });
    const edited = await getDraft();
    expect(edited.rev, 'the draft revision went up').toBeGreaterThan(start.rev);
    expect(JSON.stringify(edited.body), 'the draft changed').not.toBe(JSON.stringify(start.body));
    await expect.poll(() => b.revNumber(), { message: 'the pill shows the new revision' }).toBeGreaterThan(start.rev);
    await n.point('saved', b.rev, { hold: 1200, pad: 6 });

    await n.say('change-mind');
    const undo = await b.speak('bd17-undo');
    await expect(undo, 'Whisper heard the undo').toContainText(/undo/i);
    await n.point('undo-heard', undo, { hold: 600, pad: 4 });
    await b.answered();
    const back = (await b.proposalItems()).filter((x) => x.kind === 'flow' && x.name === flow).at(-1);
    expect(back.id, 'a second proposal, the reverse change').not.toBe(edit.id);
    await b.savedProposal(flow);
    await expect.poll(() => b.revNumber(), { message: 'the pill shows the newest revision' }).toBeGreaterThan(edited.rev);
    await b.openSaved();
    const card2 = b.proposal(flow);
    await n.point('undo-diff', card2, { hold: 1800, pad: 4 });
    const after = await getDraft();
    expect.soft(after.body, 'the draft is back to its first body').toEqual(start.body);
    await expect(b.rev, 'the pill names the newest revision').toHaveText(`Draft rev ${after.rev}`);
    await n.point('revision', b.canvas, { hold: 1800, pad: 4 });
    await n.say('close');
    await pause(page, 800);
  } finally {
    await chats.closeAll();
    await saveCallAudio(page, kase.dir, 'call-audio-admin').catch(() => 0);
    writeCueLog(kase.dir, log);
  }
});
