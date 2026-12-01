// Demo operator-telemetry (PL18): spans in Jaeger and metrics for Prometheus, with the allow-list keeping every identifying key out. Narrated, one seat: `operator`,
// a terminal drawn as a plain page (j8's pattern, e2e/demo/terminal-pb.mjs). Storyboard: demos/operator-telemetry/README.md. Nothing is typed on camera.
// OWNER-GATED: telemetry runs only after the owner sets approved = true on the otel-collector and jaeger entries in deploy/manifest.toml and starts it (`scripts/stack.sh otel`, docs/runbooks/observability.md).
// This spec only READS: the manifest check, Jaeger's API (127.0.0.1:16687) and the collector's scrape endpoint (127.0.0.1:8889). It starts nothing. No model credit.
// Refuses without DEMO_CONFIRM=1, when the manifest check fails, when Jaeger has no span, or when an attribute key names a customer, call, room, participant, prompt or transcript. Dry run: DEMO_FIXTURES=1.
// Clips: scripts/demo_narration.sh operator-telemetry
// UNVERIFIED until a live take: see the README.
import { test } from './lib.mjs';
import { sh, need, needEnv, play, tidy, PY } from './terminal-pb.mjs';

const ID = 'operator-telemetry';
const JAEGER = 'http://127.0.0.1:16687', SCRAPE = 'http://127.0.0.1:8889/metrics';
const SPANS = `curl -s '${JAEGER}/api/traces?service=callstate&limit=20' | python3 -c "
import json, sys
spans = [s for t in json.load(sys.stdin)['data'] for s in t['spans']]
print(len(spans), 'spans')
print('names:', *sorted({s['operationName'] for s in spans}))
print('keys:', *sorted({k['key'] for s in spans for k in s['tags']}))"`;

test(`${ID} spans and metrics for operators, nothing a caller said`, async ({ kase }) => {
  test.setTimeout(5 * 60 * 1000);
  needEnv('DEMO_CONFIRM');
  const shots = {
    gate: sh(`${PY} scripts/verify_manifest.py approved --all; echo "exit $?"`, { show: '.venv/bin/python scripts/verify_manifest.py approved --all; echo "exit $?"' }),
    services: sh(`curl -s ${JAEGER}/api/services | python3 -c "import json, sys; print(*sorted(json.load(sys.stdin)['data']))"`),
    spans: sh(SPANS),
    metrics: sh(`curl -s ${SCRAPE} | grep -v '^#' | sed 's/[{ ].*//' | sort -u | head -12`),
    jobs: sh(`curl -s ${SCRAPE} | grep -o 'job="[a-z-]*"' | sort | uniq -c`),
  };
  need(/^exit 0$/m.test(shots.gate.out), 'the owner has not approved otel-collector and jaeger in deploy/manifest.toml (observability runbook): nothing to record yet');
  need(['callstate', 'console', 'agent'].filter((s) => new RegExp(`\\b${s}\\b`).test(shots.services.out)).length >= 2, 'Jaeger lists fewer than two Synapse services: is telemetry on (scripts/stack.sh otel)?');
  need(/^[1-9]\d* spans$/m.test(shots.spans.out), 'Jaeger holds no call-state span yet');
  const keys = shots.spans.out.split('\n').find((l) => l.startsWith('keys:')) ?? '';
  need(keys && !/customer|call[._-]?id|room|participant|prompt|transcript|caller/i.test(keys), 'a span attribute key names a customer, call, room, participant, prompt or transcript');
  need(/^http_server_request_duration/m.test(shots.metrics.out) && /job="/.test(shots.jobs.out), 'the scrape shows no request duration or no job label');
  for (const s of Object.values(shots)) s.out = tidy(s.out);
  await play(kase, ID, [
    { shot: shots.gate, say: [['cold', 'cmd', 800], ['title', 'cmd', 800], ['gate', 'out', 2000]] },
    { shot: shots.services, say: [['services', 'out', 2500]] },
    { shot: shots.spans, say: [['spans', 'out', 3000], ['nokeys', 'out', 2500]], snap: '01-spans' },
    { shot: shots.metrics, say: [['metrics', 'out', 2500]], snap: '02-metrics' },
    { shot: { ...shots.jobs, note: 'Telemetry is on when the owner approves it. It never carries a caller.' }, say: [['jobs', 'out', 2500], ['limits', 'note', 1500], ['close', 'note', 1500]] },
  ]);
});
