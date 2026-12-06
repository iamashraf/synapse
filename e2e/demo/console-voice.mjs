// Shared by the voice builder demos (build-a-flow-by-voice, edit-a-flow-by-voice, republish-a-flow-by-voice): the admin speaks to the
// builder chat (/builder). MIXER_INIT replaces getUserMedia, so a Kokoro WAV (scripts/demo_caller_wavs.sh, DEMO_SET=builder) is the
// microphone and lands in the recording; the builder's segmenter closes each utterance on the WAV's trailing silence, the console sends
// it to local Whisper (POST /api/studio/chat/transcribe, stt-relay), and the text goes to the assistant as a normal chat message.
// The model's wording varies: callers assert on proposals, drafts and versions, never on the assistant's exact reply.
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { MIXER_INIT, say, saveCallAudio } from './audio-mixer.mjs';
import { expect, CONSOLE, ARTIFACTS } from './lib.mjs';
import { parseRoster } from './roles.mjs';

export { MIXER_INIT, saveCallAudio };
export const WAVS = process.env.DEMO_WAVS ?? `${ARTIFACTS}/builder-wavs`;
// The flow name the admin speaks: the same BUILDER_FLOW_WORDS scripts/demo_caller_wavs.sh puts in the WAV.
// "hours line" is spoken; the flow is hours_line.
export const FLOW_WORDS = process.env.BUILDER_FLOW_WORDS ?? 'hours line';
export const FLOW_NAME = FLOW_WORDS.trim().toLowerCase().replace(/\s+/g, '_');
const FLOW_FILE = `${ARTIFACTS}/voice-builder-flow.json`;
export const saveFlow = (name) => writeFileSync(FLOW_FILE, JSON.stringify({ name }));
export function loadFlow() {
  if (process.env.DEMO_BUILDER_FLOW) return process.env.DEMO_BUILDER_FLOW;
  if (!existsSync(FLOW_FILE)) throw new Error(`no ${FLOW_FILE}: run build-a-flow-by-voice first, or set DEMO_BUILDER_FLOW`);
  return JSON.parse(readFileSync(FLOW_FILE, 'utf8')).name;
}
// the step-up password of a roster user, typed into the password field only; never printed
export const rosterPassword = (user) => {
  const pw = parseRoster(readFileSync(process.env.DEMO_ROSTER ?? new URL('../../secrets/demo-roster.md', import.meta.url).pathname, 'utf8'))[user];
  if (!pw) throw new Error(`no roster password for ${user} (set DEMO_ROSTER)`);
  return pw;
};

export function wavsReady(names) {
  const missing = names.filter((n) => !existsSync(`${WAVS}/${n}.wav`));
  if (missing.length) throw new Error(`missing ${missing.join(', ')} in ${WAVS}: run DEMO_SET=builder scripts/demo_caller_wavs.sh ${WAVS}`);
}

