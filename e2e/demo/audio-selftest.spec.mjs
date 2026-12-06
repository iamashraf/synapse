// Proves the audio method without the stack: the fake microphone (CALLER_WAV) is sent over a local WebRTC loopback, the page-side
// recorder (AGENT_AUDIO_INIT) records the "remote" track, and saveAgentAudio writes it. Run with CALLER_WAV=<wav>.
import { test, expect, CONSOLE, AGENT_AUDIO_INIT, saveAgentAudio } from './lib.mjs';
import { statSync, writeFileSync } from 'node:fs';

// Flaky (passed 1 of 3): retry at most twice, shorter wait. The result is recorded, never fatal for the run. Check agent-audio.webm in a real case instead.
test.describe.configure({ retries: 2 });
test.afterEach(async ({ kase }, info) => { writeFileSync(`${kase.dir}/selftest-result.json`, JSON.stringify({ status: info.status, attempt: info.retry + 1 })); });

test('AUDIO-selftest remote track is recorded', async ({ kase }) => {
  test.skip(!process.env.CALLER_WAV, 'set CALLER_WAV');
  const { page } = await kase.open('loopback', { initScript: AGENT_AUDIO_INIT });
  await page.goto(`${CONSOLE}/api/health`); // a secure origin (loopback); about:blank has no getUserMedia
  await page.evaluate(async () => {
    const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    const a = new RTCPeerConnection(), b = new RTCPeerConnection();
    const gathered = (pc) => new Promise((ok) => { pc.onicegatheringstatechange = () => pc.iceGatheringState === 'complete' && ok(); }); // full SDP, no trickle race
    b.ontrack = (e) => { const el = new Audio(); el.srcObject = new MediaStream([e.track]); el.play(); }; // what livekit's attach() does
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
