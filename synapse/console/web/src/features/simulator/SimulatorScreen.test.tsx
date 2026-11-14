import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setTransport, type Scenario } from '@/api';
import { setFixtureUser } from '@/api/fixtures/control';
import { fixtureTransport } from '@/api/fixtures/transport';
import { renderApp } from '@/test/helpers';
import { callerBase } from './messages';

function linesScenario(scenario: Scenario): void {
  setTransport((request) => fixtureTransport(request.url === '/api/lines' ? { ...request, scenario } : request));
}

const rowOf = (name: string) => within(screen.getByRole('table', { name: 'Lines you can call' })).getByText(name).closest('tr') as HTMLElement;

describe('caller simulator', () => {
  it('shows the banner verbatim and the explanation with a link to the wall', async () => {
    setFixtureUser('supervisor');
    renderApp('/simulator');
    expect(await screen.findByRole('heading', { level: 1, name: 'Caller simulator' })).toBeTruthy();
    expect(screen.getByText('Test traffic only.')).toBeTruthy();
    expect(await screen.findByRole('region', { name: 'Lines' })).toBeTruthy();
    expect(within(screen.getByRole('heading', { level: 1 }).parentElement ?? document.body).getByRole('link', { name: 'Live wall' }).getAttribute('href')).toBe('/wall');
  });

  it('lists the lines with flow@version and a Test only pill on the test line', async () => {
    setFixtureUser('supervisor');
    renderApp('/simulator');
    await screen.findByRole('table', { name: 'Lines you can call' });
    const main = await screen.findByText('Main line');
    expect(main).toBeTruthy();
    expect(rowOf('Main line').textContent).toContain('+1 555 0100');
    expect(rowOf('Main line').textContent).toContain('card-lost v2');
    expect(within(rowOf('Main line')).queryByText('Test only')).toBeNull();
    expect(within(rowOf('Test line')).getByText('Test only')).toBeTruthy();
    expect(rowOf('Branch line').textContent).toContain('branch-hours v1');
  });

  it('links each line to the caller page in a new tab with noopener noreferrer', async () => {
    setFixtureUser('supervisor');
    renderApp('/simulator');
    await screen.findByText('Main line');
    const link = within(rowOf('Test line')).getByRole('link', { name: 'Open caller page' });
    expect(link.getAttribute('href')).toBe(`${callerBase}?line=test-line&test=1`);
    expect(callerBase).toBe('https://call.localhost:8800/');
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
  });

  it('gives a role without lines.read the forbidden screen and fetches no lines', async () => {
    setFixtureUser('agent');
    const asked: string[] = [];
    setTransport((request) => {
      asked.push(request.url);
      return fixtureTransport(request);
    });
    renderApp('/simulator');
    expect(await screen.findByText('Not available')).toBeTruthy();
    expect(asked).not.toContain('/api/lines');
    expect(screen.queryByRole('heading', { name: 'Caller simulator' })).toBeNull();
  });

  it('shows the empty state', async () => {
    setFixtureUser('supervisor');
    linesScenario('empty');
    renderApp('/simulator');
    expect(await screen.findByText('No lines yet')).toBeTruthy();
  });

  it('shows the error with its ref', async () => {
    setFixtureUser('supervisor');
    linesScenario('error');
    renderApp('/simulator');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Could not load the lines.');
    expect(await screen.findByText(/Error ref /)).toBeTruthy();
  });

  it('shows forbidden when the API refuses the list', async () => {
    setFixtureUser('supervisor');
    linesScenario('forbidden');
    renderApp('/simulator');
    expect(await screen.findByText(/The simulator needs a supervisor or an administrator/)).toBeTruthy();
  });

  it('shows a loading skeleton while pending', async () => {
    setFixtureUser('supervisor');
    linesScenario('hang');
    renderApp('/simulator');
    expect(await screen.findByRole('status', { name: 'Loading lines' })).toBeTruthy();
  });

  it('adds a Simulator entry to the supervisor nav', async () => {
    setFixtureUser('supervisor');
    renderApp('/simulator');
    expect((await screen.findAllByRole('link', { name: /Simulator/ })).length).toBeGreaterThan(0);
  });
});
