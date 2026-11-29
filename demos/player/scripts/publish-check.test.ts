import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { internalHost, loadSecrets, report, scanText } from './publish-check.ts';

const rules = (text: string, secrets: string[] = []) => scanText('f.md', text, secrets).map((f) => f.rule);

describe('pre-publish scan', () => {
  it('passes the documented local addresses and plain prose', () => {
    expect(rules('Open http://help.localhost:8901/ and http://127.0.0.1:8900/ then https://example.com/x.')).toEqual([]);
    expect(rules('Langfuse login admin@synapse.local, mail a@example.com.')).toEqual([]);
  });
  it('flags keys, tokens and private keys', () => {
    expect(rules(`key sk-${'a'.repeat(30)}`)).toContain('API key (sk-)');
    expect(rules(`AKIA${'A'.repeat(16)}`)).toContain('AWS access key');
    expect(rules(`ghp_${'a'.repeat(36)}`)).toContain('GitHub token');
    expect(rules('-----BEGIN RSA PRIVATE KEY-----')).toContain('private key');
    expect(rules('password: Xk29dk3lsQ0pZ')).toContain('secret assignment');
  });
  it('flags real-looking emails, internal hosts and home paths', () => {
    expect(rules('write to someone@corp-mail.com')).toContain('email address');
    expect(rules('see http://callstate:8800/x and https://wiki.internal/a')).toEqual(['internal hostname', 'internal hostname']);
    expect(rules('at /Users/someone/project')).toContain('absolute /Users/ path');
    expect(internalHost('10.1.2.3')).toBe(true);
    expect(internalHost('demo.localhost')).toBe(false);
  });
  it('flags a seed value as a whole word, and the report never prints it', () => {
    const findings = scanText('g.md', 'line one\nthe pin is 4821 today', ['4821']);
    expect(findings).toEqual([{ file: 'g.md', line: 2, rule: 'seed credential or secret value' }]);
    expect(report(findings)).not.toContain('4821');
    expect(rules('order 148210', ['4821'])).toEqual([]);
  });
  it('reads secret values from the roster, the seed callers and one-line secret files', () => {
    const root = mkdtempSync(join(tmpdir(), 'pc-'));
    mkdirSync(join(root, 'secrets'));
    mkdirSync(join(root, '.secrets/demo'), { recursive: true });
    writeFileSync(join(root, 'secrets/demo-roster.md'), '| name | roles | password | invite code |\n|---|---|---|---|\n| demo-a | agent | Pw_fake_123456 | INV-fake-99 |\n');
    writeFileSync(join(root, '.secrets/demo/seed-callers.env'), 'customer-id\tA Demo\tC9001\npin\tA Demo\t1357\ndob\tA Demo\t1990-01-02\n');
    writeFileSync(join(root, '.secrets/demo/token'), 'fake-token-value-abcdef\n');
    const s = loadSecrets([root]);
    expect(s).toEqual(expect.arrayContaining(['Pw_fake_123456', 'INV-fake-99', '1357', '1990-01-02', 'fake-token-value-abcdef']));
    expect(s).not.toContain('demo-a');
    expect(s).not.toContain('C9001');
  });
});
