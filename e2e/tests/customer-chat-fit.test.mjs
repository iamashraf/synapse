// The customer chat must fit the window: node --test e2e/tests/customer-chat-fit.test.mjs (headless Chromium, no server).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { chromium } from '@playwright/test';

const dir = new URL('../../synapse/console/web/customer/src/styles/', import.meta.url);
const css = ['tokens.css', 'caller.css'].map((f) => readFileSync(new URL(f, dir), 'utf8')).join('\n');
// the tallest chat state: header, checklist, a long log, the demo phone and the private field
const page = `<style>${css}</style><main class="wrap"><div class="panels"><section></section><section class="panel" id="chat">
<header style="height:89px"></header><div class="steps" style="height:47px"></div><div class="lt"><div class="log">${'<div class="msg bot"><div class="b">line</div></div>'.repeat(12)}</div></div>
<div class="phone" style="height:106px"></div><form class="comp" style="height:146px"></form></section></div></main>`;

test('header, log, phone, form: all inside a 1366x650 window', async () => {
  const browser = await chromium.launch();
  try {
    const p = await browser.newPage({ viewport: { width: 1366, height: 650 } });
    await p.setContent(page);
    const m = await p.evaluate(() => {
      const box = (s) => document.querySelector(s).getBoundingClientRect();
      return { win: innerHeight, panel: box('#chat').height, below: box('#chat .comp').bottom - box('#chat').bottom, log: box('#chat .log').height, over: box('#chat .log').bottom - box('#chat .phone').top };
    });
    assert.ok(m.panel <= m.win, `the chat panel is ${m.panel} px in a ${m.win} px window`);
    assert.ok(m.below <= 0.5, 'the form ends inside the panel');
    assert.ok(m.over <= 0.5, 'the log does not run under the phone');
    assert.ok(m.log >= 96, `the log keeps ${m.log} px`);
  } finally { await browser.close(); }
});
