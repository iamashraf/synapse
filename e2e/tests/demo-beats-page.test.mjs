// The in-page beat log, in headless Chromium: node --test e2e/tests/demo-beats-page.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { chromium } from '@playwright/test';
import { BEATS_INIT } from '../demo/beats.mjs';

test('a streamed reply is one beat, the checklist is one beat, a hidden latest message is a clip', async () => {
  const browser = await chromium.launch();
  try {
    const p = await browser.newPage();
    await p.setContent('<div class="strip"><span class="pill">Not yet verified</span></div><section id="chat" style="height:300px;overflow:hidden"><header>h</header><div class="log" style="height:60px;overflow:auto"></div></section>');
    await p.evaluate(BEATS_INIT);
    const html = (sel, value) => p.evaluate(([s, v]) => { document.querySelector(s).innerHTML = v; }, [sel, value]);
    await html('.log', '<ol class="steps"><li>one</li></ol><div class="msg bot partial"><div class="b">Done. Your card is</div></div>');
    await html('.log', '<ol class="steps"><li>one</li></ol><div class="msg bot"><div class="b">Done. Your card is now frozen.</div></div><div style="height:200px"></div><div class="msg me" style="height:20px"><div class="b">thanks</div></div>');
    await p.waitForTimeout(1500);
    const { beats, clips } = await p.evaluate(() => ({ beats: window.__beats, clips: window.__clips }));
    assert.deepEqual(beats.map((b) => `${b.kind}:${b.text}`).sort(), ['bot:Done. Your card is now frozen.', 'me:thanks', 'steps:checklist']);
    assert.deepEqual(clips.map((c) => c.what), ['latest message']);
  } finally { await browser.close(); }
});
