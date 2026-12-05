// Demo one-machine-stack (PL17): every service plus Langfuse in one compose stack, with the overlays and profiles that stay off by default. Narrated, one seat: `operator`,
// a terminal drawn as a plain page (j8's pattern, e2e/demo/terminal-pb.mjs). Storyboard: demos/one-machine-stack/README.md. Nothing is typed on camera.
// Read only: `scripts/stack.sh status`, and reads of deploy/compose*.yaml. No container is started, stopped, removed or recreated, and no model credit is spent.
// Refuses without DEMO_CONFIRM=1, and when status exits non-zero (a take must show every service healthy). Dry run: DEMO_FIXTURES=1 (no command runs).
// Clips: scripts/demo_narration.sh one-machine-stack
// UNVERIFIED until a live take: see the README.
import { test } from './lib.mjs';
import { sh, need, needEnv, play, tidy } from './terminal-pb.mjs';

const ID = 'one-machine-stack';
const SERVICES = `awk '/^services:/ {s=1; next} /^[^ #]/ {s=0} s && /^  [a-z][a-z-]*:/ {print $1}' deploy/compose.yaml | tr -d ':' | paste -sd' ' - | fold -s -w 100`;

test(`${ID} every service plus Langfuse in one compose stack`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  needEnv('DEMO_CONFIRM');
  const shots = {
    status: sh('scripts/stack.sh status', { withErr: true }),
    services: sh(SERVICES),
    profiles: sh(`grep -n 'profiles:' deploy/compose.yaml`),
    overlays: sh('ls deploy/compose*.yaml'),
  };
  need(shots.status.code === 0, 'a service is not healthy: a take must show every service running and healthy');
  need(!shots.status.out.split('\n').some((l) => l && !/^(connectors|DEMO MODE)/.test(l) && !/^\S+\s+running healthy /.test(l)), 'a status line is not "running healthy"');
  need((shots.status.out.match(/^langfuse-/gm) ?? []).length === 6 && /^whisper /m.test(shots.status.out), 'status does not show the six Langfuse parts and Whisper');
  for (const s of ['agent', 'callstate', 'memory', 'knowledge', 'tts', 'livekit', 'langfuse-web', 'langfuse-postgres']) need(new RegExp(`\\b${s}\\b`).test(shots.services.out), `compose.yaml lists no service ${s}`);
  for (const p of ['otel', 'studio-assistant', 'observer']) need(shots.profiles.out.includes(`[${p}]`), `no service sits behind the profile ${p}`);
  for (const f of ['demo', 'mtls', 'otel', 'local-models']) need(shots.overlays.out.includes(`compose.${f}.yaml`), `no overlay compose.${f}.yaml`);
  for (const s of Object.values(shots)) s.out = tidy(s.out);
  await play(kase, ID, [
    { shot: { ...shots.status, maxH: 420 }, say: [['cold', 'cmd', 800], ['title', 'cmd', 800], ['status', 'out', 2500], ['langfuse', 'out', 2500]], snap: '01-status' },
    { shot: shots.services, say: [['services', 'out', 2500]] },
    { shot: shots.profiles, say: [['profiles', 'out', 2500]], snap: '02-profiles' },
    { shot: { ...shots.overlays, note: 'STACK_DEMO, STACK_MTLS, STACK_OTEL, SYNAPSE_MODEL_PROFILE=local' }, say: [['overlays', 'note', 2500], ['limits', 'note', 1500], ['close', 'note', 1500]] },
  ]);
});
