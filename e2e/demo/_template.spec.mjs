// Template for a narrated demo spec. Copy to e2e/demo/<id>.spec.mjs and edit. Never run as is: playwright.config.mjs ignores files starting with "_".
// Kit docs: demos/narration-kit.md. Per demo you also add demos/<id>/narration.json ([{ id, text, caption? }]) and demos/<id>/README.md.
// The video is 1920x1080 with a browser frame (tab strip, address bar with the real URL) added by kase.open(): nothing to do here. The page viewport is 1920x984.
// Before a take: scripts/demo_narration.sh <id>  (clips + durations.json in $DEMO_OUT/<id>/narration).
// Run: DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/<id>.spec.mjs   (offline: DEMO_FIXTURES=1, see the doc)
// Then: node scripts/demo_narrated_mux.mjs $DEMO_OUT/<id> $DEMO_OUT/<id>/admin.webm demos/<id>/<id>-demo.mp4
import { test, expect, signIn, useRole, CONSOLE, FIXTURES } from './lib.mjs';
import { narrator, loadLines, fixtureRunOk } from './narrate.mjs';

const ID = 'xx-template'; // the demo id: the folder demos/<ID> and the case id (the title's first word)

test(`${ID} what this demo shows`, async ({ kase }) => {
  // keep this guard: only a fixture run against a local dev server (not the live console) may skip DEMO_CONFIRM
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this drives the live console. Set DEMO_CONFIRM=1.');
  const { context, page } = await kase.open('admin');
  const n = narrator(kase, loadLines(ID), { page });
  try {
    await signIn(context, 'admin');
    await page.goto(`${CONSOLE}/overview`);
    await useRole(page, 'admin');
    await n.marker(); // once, after the first load: the black flash that syncs the voice to the video
    await n.say('intro'); // logs the cue, shows the caption, waits the clip's length
    await expect(page.getByRole('main')).toBeVisible();
    const speaking = await n.say('look-at-cards', { wait: false }); // the action runs while the voice talks
    await page.getByRole('main').hover();
    await speaking.done();
  } finally {
    n.write(); // $DEMO_OUT/<ID>/cues.json
  }
});
