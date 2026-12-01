// Helpers for the platform demos that need a fresh staff login (PL02, PL03): made-up names and passwords, and the console API calls that
// create, activate and disable a user. Used off camera, by the console's own routes (POST /api/users, /api/activate, /api/users/{id}/disable).
// Passwords and invite codes are never logged or written to a file.
import { randomBytes } from 'node:crypto';
import { expect, CONSOLE } from './lib.mjs';

const origin = new URL(CONSOLE).origin;
export const freshName = (prefix) => `${prefix}-${randomBytes(3).toString('hex')}`; // 3 to 32 chars: lower case, digits, hyphen
export const strongPassword = () => `Demo-${randomBytes(9).toString('base64url')}-x9`; // 12+ chars, 8+ distinct, not the username

export async function post(context, path, csrf, data) {
  const r = await context.request.post(`${CONSOLE}${path}`, { data, headers: { 'x-csrf-token': csrf, origin } });
  expect(r.ok(), `POST ${path} answered ${r.status()}`).toBe(true);
  return r.status() === 204 ? null : r.json();
}
// A signed-in admin or supervisor context makes a user: returns { id, code } (the one-time invite code stays in memory).
export async function createUser(context, csrf, name, roles) {
  const r = await post(context, '/api/users', csrf, { name, roles });
  return { id: r.user.id, code: r.invite.code };
}
export const disableUser = (context, csrf, id) => post(context, `/api/users/${id}/disable`, csrf, {});
export async function activate(context, name, code, password) {
  const r = await context.request.post(`${CONSOLE}/api/activate`, { data: { username: name, invite_code: code, new_password: password }, headers: { origin } });
  expect(r.status(), 'activate').toBe(204);
}
// Sign in with a password the demo chose itself (roster logins go through lib.mjs signIn). Returns the CSRF token.
export async function loginAs(context, name, password) {
  const r = await context.request.post(`${CONSOLE}/api/login`, { data: { username: name, password }, headers: { origin } });
  expect(r.status(), `sign in as ${name}`).toBe(204);
  return (await (await context.request.get(`${CONSOLE}/api/me`)).json()).csrf;
}
