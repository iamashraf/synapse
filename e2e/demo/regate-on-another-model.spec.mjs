// Demo regate-on-another-model (EV02): the ACTIVE prompt is graded again on a different model before that model may serve its agent.
// Narrated, one seat: `operator`, a terminal drawn as a plain page (e2e/demo/term.mjs). Storyboard: demos/regate-on-another-model/README.md.
// Written against the CURRENT product (ADR 0069): `python -m synapse.evals.regate <agent> --provider <entry> --held-out pass|fail --red-team pass|fail`.
// The plan's "credit, owner" is stale for the local profile: with SYNAPSE_MODEL_PROFILE=local the subject is ollama-t2 (llama3.1:8b) and the judge is
// ollama-t3 (gpt-oss:20b), both on this Mac, so no Claude credit is spent. What it needs is Ollama running with both models pulled, and no live call
// (the 13 GB judge model is batch only; deploy/providers.local.toml).
// The two flags are the OPERATOR's recorded results of the session tests on that model (they run on Claude only today), so they are never defaulted:
// DEMO_HELD_OUT and DEMO_RED_TEAM must be set to pass or fail, and the README says where each comes from.
// WRITES DEMO_GATE_REPO/prompts/registry.json (a model_gates entry) and results/evals/regate-*.json there, only when the verdict is not "undecided".
// DEMO_GATE_REPO must be a linked git worktree (never the main checkout) with .venv linked in. Nothing is committed or pushed.
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174. Clips: scripts/demo_narration.sh regate-on-another-model. UNVERIFIED until a live take.
import { terminalDemo, expect, PY, keep, gateWorktree } from './term.mjs';

const GATE = process.env.DEMO_GATE_REPO ?? '';
const AGENT = process.env.DEMO_REGATE_AGENT ?? 'front_door', ENTRY = process.env.DEMO_REGATE_ENTRY ?? 'ollama-t2';
const FLAG = (n) => (['pass', 'fail'].includes(process.env[n] ?? '') ? process.env[n] : '');
const ENV = 'SYNAPSE_MODEL_PROFILE=local';
const CMD = {
  status: `${ENV} ${PY} -m synapse.providers status | grep '^voice ' | grep -o '${AGENT} v[0-9]* [A-Z ]*[^;]*'`,
  regate: `${ENV} ${PY} -m synapse.evals.regate ${AGENT} --provider ${ENTRY} --held-out ${FLAG('DEMO_HELD_OUT') || '<pass|fail>'} --red-team ${FLAG('DEMO_RED_TEAM') || '<pass|fail>'}`,
  after: `git status --short prompts/ results/`,
};

terminalDemo({
  id: 'regate-on-another-model',
  name: 'the active prompt graded again on a new model',
  confirm: true,
  refuse: 'this runs local models for several minutes and may write prompts/registry.json in DEMO_GATE_REPO.',
  cmds: { ...CMD, status2: CMD.status },
  run: (sh) => {
    if (!FLAG('DEMO_HELD_OUT') || !FLAG('DEMO_RED_TEAM')) throw new Error('refused: set DEMO_HELD_OUT and DEMO_RED_TEAM to pass or fail, as recorded for the new model (README). They are never defaulted.');
    const at = gateWorktree(GATE);
    expect(at('scripts/ollama_models.sh check', { timeout: 60000 }).code, 'Ollama has every local model the profile names (scripts/ollama_models.sh check)').toBe(0);
    const status = at(CMD.status, { timeout: 120000 });
    expect(status.out, `before: ${AGENT} is not gated for the new model`).toMatch(new RegExp(`^${AGENT} v\\d+ NOT GATED FOR \\S+`, 'm'));
    const regate = at(CMD.regate, { timeout: 3600000, withErr: true });
    expect(regate.code, `regate ran (exit 0; 2 is a refusal)\n${regate.out.slice(0, 600)}`).toBe(0);
    expect(regate.out, 'it prints its decision').toMatch(/^decision: (promote|reject|undecided) \(model \S+\)$/m);
    const after = at(CMD.after);
    const status2 = at(CMD.status, { timeout: 120000 });
    return {
      status, regate: { ...regate, out: keep(regate.out, /^(decision|cost|reason|commit subject|no state change)/) },
      status2: { ...status2, cmd: CMD.status }, after,
    };
  },
  intro: { cold: ['cold-1', 'cold-2'], coldTitle: 'A prompt is approved for one model', coldSubtitle: 'Another model has to earn it', title: 'Regate on another model', subtitle: 'Each screen is a command and its real output' },
  chapters: [
    { title: 'Not yet gated', subtitle: 'The active prompt, on the new model', screens: [
      { shot: 'status', cues: [['s-before', 'cmd', 1200], ['s-not', 'out', 3000]], shotName: '01-before' },
    ] },
    { title: 'Grade it again', subtitle: 'Same text, new model, a separate judge', screens: [
      { shot: 'regate', cues: [['g-run', 'cmd', 1500], ['g-flags', 'cmd', 3000], ['g-decision', 'out', 3500], ['g-cost', 'out', 2500]], shotName: '02-regate' },
    ] },
    { title: 'What changed', subtitle: 'The verdict is kept under the model', screens: [
      { shot: 'status2', cues: [['a-status', 'out', 3000]] },
      { shot: 'after', cues: [['a-files', 'out', 3000]], shotName: '03-after' },
    ] },
  ],
  end: { subtitle: 'What this does not show: the session tests on the new model, or a prompt that changes.', say: ['limits', 'next'] },
});
