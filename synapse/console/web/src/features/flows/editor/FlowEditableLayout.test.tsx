import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { request, endpoints, setTransport } from '@/api';
import { fixtureGraph, fixtureLatest } from '@/api/fixtures/data';
import { fixtureTransport } from '@/api/fixtures/transport';
import { setFixtureUser } from '@/api/fixtures/control';
import { renderApp } from '@/test/helpers';
import type * as canvas from '../canvas';

// A node drag cannot run in jsdom: the canvas gets a button that reports the same callbacks, and its layout is printed.
vi.mock('../canvas', async (importOriginal) => {
  const real = await importOriginal<typeof canvas>();
  return {
    ...real,
    FlowCanvas: (props: Parameters<typeof real.FlowCanvas>[0]) => (
      <>
        <real.FlowCanvas {...props} />
        <button type="button" onClick={() => { props.onMoveNode?.(props.graph.start, { x: 777, y: 555 }); props.onMoveEnd?.(); }}>drag start step</button>
        <output aria-label="layout">{JSON.stringify(props.layout)}</output>
      </>
    ),
  };
});

const path = '/flows/card-lost?version=v003';
// Key order is not part of a layout: compare with the keys sorted.
const layoutOf = () => {
  const parsed = JSON.parse(screen.getByLabelText('layout').textContent) as Record<string, unknown>;
  return JSON.stringify(Object.fromEntries(Object.entries(parsed).sort(([a], [b]) => (a < b ? -1 : 1))));
};
const mount = async (user: 'admin' | 'supervisor' = 'admin', at = path) => {
  setFixtureUser(user);
  renderApp(at);
  await screen.findByRole('group', { name: 'Flow canvas' });
};
const remount = async (user: 'admin' | 'supervisor' = 'admin', at = path) => { cleanup(); await mount(user, at); };

describe('the layout a user keeps in this browser', () => {
  beforeEach(() => { window.localStorage.clear(); });

  it('opens with the tidied positions after a Tidy on a read-only version', async () => {
    const old = '/flows/card-lost?version=v001';
    await mount('admin', old);
    const first = layoutOf();
    await userEvent.click(screen.getByRole('button', { name: /^Tidy/ }));
    const tidied = layoutOf();
    expect(tidied).not.toBe(first);
    await remount('admin', old);
    expect(layoutOf()).toBe(tidied);
  });

  /** The server's layout for card-lost v003 is these two steps; the rest of the answer is as it is. */
  const serverLayout = (ids: readonly string[]) => {
    setTransport(async (req) => {
      const res = await fixtureTransport(req);
      if (req.method !== 'GET' || !req.url.endsWith('/flows/card-lost/versions/v003')) return res;
      const body = (await res.json()) as Record<string, unknown>;
      return new Response(JSON.stringify({ ...body, layout: Object.fromEntries(ids.map((id, i) => [id, { x: 100 + i, y: 200 + i }])) }), { status: res.status, headers: res.headers });
    });
  };

  it('puts a stored layout over the server layout and keeps the server position of a step the stored one lacks', async () => {
    const [a, b] = fixtureGraph('card-lost').nodes.map((n) => n.id);
    serverLayout([a ?? '', b ?? '']);
    await mount();
    const server = JSON.parse(layoutOf()) as Record<string, { x: number; y: number }>;
    expect(server[a ?? '']).toEqual({ x: 100, y: 200 });
    // another user key is not this user's: write for this user by dragging, then keep only the dragged step
    await userEvent.click(screen.getByRole('button', { name: 'drag start step' }));
    const key = Object.keys(window.localStorage).find((k) => k.endsWith(':card-lost@v003')) ?? '';
    const start = fixtureGraph('card-lost').start;
    window.localStorage.setItem(key, JSON.stringify({ [start]: { x: 777, y: 555 } }));
    await remount();
    const merged = JSON.parse(layoutOf()) as Record<string, { x: number; y: number }>;
    expect(merged[start]).toEqual({ x: 777, y: 555 });
    const other = [a, b].find((id) => id !== start) ?? '';
    expect(merged[other]).toEqual(server[other]);
  });

  it('lays the stored positions over the version in the Changes view', async () => {
    await mount();
    await userEvent.click(screen.getByRole('button', { name: 'drag start step' }));
    await remount('admin', '/flows/card-lost?version=v003&view=changes&from=v002');
    await waitFor(() => { expect(layoutOf()).toContain('"x":777'); });
  });

  it('keeps a drag on an editable version', async () => {
    await mount();
    await userEvent.click(screen.getByRole('button', { name: 'drag start step' }));
    const moved = layoutOf();
    expect(moved).toContain('"x":777');
    await remount();
    expect(layoutOf()).toBe(moved);
  });

  it('writes an undo back to the first layout, so a remount does not bring the tidied one back', async () => {
    await mount();
    const first = layoutOf();
    await userEvent.click(screen.getByRole('button', { name: /^Tidy/ }));
    expect(layoutOf()).not.toBe(first);
    await userEvent.click(screen.getByRole('button', { name: 'Undo, Ctrl+Z' }));
    expect(layoutOf()).toBe(first);
    await remount();
    expect(layoutOf()).toBe(first);
  });
});

describe('what a save sends', () => {
  beforeEach(() => { window.localStorage.clear(); });
  const spy = () => {
    const bodies: unknown[] = [];
    setTransport((req) => { if (req.method === 'POST' && req.url.endsWith("/drafts")) bodies.push(JSON.parse(String(req.body))); return fixtureTransport(req); });
    return bodies;
  };
  const addSay = async () => {
    await userEvent.click(await screen.findByRole('button', { name: 'Add step' }));
    await userEvent.click(await screen.findByRole('option', { name: 'Add step: Say' }));
  };

  it('a draft save carries the layout', async () => {
    const bodies = spy();
    await mount();
    await userEvent.click(screen.getByRole('button', { name: 'drag start step' }));
    await addSay();
    await userEvent.click(screen.getByRole('button', { name: 'Save draft' }));
    await waitFor(() => { expect(bodies).toHaveLength(1); });
    expect((bodies[0] as { layout: Record<string, unknown> }).layout).toMatchObject({});
    expect(Object.keys((bodies[0] as { layout: Record<string, unknown> }).layout).length).toBeGreaterThan(0);
  });

  it('"Save mine" sends the newest version and its sha as the base', async () => {
    const bodies = spy();
    await mount();
    await addSay();
    await request(endpoints.createDraft, { params: { name: 'card-lost' }, body: { graph: fixtureGraph('card-lost'), base: { version: 'v003', sha256: 'x' } } });
    await userEvent.click(screen.getByRole('button', { name: 'Save draft' }));
    const newest = fixtureLatest('card-lost');
    expect(newest?.version).toBe('v004');
    await userEvent.click(await screen.findByRole('button', { name: 'Save mine as v5 and compare' }));
    await waitFor(() => { expect(bodies.length).toBeGreaterThan(2); });
    expect((bodies.at(-1) as { base: unknown }).base).toEqual({ version: 'v004', sha256: newest?.sha256 });
  });
});
