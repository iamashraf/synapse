// A Playwright reporter: when a run that placed calls ends, writes how it went (counts, wall time, each test's status) into
// that run's evidence folder, so "N passed" is saved next to the logs and not only printed.
import { readdirSync, statSync, writeFileSync } from 'node:fs';

const RUN_DIR = /^\d{4}-\d\d-\d\dT\d\d-\d\d-\d\dZ$/;

// tests: [{ title, status, ms }]; wallMs: the run's wall time; status: the run's overall status
export function summaryText(tests, wallMs, status) {
  const n = (s) => tests.filter((t) => t.status === s).length;
  const head = `${status}: ${n('passed')} passed, ${n('failed') + n('timedOut')} failed, ${n('skipped')} skipped, ${n('interrupted')} interrupted of ${tests.length}; wall time ${(wallMs / 1000).toFixed(1)} s`;
  return `${[head, ...tests.map((t) => `${t.status.padEnd(8)} ${(t.ms / 1000).toFixed(1).padStart(6)} s  ${t.title}`)].join('\n')}\n`;
}

export default class SummaryReporter {
  tests = [];
  t0 = Date.now();
  onTestEnd(test, result) { this.tests.push({ title: test.titlePath().slice(1).join(' > '), status: result.status, ms: result.duration }); }
  onEnd(result) {
    const out = `${import.meta.dirname}/../../results/e2e`;
    try {
      const since = statSync(`${out}/run-start`).mtimeMs; // written by this run's bank reset: older than this run means no live run
      if (since < this.t0) return;
      const dir = readdirSync(`${out}/runs`).filter((d) => RUN_DIR.test(d)).sort().at(-1);
      if (dir && statSync(`${out}/runs/${dir}`).mtimeMs >= since) writeFileSync(`${out}/runs/${dir}/playwright-summary.txt`, summaryText(this.tests, result.duration, result.status));
    } catch { /* a helpers-only run has no run folder */ }
  }
}
