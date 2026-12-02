import { beforeEach, describe, expect, it } from 'vitest';
import { request } from './client';
import { assistantRoutes, endpoints } from './endpoints';
import { resetAssistantFixture, seedFixtureFlowLive } from './fixtures/assistant';
import { setFixtureUser } from './fixtures/control';
import { lostCardV4 } from './fixtures/lostCardLine';

const label = (route: { method: string; path: string }) => `${route.method} ${route.path}`;
const ids = { s: 's1', p: 'p1' };

/** One valid call per assistant endpoint, in session order. Each answer is parsed by the endpoint's own parser. */
const calls: readonly (readonly [string, () => Promise<unknown>])[] = [
  ['assistantSessionCreate', () => request(endpoints.assistantSessionCreate)],
  ['assistantTranscribe', () => request(endpoints.assistantTranscribe, { body: { audio: 'UklGRg==' } })],
  ['assistantMessagePost', () => request(endpoints.assistantMessagePost, { params: ids, body: { text: 'hello' } })],
  ['assistantMessages', () => request(endpoints.assistantMessages, { params: ids })],
  ['assistantProposals', () => request(endpoints.assistantProposals, { params: ids })],
  ['assistantAccept', () => request(endpoints.assistantAccept, { params: ids, body: { change_ids: ['c0'], if_match_rev: 3 } })],
  ['assistantDraft', () => request(endpoints.assistantDraft, { params: { kind: 'flow', name: 'card-lost' } })],
  ['assistantDraftSubmit', () => request(endpoints.assistantDraftSubmit, { params: { kind: 'flow', name: 'card-lost' }, body: { expected_rev: 4 } })],
  ['studioFlowCatalogue', () => request(endpoints.studioFlowCatalogue)],
  ['studioBlocks', () => request(endpoints.studioBlocks)],
  ['studioFlowVersion', () => { seedFixtureFlowLive('card-lost', 'v001', lostCardV4); return request(endpoints.studioFlowVersion, { params: { name: 'card-lost', version: 'v001' } }); }],
  ['studioDraftSave', () => request(endpoints.studioDraftSave, { params: { name: 'card-lost' }, body: { graph: lostCardV4 }, headers: { 'If-Match': '"4"' } })],
  ['studioFlowCheck', () => request(endpoints.studioFlowCheck, { body: { graph: lostCardV4 } })],
  ['assistantSessionEnd', () => request(endpoints.assistantSessionEnd, { params: ids })],
];

describe('assistant contract coverage', () => {
  beforeEach(() => {
    resetAssistantFixture();
    setFixtureUser('admin');
  });

  it('gives every assistant route an endpoint and a call', () => {
    for (const route of assistantRoutes) {
      const found = Object.entries(endpoints).find(([, endpoint]) => label(endpoint) === label(route));
      expect(found, `${label(route)} has no endpoint`).toBeDefined();
      expect(calls.map(([key]) => key), `${label(route)} has no call`).toContain(found?.[0]);
    }
  });

  it('serves every assistant route from fixtures and the answers parse', async () => {
    for (const [, call] of calls) await call();
  });

  it('is used only by features/builder, api/ and tests', () => {
    const sources = import.meta.glob<string>('/src/**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });
    const offenders = Object.entries(sources)
      .filter(([path]) => !/\.test\.tsx?$|^\/src\/(api|features\/builder|test)\//.test(path))
      .filter(([, text]) => text.includes('endpoints.assistant'))
      .map(([path]) => path);
    expect(offenders).toEqual([]);
  });
});