// The builder chat on one page (/builder, or the flow workspace). Every wait has a timeout and a message, so a refused or stuck turn fails the take with a reason.
export function builderChat(page) {
  const b = {};
  b.log = page.getByRole('log', { name: 'Conversation' });
  b.turns = (who) => b.log.locator(`li[data-who="${who}"]`);
  b.job = page.getByRole('status', { name: 'Assistant job' });
  b.voice = page.getByRole('status', { name: 'Voice input' });
  b.mic = page.getByRole('button', { name: /^(Start|Stop) voice input$/ });
  b.proposals = page.getByRole('article', { name: /Proposed change to / });
  const startChat = async () => {
    const started = page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/api/studio/chat/sessions'));
    await page.getByRole('button', { name: 'Start chat' }).click();
    b.sid = (await (await started).json()).id;
    await expect(page.getByRole('textbox', { name: 'Message to the assistant' }), 'the chat opened').toBeVisible({ timeout: 30000 });
  };
  b.open = async ({ via } = {}) => {
    if (via) await via.click(); else await page.goto(`${CONSOLE}/builder`);
    await startChat();
  };
  b.openWorkspace = async (name, { via } = {}) => {
    if (via) {
      await via.click();
      await page.getByRole('link', { name: 'Pick a flow to edit with its canvas and chat' }).click();
      await page.getByRole('link', { name: `Open ${name}`, exact: true }).click();
      await page.getByRole('link', { name: 'Edit with assistant' }).click();
    } else await page.goto(`${CONSOLE}/builder/flows/${name}`);
    await startChat();
  };
  b.canvas = page.getByRole('region', { name: 'Flow workspace' });
  b.rev = b.canvas.getByText(/^Draft rev \d+$/);
  b.revNumber = async () => Number((await b.rev.innerText()).replace(/\D/g, ''));
  b.savedBox = page.getByText(/^Saved \(\d+\)$/);
  b.savedProposal = async (name, { timeout = 60000 } = {}) => {
    await expect.poll(async () => (await b.proposalItems()).filter((x) => x.kind === 'flow' && x.name === name).at(-1)?.status, { message: `the proposal for ${name} was saved`, timeout }).toBe('accepted');
    await expect(b.rev, 'the canvas shows the saved draft').toBeVisible({ timeout: 30000 });
  };
  b.openSaved = async () => {
    const details = page.locator('details.builder-ws-saved');
    if (!(await details.evaluate((e) => e.open))) await b.savedBox.click();
    await expect(details.getByRole('article').last(), 'the saved card is open').toBeVisible();
  };
  b.voiceOn = async () => {
    await b.mic.click();
    await expect(b.voice, 'voice input is listening').toContainText('Listening', { timeout: 15000 });
  };
  b.speak = async (name, { timeout = 60000 } = {}) => {
    const before = await b.turns('admin').count();
    await say(page, `${WAVS}/${name}.wav`, name);
    await expect.poll(() => b.turns('admin').count(), { message: `"${name}" reached the chat as text (voice status: see the screenshot)`, timeout }).toBeGreaterThan(before);
    return b.turns('admin').last();
  };
  b.answered = async ({ timeout = 180000 } = {}) => {
    await expect(b.job, 'the assistant finished its turn').not.toContainText('Working', { timeout });
    const text = await b.job.innerText();
    if (!/Done/.test(text)) throw new Error(`the assistant did not answer: ${text.replace(/\s+/g, ' ')}`);
    return b.turns('assistant').last();
  };
  b.proposalItems = async () => (await (await page.request.get(`${CONSOLE}/api/studio/chat/sessions/${b.sid}/proposals`)).json()).items;
  b.proposal = (name) => page.getByRole('article', { name: new RegExp(`Proposed change to .*${name}$`) }).last();
  return b;
}

// Workflows detail (/workflows/flow/:name): version rows, their action menus and the step-up password dialog
export function workflow(page, name) {
  const w = {};
  w.goto = () => page.goto(`${CONSOLE}/workflows/flow/${name}`);
  w.viaNav = async () => {
    await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Workflows', exact: true }).click();
    await page.getByRole('link', { name: `Open ${name}`, exact: true }).click();
  };
  w.row = (v) => page.getByTestId(`wf-version-v${String(v).padStart(3, '0')}`);
  w.menu = async (v) => {
    await w.row(v).getByRole('button', { name: `Actions for v${v}` }).click();
    return page.getByRole('menu', { name: `Actions for v${v}` });
  };
  w.item = (menu, label) => menu.getByRole('menuitem', { name: label });
  w.dialog = (title) => page.getByRole('dialog', { name: title });
  w.stepUp = async (password) => {
    const step = page.getByRole('dialog', { name: 'Confirm it is you' });
    await expect(step, 'the password check opened').toBeVisible({ timeout: 15000 });
    await step.getByLabel('Password').pressSequentially(password, { delay: 40 });
    await step.getByRole('button', { name: 'Confirm' }).click();
  };
  w.doneOrStepUp = async (doneText, password) => {
    const done = page.getByText(doneText, { exact: true }), step = page.getByRole('dialog', { name: 'Confirm it is you' });
    await expect(done.or(step), `${doneText} or the password check`).toBeVisible({ timeout: 30000 });
    if (await step.isVisible()) await w.stepUp(password);
    await expect(done, doneText).toBeVisible({ timeout: 30000 });
  };
  w.newest = async () => Number((await page.getByRole('table', { name: 'Versions' }).locator('[data-testid^="wf-version-v"]').first().getAttribute('data-testid')).slice(-3));
  return w;
}
