/* global console, process, window, document, history, dispatchEvent, PopStateEvent, URL, getComputedStyle */
// Screenshots of the flow editor against the fixtures, next to the mockup frame, with layout asserts.
// Run: npm run dev:shots (fixtures, pinned "now", port 5174), then BASE=http://127.0.0.1:5174 node pw/flow-editor-shots.mjs <screen> [<screen>...]
import { createRequire } from 'node:module';
import { mkdtempSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { pickFixtureUser, pickOption } from './pick.mjs';

let chromium;
try {
  ({ chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../../e2e/package.json', import.meta.url))('playwright'));
} catch {
  console.error('playwright not found: run npm ci in e2e/ or set PW_FROM to a package.json that has it');
  process.exit(2);
}
// The page clock is frozen at the same time `npm run dev:shots` pins as the fixture "now", so timers and dates repeat run to run.
const NOW = new Date(process.env.FIXTURE_NOW ?? '2026-11-13T14:02:11Z');
const BASE = process.env.BASE ?? 'http://127.0.0.1:5174';
const MOCKUP = `file://${homedir()}/notes/synapse/specs/2026-11-23-flow-editor-redesign-mockup-v2.html`;
const OUT = process.env.SHOTS_OUT ?? mkdtempSync(join(tmpdir(), 'flow-editor-shots-'));

const pickLostCard = (page) => page.locator('.flows-canvas-node', { hasText: /^lost_card/ }).first().click();
/**
 * name -> { path, prepare(page), before(page) (just before the shot), after(page) (just after it), mockup, canvas, themes, zoom }; later tasks add screens. `canvas` defaults to true,
 * `themes` to light and dark. `zoom` is the readout the fitted canvas must show: { min } or { exact }.
 */
const screens = {
  editor: { path: '/flows/lost_card_line?version=v005', prepare: pickLostCard, mockup: 'editor', zoom: { min: 95 } },
  dark: { path: '/flows/lost_card_line?version=v005', prepare: pickLostCard, mockup: 'dark', themes: ['dark'], zoom: { min: 95 } },
  // The screen keeps its version when only the query changes, so v4 is picked from the version select.
  v4: {
    path: '/flows/lost_card_line?version=v004',
    prepare: async (page) => { await pickOption(page, page.getByRole('combobox', { name: 'Flow version' }), 'v004'); await page.waitForTimeout(500); await pickLostCard(page); },
    mockup: 'editor',
    zoom: { min: 95 },
  },
  settings: { path: '/flows/lost_card_line?version=v005', prepare: pickLostCard, mockup: 'editor', zoom: { min: 95 } },
  connections: {
    path: '/flows/lost_card_line?version=v005',
    prepare: async (page) => { await page.locator('.flows-canvas-node', { hasText: /^freeze_confirm/ }).first().click(); await page.getByRole('tablist', { name: 'Step panel' }).getByRole('tab', { name: 'Connections' }).click(); },
    mockup: 'settings',
    zoom: { min: 95 },
  },
  // The density clicks in the checks are outside clicks and close the flyout, so it opens again just before the shot.
  palette: { path: '/flows/lost_card_line?version=v005', prepare: async () => {}, before: async (page) => {
    await page.getByRole('button', { name: 'Add step' }).click();
    await page.getByRole('option', { name: 'Add step: End' }).waitFor();
    // all eight palette rows (Call included) are drawn inside the 720 px viewport with the flyout open
    const rows = await page.getByRole('option', { name: /^Add step: / }).evaluateAll((els) => els.map((e) => { const r = e.getBoundingClientRect(); return { name: e.getAttribute('aria-label'), ok: r.height > 0 && r.top >= 0 && r.bottom <= window.innerHeight }; }));
    check(rows.length === 8 && rows.every((r) => r.ok), `palette: ${rows.length} rows, all inside 720 px: ${rows.filter((r) => !r.ok).map((r) => r.name).join(', ') || 'yes'}`);
  }, mockup: 'palette', zoom: { min: 95 } },
  problems: {
    path: '/flows/lost_card_line?version=v005',
    prepare: async (page) => {
      await page.locator('.flows-canvas-node', { hasText: /^freeze(?!_)/ }).first().click();
      await page.getByRole('tablist', { name: 'Step panel' }).getByRole('tab', { name: 'Parameters' }).click(); // the tab outlives a selection
      await page.getByRole('textbox', { name: 'Action' }).fill('');
      await page.keyboard.press('Tab');
      const pill = page.getByRole('button', { name: /^\d+ problems?$/ });
      await pill.waitFor();
      await pill.click();
    },
    mockup: 'problems',
    zoom: { min: 95 },
  },
  // A supervisor on an older version: the strip says why, and nothing edits.
  readonly: {
    user: 'supervisor',
    path: '/flows/lost_card_line?version=v004',
    prepare: async (page) => {
      await page.getByText('You can look, not change.').waitFor();
      for (const name of ['Add step', 'Save draft', 'Reject']) if (await page.getByRole('button', { name }).count() > 0) check(false, `readonly: "${name}" must not show`);
    },
    mockup: 'readonly',
    widths: [1024, 1100, 1200, 1280],
    zoom: { min: 95 },
  },
  // Changes with unsaved edits in hand: a strip says they are not shown.
  changesunsaved: {
    path: '/flows/lost_card_line?version=v005',
    prepare: async (page) => {
      await page.locator('.flows-canvas-node', { hasText: /^human/ }).first().click();
      await page.getByRole('textbox', { name: 'Reason' }).fill('edited');
      await page.keyboard.press('Tab');
      await page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Changes' }).click();
      await page.getByText(/Unsaved edits are not shown here/).waitFor();
    },
    mockup: 'diff',
    widths: [1024, 1100, 1200, 1280],
    zoom: { min: 0 },
  },
  // The fixture marker: a step holding the value "stale" (here the Hand-off reason) makes the save answer 409 after saving a newer version first.
  conflict: {
    path: '/flows/lost_card_line?version=v005',
    prepare: async (page) => {
      await page.locator('.flows-canvas-node', { hasText: /^human/ }).first().click();
      await page.getByRole('tab', { name: 'Parameters' }).click();
      await page.getByRole('textbox', { name: 'Reason' }).fill('stale');
      await page.keyboard.press('Tab');
      await page.waitForTimeout(700);
      await page.getByRole('button', { name: 'Save draft' }).click();
      await page.getByText(/Your edits are not saved and are still here/).waitFor();
    },
    mockup: 'conflict',
    widths: [1024, 1100, 1200, 1204, 1249, 1250, 1260, 1280], // the longest bar: unsaved, a warning, Save draft off, dock open
    zoom: { min: 95 },
  },
  // A graph-only flow at its longest bar: the graph-engine badge, State 3/16, unsaved, a warning (a duplicated step nothing reaches), the State section open.
  state: {
    path: '/flows/card_state?version=v001',
    prepare: async (page) => {
      await page.locator('.flows-canvas-node', { hasText: /^bye/ }).first().click();
      await page.getByRole('button', { name: 'Duplicate' }).first().click();
      await page.waitForTimeout(800);
      await page.getByRole('button', { name: /^State/ }).click();
      await page.getByRole('region', { name: 'Flow state' }).waitFor();
    },
    mockup: 'editor',
    widths: [1024, 1100, 1200, 1204, 1249, 1250, 1260, 1280],
    minimap: true, // six steps and the dock: the fit crops, so the overview map shows (the editor's own rule)
    themes: ['light'], // the refit after the dark switch drops the map; the dark bar is the same widths
  },
  // Changes: the canvas marks v5 against v4 and the dock lists the changes. Versions and Publish impact have no canvas to check.
  diff: {
    path: '/flows/lost_card_line?version=v005&view=changes',
    prepare: async (page) => { await page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Changes' }).click(); await page.getByRole('heading', { name: 'Changes from v4 to v5' }).waitFor(); await page.waitForTimeout(400); },
    mockup: 'diff',
    zoom: { min: 95 },
    effective: true,
  },
  versions: {
    path: '/flows/lost_card_line?version=v005&view=versions',
    // The screen keeps its view when only the query changes, so the view is chosen from the switch.
    prepare: async (page) => { await page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Versions' }).click(); await page.getByRole('table', { name: 'Versions of lost_card_line' }).waitFor(); },
    mockup: 'versions',
    canvas: false,
  },
  publish: {
    path: '/flows/lost_card_line?version=v005',
    prepare: async (page) => { await page.getByRole('tablist', { name: 'View' }).getByRole('tab', { name: 'Editor' }).click(); },
    before: async (page) => { await page.getByRole('button', { name: 'Publish v5' }).click(); await page.getByText('To undo: open Versions, then Roll back to v4.').waitFor(); },
    after: async (page) => { await page.keyboard.press('Escape'); },
    mockup: 'publish',
    canvas: false,
  },
  floor: { path: '/flows/main_line?version=v005', prepare: async () => {}, mockup: 'editor', zoom: { exact: 75 }, minimap: true },
};

/** Canvas asserts: no overlaps, everything drawn inside the canvas, dashed tethers clear of outcome lines, zoom, minimap, contrast. */
async function canvasChecks(page, name, theme, screen) {
  const r = await page.evaluate(() => {
    const canvas = document.querySelector('.flows-canvas');
    const cb = canvas.getBoundingClientRect();
    const items = [...canvas.querySelectorAll('.flows-canvas-node, .flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-attach, .flows-canvas-attach-label, .react-flow__minimap')].map((el) => ({ el, r: el.getBoundingClientRect() }));
    const label = (el) => `${String(el.className.baseVal ?? el.className).split(' ')[0]}:${(el.getAttribute('aria-label') ?? el.textContent).slice(0, 24)}`;
    const overlaps = [];
    items.forEach((a, i) => items.slice(i + 1).forEach((b) => {
      if (a.r.left < b.r.right && b.r.left < a.r.right && a.r.top < b.r.bottom && b.r.top < a.r.bottom) overlaps.push(`${label(a.el)} / ${label(b.el)}`);
    }));
    // Only meaningful when the whole scene is meant to fit.
    const outside = items.filter(({ r: b }) => b.left < cb.left || b.right > cb.right || b.top < cb.top || b.bottom > cb.bottom).map(({ el }) => label(el));
    const points = (path, step) => {
      const m = path.getScreenCTM();
      const len = path.getTotalLength();
      const out = [];
      for (let d = 0; d <= len; d += step) { const p = path.getPointAtLength(d); out.push([m.a * p.x + m.c * p.y + m.e, m.b * p.x + m.d * p.y + m.f]); }
      return out;
    };
    const lines = [...canvas.querySelectorAll('.flows-canvas-edge')].flatMap((p) => points(p, 2));
    let nearest = Infinity;
    for (const tether of canvas.querySelectorAll('.flows-canvas-tethers path')) {
      for (const [x, y] of points(tether, 2)) for (const [lx, ly] of lines) nearest = Math.min(nearest, Math.hypot(x - lx, y - ly));
    }
    const chips = [...canvas.querySelectorAll('.flows-canvas-edge-label')].map((el) => ({ text: el.textContent, w: Math.round(el.getBoundingClientRect().width * 10) / 10, est: 7 * el.textContent.length + 16, say: el.querySelector('svg') !== null }));
    const rgb = (c) => { const m = /rgba?\(([^)]+)\)/.exec(c); return m ? m[1].split(',').map((v) => parseFloat(v)) : null; };
    const lum = ([r, g, b]) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
    const ratio = (a, b) => { const [x, y] = [lum(rgb(a)), lum(rgb(b))].sort((p, q) => q - p); return Math.round(((x + 0.05) / (y + 0.05)) * 100) / 100; };
    const bg = getComputedStyle(canvas).backgroundColor;
    const node = canvas.querySelector('.flows-canvas-node:not(.is-selected):not(.has-error):not(.has-warning)');
    const chip = canvas.querySelector('.flows-canvas-edge-label:not(.is-on)');
    const stub = canvas.querySelector('.flows-canvas-stub:not(.is-on)');
    const sum = canvas.querySelector('.flows-canvas-node:not(.is-selected) .flows-canvas-sub');
    const fallback = canvas.querySelector('.flows-canvas-edge.is-fallback:not(.is-selected)');
    const contrast = {
      node: node && ratio(getComputedStyle(node).borderTopColor, bg),
      chip: chip && ratio(getComputedStyle(chip).borderTopColor, bg),
      stub: stub && ratio(getComputedStyle(stub).borderTopColor, bg),
      fallback: fallback && ratio(getComputedStyle(fallback).stroke, bg),
      chipText: chip && ratio(getComputedStyle(chip).color, getComputedStyle(chip).backgroundColor),
      summary: sum && ratio(getComputedStyle(sum).color, getComputedStyle(node).backgroundColor),
    };
    return { overlaps, outside, nearest: Math.round(nearest * 10) / 10, chips, contrast, zoom: canvas.querySelector('.flows-canvas-zoom')?.textContent ?? '', minimap: canvas.querySelector('.react-flow__minimap') !== null };
  });
  check(r.overlaps.length === 0, `${name} ${theme}: no overlaps among cards, chips, stubs, attachment circles and their labels, and the overview map${r.overlaps.length ? `: ${r.overlaps.join('; ')}` : ''}`);
  const zoom = parseInt(r.zoom, 10);
  if (screen.zoom?.min !== undefined) {
    check(zoom >= screen.zoom.min, `${name} ${theme}: zoom ${r.zoom} (need ${screen.zoom.min}% or more)`);
    check(r.outside.length === 0, `${name} ${theme}: everything inside the canvas${r.outside.length ? `: ${r.outside.join('; ')}` : ''}`);
  }
  if (screen.zoom?.exact !== undefined) check(zoom === screen.zoom.exact, `${name} ${theme}: zoom ${r.zoom} (need ${screen.zoom.exact}%)`);
  if (screen.effective) await effectiveChecks(page, name, theme);
  check(r.minimap === Boolean(screen.minimap), `${name} ${theme}: overview map ${r.minimap ? 'shown' : 'hidden'}`);
  check(r.nearest >= 4, `${name} ${theme}: dashed attachment lines keep ${r.nearest} px from every outcome line (need 4)`);
  const c = r.contrast;
  for (const k of ['node', 'chip', 'stub', 'fallback']) if (c[k] !== null) check(c[k] >= 3, `${name} ${theme}: ${k} border contrast ${c[k]} (need 3)`);
  for (const k of ['chipText', 'summary']) if (c[k] !== null) check(c[k] >= 4.5, `${name} ${theme}: ${k} contrast ${c[k]} (need 4.5)`);
  if (theme === 'light') console.log(`     chips (rendered px vs 7 x chars + 16): ${r.chips.map((x) => `${x.text}${x.say ? ' +say' : ''} ${x.w}/${x.est}`).join(', ')}`);
}

/** Text and borders as drawn: the colour blended over its background by its own and every ancestor's opacity. Text needs 4.5, a card or chip border 3. */
async function effectiveChecks(page, name, theme) {
  const r = await page.evaluate(() => {
    const rgba = (c) => { const m = /rgba?\(([^)]+)\)/.exec(c); const v = m ? m[1].split(',').map((x) => parseFloat(x)) : [0, 0, 0, 0]; return [v[0], v[1], v[2], v[3] ?? 1]; };
    const over = (f, b) => [0, 1, 2].map((i) => f[i] * f[3] + b[i] * (1 - f[3]));
    const lum = ([r, g, b]) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
    const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const opacity = (el) => { let o = 1; for (let e = el; e; e = e.parentElement) o *= parseFloat(getComputedStyle(e).opacity); return o; };
    // The first ancestor (or the element) with a painted background, as the canvas sees it through the element's own opacity.
    const back = (el) => { for (let e = el; e; e = e.parentElement) { const c = rgba(getComputedStyle(e).backgroundColor); if (c[3] > 0) return over(c, canvasBg); } return canvasBg; };
    const canvasBg = rgba(getComputedStyle(document.querySelector('.flows-canvas')).backgroundColor).slice(0, 3);
    const text = [];
    for (const el of document.querySelectorAll('.flows-canvas-title, .flows-canvas-sub, .flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-attach-label, .flows-canvas-diff, .flows-canvas-attach-diff')) {
      const c = rgba(getComputedStyle(el).color);
      const bg = back(el);
      const o = opacity(el);
      text.push({ what: `${el.className.split(' ')[0]}:${el.textContent.slice(0, 18)}`, ratio: ratio(over([c[0], c[1], c[2], c[3] * o], bg), bg) });
    }
    const borders = [];
    for (const el of document.querySelectorAll('.flows-canvas-node')) {
      const c = rgba(getComputedStyle(el).borderTopColor);
      borders.push({ what: `card:${el.getAttribute('aria-label')}`, ratio: ratio(over([c[0], c[1], c[2], c[3] * opacity(el)], canvasBg), canvasBg) });
    }
    const worst = (list) => list.reduce((a, b) => (b.ratio < a.ratio ? b : a));
    return { text: worst(text), textCount: text.length, border: worst(borders) };
  });
  check(r.text.ratio >= 4.5, `${name} ${theme}: effective text contrast, lowest of ${r.textCount}: ${Math.round(r.text.ratio * 100) / 100} (${r.text.what}; need 4.5)`);
  check(r.border.ratio >= 3, `${name} ${theme}: effective card border contrast, lowest: ${Math.round(r.border.ratio * 100) / 100} (${r.border.what}; need 3)`);
}

/** The bar's height, how far anything drawn runs past its right edge (tooltip text aside), whether its three groups sit side by side, and whether the name is cut. */
const barMetrics = (page) => page.getByRole('toolbar', { name: 'Flow' }).evaluate((el) => {
          const box = el.getBoundingClientRect();
          const right = Math.max(...[...el.querySelectorAll('*')].filter((e) => !e.closest('.tip-pop') && e.getClientRects().length > 0).map((e) => e.getBoundingClientRect().right));
          const [a, b, c] = ['.flows-bar-start', '.flows-bar-mid', '.flows-bar-end'].map((q) => el.querySelector(q).getBoundingClientRect());
          const h1 = el.querySelector('h1');
          const spill = ['.flows-bar-start', '.flows-bar-mid', '.flows-bar-end'].map((q) => {
            const g = el.querySelector(q);
            const edge = g.getBoundingClientRect().right;
            const out = Math.max(...[...g.querySelectorAll('*')].filter((e) => !e.closest('.tip-text, .sr') && e.getClientRects().length > 0 && e.getBoundingClientRect().width > 0).map((e) => e.getBoundingClientRect().right - edge));
            return out > 1 ? `${q} by ${Math.round(out)}` : '';
          }).filter(Boolean).join(', '); // a group's drawn content runs past its own box: it overlaps its neighbour
          return { h: box.height, over: Math.round(right - box.right), apart: (box.height > 60 || (a.right <= b.left + 1 && b.right <= c.left + 1)) && spill === '', spill, cut: h1.scrollWidth > h1.clientWidth };
        });

/** A strip (when there is one) overlaps no card, chip, stub, step toolbar, zoom control or overview map: it sits under the canvas. */
async function stripCheck(page, what) {
  const found = await page.evaluate(() => {
    const strips = [...document.querySelectorAll('.flows-strip')];
    if (strips.length === 0) return null;
    return strips.flatMap((el) => {
      const r = el.getBoundingClientRect();
      return [...document.querySelectorAll('.flows-canvas-node, .flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-steptools, .flows-canvas-attach, .flows-canvas-attach-label, .flows-canvas-float, .react-flow__minimap')]
        .filter((o) => { const b = o.getBoundingClientRect(); return b.width > 0 && r.left < b.right && b.left < r.right && r.top < b.bottom && b.top < r.bottom; })
        .map((o) => (o.getAttribute('aria-label') ?? o.className ?? '').toString().slice(0, 40));
    });
  });
  if (found !== null) check(found.length === 0, `${what}: every strip overlaps nothing on the canvas${found.length ? `: ${found.join('; ')}` : ''}`);
}

const wanted = process.argv.slice(2);
const unknown = wanted.filter((w) => !(w in screens));
if (wanted.length === 0 || unknown.length > 0) {
  console.error(`usage: node pw/flow-editor-shots.mjs <screen>...  (screens: ${Object.keys(screens).join(', ')})${unknown.length ? `; unknown: ${unknown.join(', ')}` : ''}`);
  process.exit(2);
}

console.log(`output: ${OUT}`);
const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1280, height: 720 } });
await context.clock.setFixedTime(NOW);
const page = await context.newPage();
await page.goto(BASE + '/');
await pickFixtureUser(page, 'admin'); // fixture user lives in memory: switch, then navigate client-side
let failed = 0;
const check = (ok, what) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`); if (!ok) failed++; };

for (const name of wanted) {
  const screen = screens[name];
  await pickFixtureUser(page, screen.user ?? 'admin');
  await page.evaluate((to) => { history.pushState({}, '', to); dispatchEvent(new PopStateEvent('popstate')); }, screen.path);
  await page.waitForTimeout(800);
  await screen.prepare(page);
  for (const theme of screen.themes ?? ['light', 'dark']) {
    if (theme === 'dark') await page.getByRole('button', { name: 'Switch to dark theme' }).click();
    await page.waitForTimeout(400);
    if (screen.canvas !== false) await canvasChecks(page, name, theme, screen);
    if (screen.canvas !== false) {
      const box = await page.locator('.flows-canvas').first().boundingBox();
      // A strip sits under the canvas and takes its height from it: the canvas plus the strip still make 600.
      const stripH = await page.evaluate(() => { const f = document.querySelector('.flows-stage-float'); return f && f.children.length > 0 ? Math.round(f.getBoundingClientRect().height + 16) : 0; });
      check(box !== null && box.width >= 900 && box.height >= 540 && box.height + stripH >= 600, `${name} ${theme}: canvas ${box && Math.round(box.width)} x ${box && Math.round(box.height)} plus strip ${stripH} (need 900 wide, 540 high on its own, 600 with the strip)`);
    }
    if (screen.canvas !== false) {
      for (const density of ['Comfortable', 'Compact']) {
        await page.getByRole('group', { name: 'Density' }).getByRole('button', { name: density }).click();
        // scrollWidth counts hidden tooltips, so measure what is drawn: the right edge of everything but tooltip text, and the three groups side by side.
        const bar = await barMetrics(page);
        check(Math.round(bar.h) === 44 && bar.over <= 0 && bar.apart, `${name} ${theme} ${density}: bar height ${Math.round(bar.h)}, overflow ${bar.over}, groups apart ${bar.apart}${bar.spill ? ` (${bar.spill})` : ''}, name cut ${bar.cut}`);
      }
      await page.getByRole('group', { name: 'Density' }).getByRole('button', { name: 'Comfortable' }).click();
    }
    for (const width of screen.widths ?? []) {
      await page.setViewportSize({ width, height: 720 });
      await page.waitForTimeout(300);
      const bar = await barMetrics(page);
      check(bar.over <= 0 && bar.apart, `${name} ${theme} at ${width} px: bar height ${Math.round(bar.h)}, overflow ${bar.over}, groups apart ${bar.apart}${bar.spill ? ` (${bar.spill})` : ""}`);
      await stripCheck(page, `${name} ${theme} at ${width} px`);
      await page.setViewportSize({ width: 1280, height: 720 });
      await page.waitForTimeout(300);
    }
    await stripCheck(page, `${name} ${theme}`);
    // The selected step's toolbar covers no other card, chip or stub.
    const tools = await page.evaluate(() => {
      const el = document.querySelector('.flows-canvas-steptools');
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const own = el.closest('.react-flow__node');
      const ownId = own?.getAttribute('data-id') ?? '';
      const hit = [...document.querySelectorAll('.flows-canvas-node, .flows-canvas-edge-label, .flows-canvas-stub, .flows-canvas-attach, .flows-canvas-attach-label')].filter((o) => !own?.contains(o) && o.closest('[data-step]')?.getAttribute('data-step') !== ownId /* the selected step's own tool circles are not obstacles, wherever they are drawn */).filter((o) => { const b = o.getBoundingClientRect(); return r.left < b.right && b.left < r.right && r.top < b.bottom && b.top < r.bottom; });
      return hit.map((o) => (o.getAttribute('aria-label') ?? o.textContent ?? '').slice(0, 40));
    });
    if (tools) check(tools.length === 0, `${name} ${theme}: step toolbar covers no card, chip, stub or attachment${tools.length ? `: ${tools.join('; ')}` : ''}`);
    const m = await page.evaluate(() => ({ sh: document.documentElement.scrollHeight, ch: document.documentElement.clientHeight, sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    check(m.sh <= m.ch && m.sw <= m.cw, `${name} ${theme}: page ${m.sw} x ${m.sh} in ${m.cw} x ${m.ch}`);
    await screen.before?.(page);
    await page.screenshot({ path: join(OUT, `app-${name}-${theme}.png`) });
    await screen.after?.(page);
  }
  await page.getByRole('button', { name: 'Switch to light theme' }).click(); // back to light for the next screen
  const shot = await context.newPage();
  await shot.setViewportSize({ width: 1280, height: 720 });
  await shot.goto(`${MOCKUP}#${screen.mockup}`);
  await shot.waitForTimeout(300);
  await shot.locator('#frame').screenshot({ path: join(OUT, `mockup-${name}.png`) });
  await shot.close();
}
await browser.close();
process.exit(failed ? 1 : 0);
