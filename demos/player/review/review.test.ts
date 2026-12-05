// @vitest-environment node
// Review flow: staging, approve and reject, the review server, the commit script and the pre-commit check.
// Each test works in its own temporary folder (a git repo where needed); nothing touches this checkout.
import { execFileSync } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { main, planCommit } from './commit.ts';
import { stagedVideoProblems } from './hook.ts';
import { createReviewServer, type Runner } from './server.ts';
import { stageTake } from './stage.ts';
import { approve, CHECKLIST, listTakes, loadApproved, reject, takeMp4 } from './store.ts';

const git = (root: string, ...args: string[]) => execFileSync('git', args, { cwd: root, encoding: 'utf8' }).trim();

/** A tiny repo with one demo, x, and a fake video to stage. */
function repo(): { root: string; video: string } {
  const root = mkdtempSync(join(tmpdir(), 'review-'));
  mkdirSync(join(root, 'demos/x'), { recursive: true });
  writeFileSync(join(root, 'demos/demo.md'), '## Features\n\n### A. Area\n\n| [x](x/GUIDE.md) |\n\n## Demos\n\n| [x](x/GUIDE.md) |\n\n## End\n');
  writeFileSync(join(root, 'demos/x/README.md'), '# X\n\nShows x.\n');
  writeFileSync(join(root, 'demos/x/GUIDE.md'), '# X by hand\n');
  writeFileSync(join(root, 'demos/x/narration.json'), '[{"id":"a","text":"Hello there."}]');
  writeFileSync(join(root, '.gitignore'), 'results/\n');
  git(root, 'init', '-q', '-b', 'main');
  git(root, 'config', 'user.email', 'test@example.com');
  git(root, 'config', 'user.name', 'Test');
  git(root, 'config', 'commit.gpgsign', 'false');
  git(root, 'add', '.');
  git(root, 'commit', '-q', '-m', 'init');
  mkdirSync(join(root, 'results'));
  const video = join(root, 'results/take.mp4'); // ignored, like a recorder's output
  writeFileSync(video, 'fake video bytes');
  return { root, video };
}

const stage = (root: string, video: string) => stageTake(root, 'x', video, 'abc123', () => 12.5, () => -16.2);

