/* global console, process, history, dispatchEvent, PopStateEvent, URL, Buffer, document, getComputedStyle */
// Tables fit their frame: at 1280x720 no table is wider than its scroll box and every cell's content is fully visible;
// at 360x740 a wider table may scroll inside its box, but never widens the page.
// Run: npm run dev:shots (fixtures, pinned "now", port 5174), then node pw/table-fit.mjs
import { createRequire } from 'node:module';
import { pickFixtureUser } from './pick.mjs';

let chromium;
try {
  ({ chromium } = createRequire(process.env.PW_FROM ?? new URL('../../../../e2e/package.json', import.meta.url))('playwright'));
} catch {
  console.error('playwright not found: run npm ci in e2e/ or set PW_FROM to a package.json that has it');
  process.exit(2);
}
const NOW = new Date(process.env.FIXTURE_NOW ?? '2026-11-13T14:02:11Z');
const BASE = process.env.BASE ?? 'http://127.0.0.1:5174';
// Live-sized rows the plain fixtures lack, added through the screen before measuring.
// Documents: the longest bank document (knowledge/docs/fees-international-payments-2025.md), then a worst case the upload allows:
// a name at the 41-character limit, a title with one long unbroken word (titles are untrusted text) and every topic.
const upload = async (page, name, title, topics) => {
  await page.getByLabel('File', { exact: true }).setInputFiles({ name: `${name}.md`, mimeType: 'text/markdown', buffer: Buffer.from(`# ${title}\n\ntext`) });
  for (const t of topics) await page.getByRole('checkbox', { name: t }).check();
  await page.getByRole('button', { name: 'Upload as draft' }).click();
  await page.getByText('Uploaded as a draft.').waitFor();
  await page.getByRole('cell', { name, exact: true }).waitFor();
};
const uploadLongDocs = async (page) => {
  await upload(page, 'fees-international-payments-2025', 'International payment fees (2025 edition, superseded)', ['Fees', 'International', 'Payments']);
  const all = await page.getByRole('group', { name: 'Topics' }).getByRole('checkbox').evaluateAll((boxes) => boxes.map((b) => b.parentElement.textContent.trim()));
  await upload(page, `z${'-name'.repeat(8)}`, 'Statementsinlargeprintbrailleoraudioforeveryone and more words', all);
  // Withdrawn is the widest status pill (the j5 cut showed "Withdra..."): approve the worst-case row, withdraw it, back to the list.
  const name = `z${'-name'.repeat(8)}`;
  await page.getByRole('cell', { name, exact: true }).click();
  for (const [open, confirm] of [['Approve', 'Approve'], ['Withdraw', 'Withdraw document']]) {
    await page.getByRole('button', { name: open, exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('textbox').fill(name);
    await dialog.getByRole('button', { name: confirm, exact: true }).click();
    await dialog.waitFor({ state: 'hidden' });
  }
  await page.getByText('Withdrawn. The knowledge agent can no longer find it.').waitFor();
  await page.evaluate(() => { history.pushState({}, '', '/knowledge/documents'); dispatchEvent(new PopStateEvent('popstate')); });
  await page.getByRole('row').filter({ has: page.getByRole('cell', { name, exact: true }) }).getByText('Withdrawn', { exact: true }).waitFor();
};
// Users: a team name at the 64-character limit (users_api TEAM_NAME), given to one person.
const TEAM = 'Customer services complaints and bereavement support north west';
const longTeam = async (page) => {
  await page.getByRole('button', { name: 'Teams' }).click();
  await page.getByLabel('New team name').fill(TEAM);
  await page.getByRole('button', { name: 'Create team' }).click();
  await page.getByText(`Team ${TEAM} created.`).waitFor();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Assign a team to demo-agent-3' }).click();
  await page.getByRole('combobox', { name: 'Team' }).click();
  await page.locator('[role="listbox"]:visible').getByRole('option', { name: TEAM }).click();
  await page.getByRole('button', { name: 'Move demo-agent-3' }).click();
  await page.getByRole('cell', { name: TEAM }).waitFor();
};
const prepare = { '/knowledge/documents': uploadLongDocs, '/users': longTeam };
const pages = [
  ['admin', '/knowledge/documents'],
  ['admin', '/flows'],
  ['admin', '/lines'],
  ['admin', '/tools'],
  ['admin', '/users'],
  ['supervisor', '/audit'],
  ['supervisor', '/knowledge/answers'],
  ['supervisor', '/wall'],
  ['supervisor', '/quality'],
];
// Wide tables that scroll sideways on purpose at 1280 (sticky first column, edge shadow); checked only for page overflow.
const scrollsOnPurpose = new Set((process.env.SCROLL_OK ?? '/wall').split(',').filter(Boolean));

const browser = await chromium.launch();
let failed = 0;
for (const [role, path] of pages) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 } });
  await ctx.clock.setFixedTime(NOW);
  const page = await ctx.newPage();
  await page.goto(BASE + '/');
  await pickFixtureUser(page, role);
  await page.evaluate((to) => { history.pushState({}, '', to); dispatchEvent(new PopStateEvent('popstate')); }, path);
  await page.waitForTimeout(900);
  await prepare[path]?.(page); // fixture rows live in this page's memory: added once at 1280, then the same page is narrowed to 360
  for (const [width, height] of [[1280, 720], [360, 740]]) {
    await page.setViewportSize({ width, height });
    await page.waitForTimeout(200);
    const r = await page.evaluate(() => {
      const doc = document.documentElement;
      const out = { pageScroll: doc.scrollWidth > doc.clientWidth + 1, pushesMain: false, tables: [] };
      const mainRight = document.querySelector('main').getBoundingClientRect().right;
      for (const wrap of document.querySelectorAll('main .tblwrap')) {
        const box = wrap.getBoundingClientRect();
        if (box.right > mainRight + 1) out.pushesMain = true; // a scroller wider than the page column: main itself scrolls sideways
        // the box the table must fit: the wrapper, or an outer feature scroller if it is narrower
        let frame = wrap;
        for (let n = wrap.parentElement; n && n.tagName !== 'MAIN'; n = n.parentElement) {
          if (n.clientWidth < frame.clientWidth) frame = n;
        }
        const table = wrap.querySelector('table');
        const cut = [];
        for (const cell of wrap.querySelectorAll('td, th')) {
          if (getComputedStyle(cell).display === 'none') continue;
          const c = cell.getBoundingClientRect();
          const inner = cell.scrollWidth > cell.clientWidth + 1;
          if (c.right > Math.min(box.right, frame.getBoundingClientRect().right) + 1 || inner) cut.push((cell.textContent ?? '').trim().slice(0, 30));
        }
        out.tables.push({ label: table?.getAttribute('aria-label'), table: Math.round(table?.getBoundingClientRect().width ?? 0), frame: frame.clientWidth, cut: cut.slice(0, 6), cutCount: cut.length });
      }
      return out;
    });
    const strict = width >= 1280 && !scrollsOnPurpose.has(path);
    for (const t of r.tables) {
      const bad = strict && (t.table > t.frame + 1 || t.cutCount > 0);
      if (bad) failed++;
      console.log(`${bad ? 'FAIL' : 'ok  '} ${width} ${role} ${path} [${t.label}] table ${t.table} in ${t.frame}${t.cutCount ? ` cut ${t.cutCount}: ${t.cut.join(' | ')}` : ''}`);
    }
    if (!r.tables.length) { failed++; console.log(`FAIL ${width} ${role} ${path}: no table (wrong role or page not built?)`); }
    if (r.pushesMain) { failed++; console.log(`FAIL ${width} ${role} ${path}: a table box runs past main`); }
    if (r.pageScroll) { failed++; console.log(`FAIL ${width} ${role} ${path}: page scrolls sideways`); }
  }
  await ctx.close();
}
await browser.close();
process.exit(failed ? 1 : 0);
