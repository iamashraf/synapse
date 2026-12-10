// The demo video is 1920x1080 and carries a browser frame (tab strip + address bar with the real URL): node --test e2e/tests/demo-frame.test.mjs
// The clip test films the live console's login page (read-only: it only loads pages) and skips when no console answers at DEMO_CONSOLE.
// The sample stays in $DEMO_OUT/frame-sample/sample.webm (default results/demo-out, gitignored).
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromium } from '@playwright/test';
import { FRAME_BAR, viewportOf, barHtml, segments, frameFilter, frameVideo } from '../demo/frame.mjs';
import { findOverflow } from '../lib/no-overflow.mjs';

const SIZE = { width: 1920, height: 1080 };
const CONSOLE = process.env.DEMO_CONSOLE ?? 'http://127.0.0.1:8900';
const OUT = `${process.env.DEMO_OUT ?? resolve(import.meta.dirname, '../../results/demo-out')}/frame-sample`;

test('the page viewport is the video minus the frame bar', () => {
  assert.deepEqual(viewportOf(SIZE), { width: 1920, height: 1080 - FRAME_BAR });
});

test('the bar shows the real URL, scheme and path dimmed', () => {
  const h = barHtml('https://console.localhost:8943/calls/c-1?x=1#top');
  assert.match(h, /console\.localhost:8943/);
  assert.match(h, /\/calls\/c-1\?x=1#top/);
  assert.match(h, /Secure/);
  assert.match(barHtml('http://127.0.0.1:8900/'), /Not secure/);
  assert.match(barHtml('about:blank'), /about:blank/);
});

test('segments merge repeats and close each span at the next URL', () => {
  const s = segments([{ t: 0, url: 'about:blank' }, { t: 1, url: 'a' }, { t: 2, url: 'a' }, { t: 3, url: 'b' }]);
  assert.deepEqual(s.map((x) => [x.start, x.end, x.url]), [[0, 1, 'about:blank'], [1, 3, 'a'], [3, null, 'b']]);
  const f = frameFilter(s, SIZE);
  assert.match(f, /pad=1920:1080:0:96/);
  assert.equal(f.match(/overlay=/g).length, 3);
  assert.match(f, /\[3:v\]overlay=0:0:enable='gte\(t,3\.000\)'\[b3\]/);
});

const up = await fetch(CONSOLE).then((r) => r.ok || r.status < 500, () => false);

test('a sample clip is 1920x1080 and its top rows are the frame with the real URL', { skip: !up && `no console at ${CONSOLE}`, timeout: 120000 }, async () => {
  mkdirSync(`${OUT}/.tmp`, { recursive: true });
  const viewport = viewportOf(SIZE), browser = await chromium.launch();
  const t0 = Date.now(), log = [{ t: 0, url: 'about:blank' }];
  const ctx = await browser.newContext({ viewport, recordVideo: { dir: `${OUT}/.tmp`, size: viewport } });
  const page = await ctx.newPage();
  page.on('framenavigated', (f) => { if (f === page.mainFrame()) log.push({ t: (Date.now() - t0) / 1000, url: f.url() }); });
  try {
    await page.goto(CONSOLE);
    await page.waitForTimeout(2500);
    const bad = await findOverflow(page, 'body');
    assert.deepEqual(bad, [], `overflow at ${viewport.width}x${viewport.height}: ${JSON.stringify(bad.slice(0, 3))}`);
    await page.waitForTimeout(1000);
    const video = page.video();
    await ctx.close();
    await video.saveAs(`${OUT}/.tmp/raw.webm`);
    const out = `${OUT}/sample.webm`;
    const segs = await frameVideo({ browser, raw: `${OUT}/.tmp/raw.webm`, out, log, size: SIZE, work: `${OUT}/.tmp/bars` });
    const probe = spawnSync('ffprobe', ['-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height:format=duration', '-of', 'csv=p=0', out], { encoding: 'utf8' });
    assert.match(probe.stdout, /1920,1080/);
    const dur = Number(probe.stdout.trim().split('\n').at(-1));
    // the last frame's top rows against the bar rendered for the last URL: same pixels (ssim ~1)
    const last = segs.at(-1);
    assert.match(last.url, new RegExp(new URL(CONSOLE).host));
    const r = spawnSync('ffmpeg', ['-v', 'info', '-ss', String(Math.max(0, dur - 0.5)), '-i', out, '-i', `${OUT}/.tmp/bars/bar-${segs.length - 1}.png`,
      '-frames:v', '1', '-filter_complex', `[0:v]crop=${SIZE.width}:${FRAME_BAR}:0:0[a];[a][1:v]ssim`, '-f', 'null', '-'], { encoding: 'utf8' });
    const ssim = Number(/All:([\d.]+)/.exec(r.stderr)?.[1]);
    assert.ok(ssim > 0.97, `top bar ssim ${ssim}\n${r.stderr.slice(-300)}`);
  } finally {
    await browser.close();
  }
});
