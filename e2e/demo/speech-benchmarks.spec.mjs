// Demo speech-benchmarks (EV04): word error rate of the two local speech-to-text models on this machine, and how early the first words of a live
// transcript arrive. Narrated, one seat: `operator`, a terminal drawn as a plain page (e2e/demo/term.mjs). Storyboard: demos/speech-benchmarks/README.md.
// Free: no model credit, no stack, no container. HEAVY: it loads Parakeet and Whisper on the Mac and starts one throwaway mlx_audio server on an
// ephemeral 127.0.0.1 port (scripts/bench_stt_realtime.py, 180 s limit, offline). Do not run it while a voice take runs: the timings would be wrong.
// Writes results/wer/ (git-ignored): clips, hyp-parakeet.json, hyp-whisper.json. Needs DEMO_REPO with .venv and .venv-stt, and models/ (README).
// Run (headed, from e2e/): DEMO_CONFIRM=1 DEMO_REPO=... npx playwright test -c demo/playwright.config.mjs --headed demo/speech-benchmarks.spec.mjs
// Dry run offline: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174. Clips: scripts/demo_narration.sh speech-benchmarks. UNVERIFIED until a live take.
import { existsSync, readFileSync } from 'node:fs';
import { terminalDemo, expect, PY, REPO, tail, keep } from './term.mjs';

const STT = process.env.DEMO_PY_STT ?? '.venv-stt/bin/python';
const CMD = {
  clips: `${PY} scripts/wer_set.py`,
  parakeet: `${STT} scripts/wer_run.py parakeet`,
  whisper: `${STT} scripts/wer_run.py whisper`,
  report: `${PY} scripts/wer_report.py`,
  partial: `${STT} scripts/bench_stt_realtime.py results/wer/<first clip>`,
};

terminalDemo({
  id: 'speech-benchmarks',
  name: 'word error rate and first-words timing of the local speech models',
  confirm: true,
  refuse: 'this loads two speech models and starts a local server; no voice take may be running.',
  cmds: CMD,
  run: (sh) => {
    for (const p of [PY, STT, 'models']) if (!existsSync(`${REPO}/${p}`)) throw new Error(`refused: ${REPO}/${p} is missing (README, Prerequisites). Nothing was run.`);
    const clips = sh(CMD.clips, { timeout: 900000 });
    expect(clips.code, 'the clips are made').toBe(0);
    expect(clips.out, 'a clip total').toMatch(/^total \d+ clips$/m);
    const first = JSON.parse(readFileSync(`${REPO}/results/wer/manifest.json`, 'utf8'))[0].clip;
    const run = (m) => sh(CMD[m], { timeout: 1800000 });
    const parakeet = run('parakeet'), whisper = run('whisper');
    for (const [m, r] of [['parakeet', parakeet], ['whisper', whisper]]) expect(r.out, `${m} decoded the clips`).toMatch(new RegExp(`^${m}: \\d+ clips$`, 'm'));
    const report = sh(CMD.report, { timeout: 120000 });
    expect([0, 1].includes(report.code) && /^(PASS|FAIL)  /m.test(report.out), 'the report prints its verdict lines').toBe(true);
    const partialCmd = `${STT} scripts/bench_stt_realtime.py results/wer/${first}`;
    const partial = sh(partialCmd, { timeout: 300000 });
    expect(partial.out, 'the timing run prints the first partial or says none').toMatch(/first partial at wall|no partial/);
    return {
      clips: { ...clips, out: tail(clips.out.trimEnd(), 5) },
      parakeet, whisper,
      report: { ...report, out: keep(report.out, /^(tier |ALL |PASS |FAIL )/) },
      partial: { ...partial, cmd: partialCmd, out: keep(partial.out, /^(clip |first partial|final at|no partial|partials before)/) },
    };
  },
  intro: { cold: ['cold-1', 'cold-2'], coldTitle: 'Speech is measured on this machine', coldSubtitle: 'Not on a vendor chart', title: 'Speech benchmarks', subtitle: 'Each screen is a command and its real output' },
  chapters: [
    { title: 'The clips', subtitle: 'Spoken test phrases in several conditions', screens: [
      { shot: 'clips', cues: [['k-run', 'cmd', 1200], ['k-tiers', 'out', 3000]] },
    ] },
    { title: 'Two models', subtitle: 'The same clips, decoded offline', screens: [
      { shot: 'parakeet', cues: [['m-parakeet', 'out', 2500]] },
      { shot: 'whisper', cues: [['m-whisper', 'out', 2500]] },
    ] },
    { title: 'The report', subtitle: 'Errors, flips and decode time', screens: [
      { shot: 'report', cues: [['r-run', 'cmd', 1200], ['r-table', 'out', 3500], ['r-verdict', 'out', 3500]], shotName: '01-report' },
    ] },
    { title: 'First words', subtitle: 'How early a live transcript starts', screens: [
      { shot: 'partial', cues: [['p-run', 'cmd', 1200], ['p-first', 'out', 3500]], shotName: '02-first-partial' },
    ] },
  ],
  end: { subtitle: 'What this does not show: the models of the running stack, or the voice model’s first token (that one spends credit).', say: ['limits', 'next'] },
});