describe('staging and decisions', () => {
  it('stages numbered takes with hash, size, loudness and captions', () => {
    const { root, video } = repo();
    const t1 = stage(root, video);
    const t2 = stage(root, video);
    expect([t1.take, t2.take]).toEqual([1, 2]);
    expect(t1).toMatchObject({ slug: 'x', size: 16, duration: 12.5, lufs: -16.2, specCommit: 'abc123' });
    expect(t1.sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(t1.captions[0]?.text).toBe('Hello there.');
    expect(listTakes(root).map((t) => [t.take, t.status])).toEqual([[2, 'pending'], [1, 'pending']]);
    expect(() => stageTake(root, 'nope', video, null)).toThrow(/no demo folder/);
  });

  it('takes the caption times from the schedule.json next to the video, spoken lines only', () => {
    const { root, video } = repo();
    writeFileSync(join(root, 'demos/x/narration.json'), '[{"id":"a","text":"Hello."},{"id":"skipped","text":"Wait."},{"id":"b","text":"Bye."}]');
    writeFileSync(join(video, '..', 'schedule.json'), JSON.stringify([{ lines: [{ id: 'a', final: 0.5 }] }, { lines: [{ id: 'b', final: 7 }] }]));
    expect(stage(root, video).captions).toEqual([{ id: 'a', text: 'Hello.', start: 0.5, end: 7 }, { id: 'b', text: 'Bye.', start: 7, end: 12.5 }]);
  });

  it('approves only an unchanged take, and a new approval replaces the old one', () => {
    const { root, video } = repo();
    stage(root, video);
    stage(root, video);
    const a = approve(root, 'x', 1, 'good', [...CHECKLIST, 'not on the list']);
    expect(a.checklist).toEqual([...CHECKLIST]);
    expect(loadApproved(root)['x']?.take).toBe(1);
    approve(root, 'x', 2, 'better', []);
    expect(loadApproved(root)['x']).toMatchObject({ take: 2, note: 'better' });
    expect(listTakes(root).find((t) => t.take === 1)?.status).toBe('pending');
    appendFileSync(takeMp4(root, 'x', 1), 'tampered');
    expect(() => approve(root, 'x', 1, '', [])).toThrow(/changed after it was staged/);
  });

  it('rejects with a note, withdraws an approval and changes nothing tracked', () => {
    const { root, video } = repo();
    stage(root, video);
    approve(root, 'x', 1, '', []);
    reject(root, 'x', 1, 'voice clipped at 0:40');
    expect(listTakes(root)[0]).toMatchObject({ status: 'rejected', note: 'voice clipped at 0:40' });
    expect(loadApproved(root)['x']).toBeUndefined();
    expect(git(root, 'status', '--porcelain')).toBe('');
  });
});

describe('review server', () => {
  const servers: { close: () => void }[] = [];
  afterEach(() => { servers.splice(0).forEach((s) => { s.close(); }); });

  async function start(root: string, run: Runner) {
    const token = 'a'.repeat(32);
    const server = createReviewServer({ root, token, run });
    servers.push(server);
    await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
    const origin = `http://127.0.0.1:${String((server.address() as AddressInfo).port)}`;
    const base = `${origin}/${token}/`;
    const post = (path: string, body: unknown, headers: Record<string, string> = {}) => fetch(base + path, {
      method: 'POST', body: JSON.stringify(body),
      headers: { 'Content-Type': 'application/json', Origin: origin, 'X-Review-Token': token, ...headers },
    });
    return { origin, base, post };
  }

  it('serves the review page, state and media only under the token', async () => {
    const { root, video } = repo();
    mkdirSync(join(root, 'demos/player/assets'), { recursive: true });
    for (const f of ['app.js', 'app.css', 'manifest.js']) writeFileSync(join(root, 'demos/player/assets', f), `/* ${f} */`);
    stage(root, video);
    const { origin, base } = await start(root, vi.fn());
    expect((await fetch(`${origin}/`)).status).toBe(404);
    expect((await fetch(`${origin}/${'b'.repeat(32)}/api/state`)).status).toBe(404);
    const page = await (await fetch(base)).text();
    expect(page).toContain('assets/review.js');
    expect(await (await fetch(`${base}assets/review.js`)).text()).toContain('DEMO_REVIEW = true');
    const state = (await (await fetch(`${base}api/state`)).json()) as { takes: { status: string }[] };
    expect(state.takes[0]?.status).toBe('pending');
    const media = await fetch(`${base}media/x/take-1.mp4`, { headers: { Range: 'bytes=0-3' } });
    expect(media.status).toBe(206);
    expect(await media.text()).toBe('fake');
  });

  it('accepts writes only from its own origin with the token and a JSON body', async () => {
    const { root, video } = repo();
    stage(root, video);
    const { post } = await start(root, vi.fn());
    expect((await post('api/approve', { slug: 'x', take: 1 }, { Origin: 'http://evil.example' })).status).toBe(403);
    expect((await post('api/approve', { slug: 'x', take: 1 }, { 'X-Review-Token': 'wrong' })).status).toBe(403);
    expect((await post('api/approve', { slug: 'x', take: 1 }, { 'Content-Type': 'text/plain' })).status).toBe(403);
    expect(loadApproved(root)['x']).toBeUndefined();
    expect((await post('api/approve', { slug: 'x', take: 9 })).status).toBe(400);
    const ok = await post('api/approve', { slug: 'x', take: 1, note: 'fine', checklist: [...CHECKLIST] });
    expect(ok.status).toBe(200);
    expect(loadApproved(root)['x']).toMatchObject({ take: 1, note: 'fine' });
    expect((await post('api/reject', { slug: 'x', take: 1, note: 'no' })).status).toBe(200);
    expect(listTakes(root)[0]?.status).toBe('rejected');
  });

  it('runs the commit script with fixed arguments: dry runs for the plan, --yes only on confirm', async () => {
    const { root } = repo();
    const run = vi.fn<Runner>().mockResolvedValue({ code: 0, output: 'plan' });
    const { post } = await start(root, run);
    await post('api/plan', { action: 'commit' });
    await post('api/plan', { action: 'push' });
    await post('api/commit', {});
    await post('api/push', {});
    expect(run.mock.calls.map((c) => c[0])).toEqual([['--all-approved', '--dry-run'], ['--push', '--dry-run'], ['--all-approved', '--yes'], ['--push', '--yes']]);
  });

  it('refuses a request for another host name (DNS rebinding)', async () => {
    const { root } = repo();
    const { base } = await start(root, vi.fn());
    const { request } = await import('node:http');
    const status = await new Promise<number>((done) => {
      request(`${base}api/state`, { headers: { Host: 'attacker.example' } }, (res) => { res.resume(); done(res.statusCode ?? 0); }).end();
    });
    expect(status).toBe(421);
  });
});

describe('commit script and pre-commit check', () => {
  const quiet = () => { vi.spyOn(console, 'log').mockImplementation(() => undefined); vi.spyOn(console, 'error').mockImplementation(() => undefined); };

  it('commits only the approved take with its demo files and the rebuilt page, and does not push', async () => {
    quiet();
    const { root, video } = repo();
    stage(root, video);
    approve(root, 'x', 1, '', []);
    expect(await main(['--all-approved', '--dry-run'], root)).toBe(0);
    expect(existsSync(join(root, 'demos/x/x-demo.mp4'))).toBe(false);
    writeFileSync(join(root, 'unrelated.txt'), 'leave me');
    expect(await main(['x', '--yes'], root)).toBe(0);
    expect(git(root, 'show', '--name-only', '--format=', 'HEAD').split('\n').sort()).toEqual(['demos/index.html', 'demos/player/assets/manifest.js', 'demos/x/x-demo.mp4']);
    expect(readFileSync(join(root, 'demos/x/x-demo.mp4'), 'utf8')).toBe('fake video bytes');
    expect(git(root, 'status', '--porcelain')).toBe('?? unrelated.txt');
    expect(stagedVideoProblems(root)).toEqual([]);
  });

  it('refuses an unapproved demo or a take changed after approval, and changes nothing', async () => {
    quiet();
    const { root, video } = repo();
    stage(root, video);
    expect(await main(['x', '--yes'], root)).toBe(1);
    approve(root, 'x', 1, '', []);
    appendFileSync(takeMp4(root, 'x', 1), 'changed');
    expect(planCommit(root, ['x']).refused).toEqual(['x: take 1 changed after approval (sha256 differs): review it again']);
    expect(await main(['x', '--yes'], root)).toBe(1);
    expect(git(root, 'status', '--porcelain')).toBe('');
    expect(git(root, 'rev-list', '--count', 'HEAD')).toBe('1');
  });

  it('refuses to run when something else is already staged', async () => {
    quiet();
    const { root, video } = repo();
    stage(root, video);
    approve(root, 'x', 1, '', []);
    writeFileSync(join(root, 'other.txt'), 'x');
    git(root, 'add', 'other.txt');
    expect(await main(['x', '--yes'], root)).toBe(1);
    expect(git(root, 'rev-list', '--count', 'HEAD')).toBe('1');
  });

  it('pre-commit check blocks a staged demo video that is not the approved take', () => {
    const { root, video } = repo();
    writeFileSync(join(root, 'demos/x/x-demo.mp4'), 'some other video');
    git(root, 'add', 'demos/x/x-demo.mp4');
    expect(stagedVideoProblems(root)).toEqual(['demos/x/x-demo.mp4: no approved take in results/review/approved.json']);
    stage(root, video);
    approve(root, 'x', 1, '', []);
    expect(stagedVideoProblems(root)).toEqual(['demos/x/x-demo.mp4: differs from approved take 1 (sha256)']);
  });

  it('push dry run names the branch and pushes nothing', async () => {
    const { root } = repo();
    const log = vi.spyOn(console, 'log').mockImplementation(() => undefined);
    expect(await main(['--push', '--dry-run'], root)).toBe(0);
    expect(log.mock.calls.flat().join('\n')).toMatch(/Push main to origin[\s\S]*Dry run: nothing pushed/);
  });
});
