import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { setTransport, type TransportRequest } from '@/api';
import { fixtureTransport } from '@/api/fixtures/transport';
import { Person } from './Person';

const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } }));
let asked: string[] = [];
const serve = (names: Record<string, string>) => {
  asked = [];
  setTransport((r: TransportRequest) => {
    if (!r.url.startsWith('/api/people')) return fixtureTransport(r);
    asked.push(r.url);
    return json({ names });
  });
};
const show = (id: string) => render(<QueryClientProvider client={new QueryClient()}><Person id={id} /></QueryClientProvider>);

beforeEach(() => { setTransport(fixtureTransport); });

describe('Person', () => {
  it('shows the name the server gives for a staff id the viewer may see', async () => {
    serve({ 'adm-0001': 'Alice' });
    show('adm-0001');
    expect(await screen.findByText('Alice')).toBeTruthy();
    expect(asked).toEqual(['/api/people?ids=adm-0001']);
  });

  it('keeps the id when the server leaves it out, so a hidden login name never shows', async () => {
    serve({});
    show('agent-0007');
    await screen.findByText('agent-0007');
    expect(asked.length).toBe(1);
  });
});
