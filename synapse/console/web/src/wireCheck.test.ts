import { afterEach, describe, expect, it } from 'vitest';
import { checkDir } from '../scripts/wire-check.mjs';
import { makeFolder, removeFolder } from '../scripts/wire-check-testkit.mjs';
import { fixtureCalls, fixtureCallDetails, wireCallDetail, wireCallList, callList } from './api/fixtures/data';

const dirs: string[] = [];
afterEach(() => {
  for (const dir of dirs.splice(0)) removeFolder(dir);
});
function folder(files: Record<string, unknown>): string {
  const dir = makeFolder(files);
  dirs.push(dir);
  return dir;
}

const me = { user: { id: 'u1', name: 'Ava', role: 'agent' }, permissions: [], nav: [], csrf: 'c', live_updates: true };
const detail = fixtureCallDetails[0];
if (!detail || !fixtureCalls[0]) throw new Error('fixtures missing');

describe('wire-check', () => {
  it('passes valid files of every kind and counts them', () => {
    const dir = folder({
      'me.json': me,
      'health.json': { ok: true, dev_banner: false },
      'calls.json': wireCallList(callList(fixtureCalls)),
      [`call-${'a'.repeat(32)}.json`]: wireCallDetail(detail),
      'sse-banner.json': { event: 'banner', id: '1', data: { tone: 'info', message: 'hi' } },
      'error-404-not_found.json': { error: { code: 'not_found', message: 'no', ref: 'e-1' } },
      'notes.json': {},
    });
    const result = checkDir(dir);
    expect(result).toMatchObject({ failed: 0, checked: 6, skipped: 1 });
    expect(result.lines).toContain('not checked notes.json');
  });

  it('accepts a null where the gateway may send one and still fails a wrong type', () => {
    const list = wireCallList(callList(fixtureCalls));
    const first = list.items[0];
    const ok = checkDir(folder({ 'calls.json': { ...list, items: [{ ...first, step: null, started_at: null, tier: null }, { ...first, id: null }] } }));
    expect(ok.failed).toBe(0);
    const bad = checkDir(folder({ 'calls.json': { ...list, items: [{ ...first, id: 5 }] } }));
    expect(bad.failed).toBe(1);
    const nulls = checkDir(folder({ 'calls.json': { ...list, items: [{ ...first, line: null, flow: null, version: null }] } }));
    expect(nulls.failed).toBe(0);
    expect(checkDir(folder({ 'calls.json': { ...list, items: [{ ...first, line: 5 }] } })).failed).toBe(1);
  });

  it('names the field, expected and received type of a broken file', () => {
    const result = checkDir(folder({ 'me.json': { ...me, user: { ...me.user, id: 7 } } }));
    expect(result.failed).toBe(1);
    expect(result.lines).toContain('FAIL me.json: $.user.id: expected string, got number');
  });

  it('fails an sse event the parser refuses and an error body without a ref', () => {
    const result = checkDir(folder({
      'sse-banner.json': { event: 'banner', id: '1', data: { tone: 'loud' } },
      'error-500-boom.json': { error: { code: 'boom', message: 'x' } },
    }));
    expect(result.failed).toBe(2);
    expect(result.lines.join('\n')).toMatch(/FAIL sse-banner.json: parseLiveEvent returned undefined/);
    expect(result.lines.join('\n')).toMatch(/FAIL error-500-boom.json: \$\.error\.ref: expected string, got missing/);
  });

  it('fails loudly with no folder or no json', () => {
    expect(() => checkDir(undefined)).toThrow(/WIRE_DIR/);
    expect(() => checkDir(folder({}))).toThrow(/no \.json/);
  });
});
