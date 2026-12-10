// Shared by the demo capture specs: URLs, roster sign-in, per-case artifact dir, agent-audio recorder.
import { test as base, expect } from '@playwright/test';
import { readFileSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { ROLES, parseRoster } from './roles.mjs';
import { resolve } from 'node:path';
import { frameVideo, viewportOf } from './frame.mjs';

export { expect };
const REPO = resolve(import.meta.dirname, '../..');
export const CONSOLE = process.env.DEMO_CONSOLE ?? 'http://127.0.0.1:8900';
export const CALLER = process.env.DEMO_CALLER ?? 'http://help.localhost:8901';
// Recordings and screenshots go outside git: DEMO_OUT, default results/demo-out in the repo (gitignored).
export const ARTIFACTS = process.env.DEMO_OUT ?? `${REPO}/results/demo-out`;
export { ROLES };
// DEMO_FIXTURES=1: dry-run a spec offline against the fixture console (cd synapse/console/web; npm run dev:shots, which pins the fixture "now"; DEMO_CONSOLE=http://127.0.0.1:5174).
// No roster and no login: signIn() does nothing and useRole() picks the role in the page. Docs: demos/narration-kit.md
export const FIXTURES = process.env.DEMO_FIXTURES === '1';
const FIXTURE_ROLE = { admin: 'admin', supervisor: 'supervisor', agent: 'agent', superuser: 'superuser', 'demo-admin-sup': 'admin+supervisor' };
// A ui/ Select is a Base UI combobox: click the trigger, then the option in the portaled list (lookup on the page, not in the trigger). Mirrors synapse/console/web/pw/pick.mjs.
// dwell: ms the open list stays on screen before the pick, so a viewer can read it (default 0: other demos keep their pacing)
async function pickIn(page, trigger, option, { dwell = 0 } = {}) {
  await trigger.click();
  if (dwell) { await option.waitFor({ state: 'visible' }); await page.waitForTimeout(dwell); }
  await option.click();
  await option.waitFor({ state: 'hidden' }); // a closed Select keeps its list mounted, hidden
}
export const pickOption = (page, trigger, value, opts) => pickIn(page, trigger, page.locator(`[role="listbox"]:visible [role="option"][data-value="${value}"]`), opts);
export const pickOptionByLabel = (page, trigger, label) => pickIn(page, trigger, page.getByRole('option', { name: label, exact: true }));
export const pickOptionByIndex = (page, trigger, index) => pickIn(page, trigger, page.getByRole('option').nth(index));
// Call after the first page.goto: live it does nothing (signIn did the work); in fixture mode it switches the in-memory fixture user via the RoleSwitcher's "Fixture user" select.
export async function useRole(page, role) {
  if (FIXTURES) await pickOption(page, page.getByRole('combobox', { name: 'Fixture user' }), FIXTURE_ROLE[role] ?? role);
}
// secrets/ is gitignored and absent from a fresh worktree: point DEMO_ROSTER at the int-3 copy. Passwords are never printed or saved.
const ROSTER = process.env.DEMO_ROSTER ?? `${REPO}/secrets/demo-roster.md`;
const roster = () => parseRoster(readFileSync(ROSTER, 'utf8'));

// Hooks the remote WebRTC audio (the agent's voice) and records it with MediaRecorder; window.__agentAudio = { chunks, mime }.
// Chromium decodes remote audio only while something consumes it, which the caller page's livekit attach() does.
export const AGENT_AUDIO_INIT = `(() => {
  const P = window.RTCPeerConnection; if (!P) return;
  window.__agentAudio = { chunks: [], mime: '', tracks: 0 };
  window.RTCPeerConnection = class extends P {
    constructor(...a) { super(...a);
      this.addEventListener('track', (e) => { if (e.track.kind !== 'audio') return;
        const rec = new MediaRecorder(new MediaStream([e.track]), { mimeType: 'audio/webm;codecs=opus' });
        window.__agentAudio.mime = rec.mimeType; window.__agentAudio.tracks++;
        rec.ondataavailable = (d) => { if (d.data.size) d.data.arrayBuffer().then((b) => window.__agentAudio.chunks.push(Array.from(new Uint8Array(b)))); };
        rec.start(1000);
      });
    }
  };
})();`;

// Saves what the page recorded of the agent's voice to <dir>/agent-audio.webm; returns bytes (0 if nothing was heard).
export async function saveAgentAudio(page, dir, name = 'agent-audio.webm') {
  const chunks = await page.evaluate(() => window.__agentAudio?.chunks ?? []);
  const buf = Buffer.concat(chunks.map((c) => Buffer.from(c)));
  if (buf.length) writeFileSync(`${dir}/${name}`, buf);
  return buf.length;
}

// Console sign-in over the API (login returns 204, CSRF comes from GET /api/me) for the browser context, so the UI opens signed in.
export async function signIn(context, role) {
  if (FIXTURES) return '';
  const user = ROLES[role] ?? role, pw = roster()[user]; // role key, or a roster user name such as 'demo-admin-sup' (admin + supervisor, for Lines)
  if (!pw) throw new Error(`no roster password for ${user} (set DEMO_ROSTER)`);
  const r = await context.request.post(`${CONSOLE}/api/login`, { data: { username: user, password: pw }, headers: { origin: new URL(CONSOLE).origin } });
  expect(r.status(), `sign in as ${role}`).toBe(204);
  return (await (await context.request.get(`${CONSOLE}/api/me`)).json()).csrf;
}

// Builder chats a take opens, ended through DELETE /api/studio/chat/sessions/{s}: the studio holds three open chats per admin, idle ones
// expire only after 8 hours. The context's pages are watched; a chat opened with context.request is passed to add(). closeAll() never
// throws, so a failed close cannot hide the take's own error.
export function chatCloser(context) {
  const sids = new Set(), seen = [];
  context.on('response', (r) => {
    if (r.request().method() === 'POST' && r.url().endsWith('/api/studio/chat/sessions') && r.ok()) seen.push(r.json().then((j) => sids.add(j.id), () => 0));
  });
  return {
    add: (sid) => { sids.add(sid); },
    async closeAll() {
      if (FIXTURES) return;
      try {
        await Promise.all(seen);
        const csrf = (await (await context.request.get(`${CONSOLE}/api/me`)).json()).csrf;
        for (const s of [...sids]) {
          const r = await context.request.delete(`${CONSOLE}/api/studio/chat/sessions/${s}`, { headers: { 'x-csrf-token': csrf, origin: new URL(CONSOLE).origin } });
          console.log(`builder chat ${s}: ${r.ok() ? (await r.json()).status : `not closed (${r.status()})`}`);
          sids.delete(s);
        }
      } catch (e) {
        console.log(`builder chats not closed: ${e.message}`);
      }
    },
  };
}

// `kase` -> { id, dir, open(label), shot(page, name) }: open() gives a fresh signed-out browser context with video on (no trace: traces embed session cookies) and a page;
// at teardown each label gets <label>.webm in $DEMO_OUT/<case-id>/ (the case id is the title's first word).
// The page is recorded at the size below the browser frame; teardown draws the frame (tab strip + address bar with the real URLs) on top, so the .webm is the full metadata.size (1920x1080).
export const test = base.extend({
  kase: async ({ browser }, use, testInfo) => {
    const id = testInfo.title.split(/[ :]/)[0];
    const dir = `${ARTIFACTS}/${id}`;
    const tmp = `${dir}/.video-tmp`;
    mkdirSync(dir, { recursive: true });
    const size = testInfo.config.metadata.size, opened = [];
    const open = async (label, { initScript } = {}) => {
      const viewport = viewportOf(size);
      const context = await browser.newContext({ viewport, recordVideo: { dir: tmp, size: viewport } });
      if (initScript) await context.addInitScript(initScript);
      const t0 = Date.now(), page = await context.newPage(), log = [{ t: 0, url: 'about:blank' }];
      page.on('framenavigated', (f) => { if (f === page.mainFrame()) log.push({ t: (Date.now() - t0) / 1000, url: f.url() }); });
      opened.push({ label, context, page, log });
      return { context, page };
    };
    await use({ id, dir, open, shot: (page, name) => page.screenshot({ path: `${dir}/${name}.png` }) });
    for (const { label, context, page, log } of opened) {
      const video = page.video();
      await context.close(); // flushes the video
      await video.saveAs(`${tmp}/${label}.raw.webm`);
      await frameVideo({ browser, raw: `${tmp}/${label}.raw.webm`, out: `${dir}/${label}.webm`, log, size, work: `${tmp}/${label}` });
    }
    rmSync(tmp, { recursive: true, force: true });
  },
});
