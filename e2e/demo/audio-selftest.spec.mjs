// Proves the audio method without the stack: the fake microphone (CALLER_WAV) goes over a local WebRTC loopback and the page-side recorder (AGENT_AUDIO_INIT) records it. Run with CALLER_WAV=<wav>.
import { test, expect, CONSOLE, AGENT_AUDIO_INIT, saveAgentAudio } from './lib.mjs';
import { statSync, writeFileSync } from 'node:fs';

test.describe.configure({ retries: 2 });
test.afterEach(async ({ kase }, info) => { writeFileSync(`${kase.dir}/selftest-result.json`, JSON.stringify({ status: info.status, attempt: info.retry + 1 })); });

test('AUDIO-selftest remote track is recorded', async ({ kase }) => {
  test.skip(!process.env.CALLER_WAV, 'set CALLER_WAV');
  const { page } = await kase.open('loopback', { initScript: AGENT_AUDIO_INIT });
  await page.goto(`${CONSOLE}/api/health`);
  await page.evaluate(async () => {
    const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    const a = new RTCPeerConnection(), b = new RTCPeerConnection();
    const gathered = (pc) => new Promise((ok) => { pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && ok(); });
    b.ontrack = (e) => { const el = new Audio(); el.srcObject = new MediaStream([e.track]); el.play(); };
    mic.getTracks().forEach((t) => a.addTrack(t, mic));
    window.__dbg = [a, b];
    const ga = gathered(a), gb = gathered(b);
    await a.setLocalDescription(await a.createOffer()); await ga;
    await b.setRemoteDescription(a.localDescription);
    await b.setLocalDescription(await b.createAnswer()); await gb;
    await a.setRemoteDescription(b.localDescription);
    window.__dbg = [a, b];
  });
  await page.waitForTimeout(6000); console.log(await page.evaluate(() => JSON.stringify(window.__dbg.map((p) => [p.iceGatheringState, p.iceConnectionState, p.connectionState, (p.localDescription?.sdp.match(/a=candidate/g) ?? []).length]))));
  await page.waitForFunction(() => window.__dbg.every((p) => p.connectionState === 'connected'), null, { timeout: 20000 });
  await page.waitForTimeout(4000);
  console.log(await page.evaluate(() => JSON.stringify({ st: window.__dbg.map((p) => p.connectionState), chunks: window.__agentAudio.chunks.map((c) => c.length), tracks: window.__agentAudio.tracks })));
  const bytes = await saveAgentAudio(page, kase.dir);
  expect(bytes, 'bytes of agent audio recorded').toBeGreaterThan(2000);
  console.log(`agent-audio.webm ${statSync(`${kase.dir}/agent-audio.webm`).size} bytes`);
});
