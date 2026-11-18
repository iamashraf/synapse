// S0 smoke: sign in as admin and as supervisor in a real browser, screenshot each landing screen. FREE: no model call.
import { test, expect, CONSOLE, signIn } from './lib.mjs';

test('S0 sign in as admin and supervisor', async ({ kase }) => {
  for (const role of ['admin', 'supervisor']) {
    const { context, page } = await kase.open(role);
    await signIn(context, role);
    await page.goto(CONSOLE);
    await page.waitForLoadState('networkidle');
    await expect(page.getByText(/sign in/i)).toHaveCount(0);
    await page.waitForTimeout(1500); // let a viewer see the screen in the video
    await kase.shot(page, `${role}-landing`);
  }
});
