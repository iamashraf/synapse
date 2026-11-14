// Run: node lib/no-overflow.selftest.mjs (needs Chrome at the macOS path; skips otherwise).
import { existsSync } from 'node:fs';
import { chromium } from 'playwright';
import { findOverflow } from './no-overflow.mjs';

const executablePath = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
if (!existsSync(executablePath)) {
  console.log('no-overflow selftest: SKIPPED (no Chrome)');
  process.exit(0);
}
const browser = await chromium.launch({ executablePath });
try {
  const page = await browser.newPage();
  await page.setContent(`<body><div id="bad" style="width:50px;height:20px;overflow:hidden;white-space:nowrap">a very long clipped sentence</div>
    <div id="ok" style="width:200px">fine</div></body>`);
  const found = await findOverflow(page);
  const ids = found.map((f) => f.text);
  if (found.length !== 1 || !ids[0].startsWith('a very long')) throw new Error(`expected only the clipped box, got ${JSON.stringify(found)}`);
  console.log('no-overflow selftest: ok');
} finally {
  await browser.close();
}
