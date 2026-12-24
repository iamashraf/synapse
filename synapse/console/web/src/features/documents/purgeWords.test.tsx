import { render } from '@testing-library/react';
import { expect, it } from 'vitest';
import { messages as m } from './messages';
import { PurgeResult } from './PurgeResult';
import type { Purged } from './queries';

// The list of every code the engine can send is walked by tests/test_console_purge_words.py against the Python sources.
const PURGE_CODES = ['too_large', 'sha_mismatch', 'purge_conflict', 'purged', 'current_edition', 'unsupported', 'reappeared', 'unknown_after_purge', 'invalid', 'provider_unreachable', 'no_record_hash', 'sync_conflict', 'http_502'];
const SYNC_CODES = ['timeout', 'busy', 'oversize', 'json', 'schema', 'tls', 'closed', 'transport', 'config_tls', 'unsupported_field', 'stale_revision', 'revision_conflict', 'superseded', 'too_many_pages', 'http_409'];

it.each(PURGE_CODES)('a purge row with code %s reads in words, not as the bare code', (c) => {
  expect(m.purge.code(c)).not.toBe(c);
  expect(m.purge.code(c)).toMatch(/ \(|^the provider answered/);
});

it.each(SYNC_CODES)('a sync row with code %s reads in words, not as the bare code', (c) => {
  expect(m.sync.code(c)).not.toBe(c);
});

it('the purge result uses the purge map: the same code reads differently for a purge and for a sync', () => {
  const p = { id: 'x', purged: true, purge_request_id: 'pr-00000001', reason: 'retention', purged_at: '2026-12-23T10:00:00Z', replayed: false, manual: [],
    providers: [{ provider: 'citetrail', state: 'failed', code: 'too_large', stores: {} }] } as unknown as Purged;
  const t = render(<PurgeResult p={p} />).container.textContent ?? '';
  expect(t).toContain('purged ids');
  expect(t).not.toContain('longer than');
});
