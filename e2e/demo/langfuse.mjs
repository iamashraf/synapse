// Langfuse sign-in shared by the demo specs. No playwright import: node --test can load it.
import { readFileSync } from 'node:fs';

// Langfuse v4.79's field has a "Show password" button whose label also matches getByLabel('Password'): select the input itself.
export const PASSWORD_INPUT = 'input[type=password]';

// Signs in with the password read from its file into the field (never printed). `expect` is playwright's.
export async function signInLangfuse(l, expect, { base, user, passwordFile }) {
  await l.goto(`${base}/auth/sign-in`);
  await l.getByLabel('Email').fill(user);
  const pw = l.locator(PASSWORD_INPUT);
  await expect(pw, 'the password field masks its value').toHaveAttribute('type', 'password');
  try {
    await pw.fill(readFileSync(passwordFile, 'utf8').trim());
    await l.getByRole('button', { name: /^Sign in$/ }).click();
    await expect.poll(() => new URL(l.url()).pathname.startsWith('/auth'), { message: 'signed in to Langfuse', timeout: 30000 }).toBe(false);
  } catch (e) {
    await pw.fill('').catch(() => {}); // a failure snapshot must not hold the value
    throw e;
  }
}
