// Demo build-a-flow-by-voice (BD16): one admin seat. The admin speaks one request in the builder chat; local Whisper writes it down,
// the assistant proposes a whole new flow, voice mode saves it into a draft, and Workflows' Test draft runs the code checks on it.
// Filmed in the flow workspace (/builder/flows/<name>: canvas beside chat); the canvas redraws from the saved draft.
// Nothing is published. One continuous narrated take, no cards. Storyboard and limits: demos/build-a-flow-by-voice/README.md.
// The admin's voice is a Kokoro WAV played as the microphone (console-voice.mjs); it is recorded into call-audio-admin.webm for the mux.
// Writes $DEMO_OUT/voice-builder-flow.json (the flow name the assistant chose) for edit-a-flow-by-voice and republish-a-flow-by-voice.
// Leaves: one studio chat (about 40k model tokens), one proposal, one flow draft. Live only; refuses without DEMO_CONFIRM=1.
import { test, expect, signIn, chatCloser, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, writeCueLog } from './narrate.mjs';
import { pause, demoTag, clearPointer } from './ui.mjs';
import { MIXER_INIT, saveCallAudio, builderChat, workflow, wavsReady, saveFlow, FLOW_NAME } from './console-voice.mjs';

const ID = 'build-a-flow-by-voice';
const SEAT = 'demo-admin-sup'; // admin (studio.chat, studio.draft)
const EXPECT = FLOW_NAME; // the request names the flow (BUILDER_FLOW_WORDS, the WAV's words); refused before any spend if it exists

test(`${ID} speak a new flow into a checked draft`, async ({ kase }) => {
  test.setTimeout(12 * 60 * 1000);
  if (FIXTURES) throw new Error('refused: the builder chat, Whisper and the studio are live only; this demo has no fixture path.');
  if ((process.env.DEMO_BUILDER_FLOW ?? EXPECT) !== EXPECT) throw new Error(`refused: DEMO_BUILDER_FLOW is not ${EXPECT}, the flow the WAV names (BUILDER_FLOW_WORDS). Set both from the same words.`);
  if (process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this spends model credit (one builder turn) and leaves a flow draft in the studio. Set DEMO_CONFIRM=1.');
  wavsReady(['bd16-create']);
  const lines = loadLines(ID);
  const log = { marker: 0, cues: [] };
  const { context, page } = await kase.open('admin', { initScript: MIXER_INIT });
  const chats = chatCloser(context);
  page.setDefaultTimeout(30000);
  try {
    await signIn(context, SEAT);
    const blocks = (await (await page.request.get(`${CONSOLE}/api/studio/blocks`)).json()).items;
    const before = new Set(blocks.filter((x) => x.kind === 'flow').map((x) => x.name));
    if (before.has(EXPECT)) throw new Error(`refused: the studio already has a flow ${EXPECT} (an earlier take). Retake with a new name: BUILDER_FLOW_WORDS for the WAVs and DEMO_BUILDER_FLOW here (README, Retake). Nothing was spent.`);
    const b = builderChat(page);
    await b.openWorkspace(EXPECT); // the workspace of a flow with no draft yet: an empty canvas, the chat beside it
    await expect(page.getByText('No draft yet', { exact: true }), 'no draft of this name yet').toBeVisible();
    await demoTag(page);

    const n = narrator(kase, lines, { page, dir: kase.dir, log, captionPos: { top: 12 }, tailMs: 1100, gap: 0 });
    await n.marker();
    await n.say('open');
    await n.say('data');
    await n.show('voice-on', b.mic, async () => { await clearPointer(page); await b.voiceOn(); }, { actAt: 2200, hold: 600 });
    await n.point('listening', b.voice, { hold: 800, pad: 4 });

    const heard = await b.speak('bd16-create');
    await expect(heard, 'Whisper heard the request').toContainText(/new flow/i); // never the flow name: Whisper and the model both vary it
    await n.point('heard', heard, { hold: 800, pad: 4 });
    await n.point('working', b.job, { hold: 600, pad: 4 });
    await n.say('rules');
    await b.answered();

    // the assistant's proposal: a new flow (no base revision), valid, then saved by voice mode
    const items = await b.proposalItems();
    const p = items.filter((x) => x.kind === 'flow').at(-1);
    expect(p, 'the assistant proposed a flow').toBeTruthy();
    expect(before.has(p.name), `the proposal is a new flow, not an edit of ${p.name}`).toBe(false);
    // the workspace saves only the flow it was opened on; a different name means the model renamed it (product/model drift, not a spec fix)
    expect(p.name, `the model kept the flow name the workspace was opened on (${EXPECT})`).toBe(EXPECT);
    expect(p.base_rev, 'a new flow has no base revision').toBeNull();
    expect(p.issues, 'the proposal has no problems').toEqual([]);
    saveFlow(p.name);
    console.log(`flow: ${p.name}`);
    // voice mode saves the proposal as it arrives (the workspace saves only this flow's); the canvas redraws from the new draft
    await b.savedProposal(p.name);
    await expect(page.getByText('No draft yet', { exact: true })).toBeHidden();
    const draft = await page.request.get(`${CONSOLE}/api/studio/drafts/flow/${p.name}`);
    expect(draft.status(), `the draft of ${p.name} exists`).toBe(200);
    await n.point('proposal', b.canvas, { hold: 1800, pad: 4 });
    await b.openSaved();
    const card = b.proposal(p.name);
    await n.point('saved', card, { hold: 1500, pad: 4 });
    await n.point('whole', b.rev, { hold: 1800, pad: 6 });

    // Workflows: Test draft runs the code checks and the flow walk (the assistant's own sandbox tool is not wired in this build)
    const w = workflow(page, p.name);
    const nav = page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Workflows', exact: true });
    await n.show('workflows', nav, async () => { await clearPointer(page); await w.viaNav(); }, { actAt: 1800, hold: 600 }); // router links: no reload, the mixer keeps recording
    await expect(page.getByRole('heading', { level: 1 }), 'the flow page').toContainText(p.name);
    const testBtn = page.getByRole('button', { name: 'Test draft' });
    await n.show('test', testBtn, async () => { await clearPointer(page); await testBtn.click(); }, { actAt: 2000, hold: 600 });
    const result = page.getByText('No problems found.');
    await expect(result, 'Test draft found no problems').toBeVisible({ timeout: 30000 });
    await n.point('tested', result, { hold: 1200, pad: 6 });
    await expect(page.getByText(/^No versions yet/), 'nothing is published').toBeVisible();
    await n.say('close');
    await pause(page, 800);
  } finally {
    await chats.closeAll();
    await saveCallAudio(page, kase.dir, 'call-audio-admin').catch(() => 0);
    writeCueLog(kase.dir, log);
  }
});
