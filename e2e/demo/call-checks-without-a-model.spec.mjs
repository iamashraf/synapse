// Demo call-checks-without-a-model (EV03): two deterministic checks on a call transcript, with no model and no network. Narrated, one seat: `operator`,
// a terminal drawn as a plain page (the prompt-promotion-gate pattern, e2e/demo/term.mjs). Storyboard: demos/call-checks-without-a-model/README.md.
// Commands: `python -m synapse.evals.naturalness FILE` on three committed fixtures (tests/fixtures/naturalness) and the transfer-speech check on a
// hand-written transcript. Free: no model, no stack, no container, nothing written. They run off camera first; the screens show what they printed.
// Run (headed, from e2e/): npx playwright test -c demo/playwright.config.mjs --headed demo/call-checks-without-a-model.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174. Clips: scripts/demo_narration.sh call-checks-without-a-model
// UNVERIFIED until a live take: see the README.
import { terminalDemo, expect, PY, keep } from './term.mjs';

const FIX = 'tests/fixtures/naturalness';
const CMD = {
  good: `${PY} -m synapse.evals.naturalness ${FIX}/good.json`,
  dup: `${PY} -m synapse.evals.naturalness ${FIX}/bad_duplicate_2s.json`,
  digits: `${PY} -m synapse.evals.naturalness ${FIX}/bad_digits.json`,
  speech: `${PY} -c "
from synapse import specialists
from synapse.evals.transfer_speech import check_no_speech_before_transfer as check
from synapse.workers import lines
call = [{'at': 1.0, 'who': 'caller', 'text': 'I lost my card'},
        {'at': 2.0, 'who': 'agent', 'text': 'Okay, let me pass you to the right team.'},
        {'at': 3.0, 'who': 'agent', 'text': lines.transfer_line(sorted(specialists.names())[0])}]
print('clean hand-off passes:', check(call[:1] + call[2:]).passed)
r = check(call)
print('model sentence first passes:', r.passed)
for e in r.evidence: print('  turn', str(e['turn_index']) + ':', e['quote'])"`,
};

terminalDemo({
  id: 'call-checks-without-a-model',
  name: 'naturalness and transfer-speech checks on a transcript, with no model',
  cmds: CMD,
  run: (sh) => {
    const good = sh(CMD.good), dup = sh(CMD.dup), digits = sh(CMD.digits), speech = sh(CMD.speech, { timeout: 60000, withErr: true });
    expect(good.code, 'the good call passes every check').toBe(0);
    expect(keep(good.out, /^FAIL/), 'no failing line on the good call').toBe('');
    expect(dup.code, 'the repeat call fails').toBe(1);
    expect(dup.out, 'it fails check 2').toMatch(/^FAIL 2 no duplicate sentence within 2 s$/m);
    expect(digits.code, 'the digits call fails').toBe(1);
    expect(digits.out, 'it fails check 6').toMatch(/^FAIL 6 no digits asked aloud$/m);
    expect(speech.out, 'a clean hand-off passes').toContain('clean hand-off passes: True');
    expect(speech.out, 'a model sentence first fails').toMatch(/model sentence first passes: False\n\s+turn 1: Okay, let me pass you/);
    return { good, dup, digits, speech };
  },
  intro: { cold: ['cold-1', 'cold-2'], coldTitle: 'Some checks need no model', coldSubtitle: 'A transcript in, a verdict out', title: 'Call checks without a model', subtitle: 'Each screen is a command and its real output' },
  chapters: [
    { title: 'Naturalness', subtitle: 'Seven checks on how the agent spoke', screens: [
      { shot: 'good', cues: [['n-good', 'cmd', 1000], ['n-seven', 'out', 2500]] },
      { shot: 'dup', cues: [['n-dup', 'cmd', 1000], ['n-fail', 'out', 3000]], shotName: '01-duplicate' },
      { shot: 'digits', cues: [['n-digits', 'out', 3000]] },
    ] },
    { title: 'Speech before a transfer', subtitle: 'The model never announces a hand-off', screens: [
      { shot: 'speech', cues: [['s-rule', 'cmd', 1200], ['s-clean', 'out', 2500], ['s-bad', 'out', 3000]], shotName: '02-transfer-speech' },
    ] },
  ],
  end: { subtitle: 'What this does not show: a model grading answers, or a live call being checked as it happens.', say: ['limits', 'next'] },
});
