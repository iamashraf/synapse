// Demo runs-on-this-machine (PL09): every role's model, and whether its data leaves the machine, under the cloud profile and the local profile.
// Narrated, one seat: `operator` (terminal.mjs). Storyboard and owner steps: demos/runs-on-this-machine/README.md.
// Read only: `synapse.providers status` reads deploy/providers.toml or providers.local.toml and prints; scripts/ollama_models.sh list reads the manifest and asks Ollama what is installed.
// Starts nothing, pulls nothing, changes no setting. Refuses without DEMO_CONFIRM=1. Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 (no command runs).
// Clips: scripts/demo_narration.sh runs-on-this-machine. Mux: node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/runs-on-this-machine-demo.mp4
import { test, expect, CONSOLE, FIXTURES } from './lib.mjs';
import { fixtureRunOk } from './narrate.mjs';
import { PY, filmOperator } from './terminal.mjs';

const ID = 'runs-on-this-machine';
const status = (profile) => `SYNAPSE_MODEL_PROFILE=${profile} ${PY} -m synapse.providers status | sed 's/ *probe:.*//' | head -12`;

test(`${ID} every model, and whether data leaves the machine`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  if (!fixtureRunOk(FIXTURES, CONSOLE) && process.env.DEMO_CONFIRM !== '1') throw new Error('refused: this runs commands in DEMO_REPO. Set DEMO_CONFIRM=1.');
  await filmOperator(kase, ID, {
    open: { title: 'Where each model runs', subtitle: 'Read only. Nothing here changes a setting.', say: ['cold-1', 'title'] },
    close: { title: 'Where each model runs', subtitle: 'The local profile is read here, not run: the stack stays on the cloud profile.', say: ['limits'] },
    screens: [
      { cmd: status('cloud'), beats: [['cloud', '#term-cmd'], ['leaves', '#term-out']],
        check: (r) => { expect(r.out, 'cloud roles leave the machine').toMatch(/data leaves machine: yes/); expect(r.out).not.toMatch(/machine: no/); } },
      { cmd: status('local'), beats: [['local', '#term-cmd'], ['none', '#term-out'], ['refuse', '#term-note']], note: 'The local file refuses any entry that is Anthropic, OpenAI or off this machine (docs/local-models.md).',
        check: (r) => { expect(r.out, 'local roles stay on the machine').toMatch(/data leaves machine: no/); expect(r.out).not.toMatch(/machine: yes/); } },
      { cmd: 'scripts/ollama_models.sh list', beats: [['models', '#term-out']], check: (r) => { expect(r.out, 'the manifest lists roles with a status').toMatch(/ROLE\s+TAG[\s\S]*installed/); } },
    ],
  });
});
