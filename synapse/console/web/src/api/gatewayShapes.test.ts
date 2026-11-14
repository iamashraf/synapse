/**
 * Bodies the REAL gateway returned (demo-1 preflight capture, 2026-11-13, demo content only).
 * The parsers must accept them; the first version of the flow parser failed on `graph.schema: 1`.
 */
import { describe, expect, it } from 'vitest';
import { parseCatalogue, parseFlowList, parseFlowVersion, parseLineList } from './schemas';

const raw = import.meta.glob<string>('/src/api/gatewayShapes/*.json', { query: '?raw', import: 'default', eager: true });
const body = (name: string): unknown => {
  const text = raw[`/src/api/gatewayShapes/${name}.json`];
  if (text === undefined) throw new Error(`missing capture ${name}`);
  return JSON.parse(text);
};

describe('gateway captures', () => {
  it('has every captured body (a stub glob would pass the tests below vacuously)', () => {
    expect(Object.keys(raw)).toHaveLength(5);
  });

  it('parses the flow list', () => {
    const list = parseFlowList(body('flows'));
    expect(list.items.length).toBeGreaterThan(0);
  });

  it.each(['flow-version-v001', 'flow-version-v002'])('parses %s and keeps the integer schema as received', (name) => {
    const version = parseFlowVersion(body(name));
    expect(version.graph.schema).toBe(1);
    expect(version.graph.nodes.length).toBeGreaterThan(0);
  });

  it('parses the lines, including a line with no number', () => {
    const lines = parseLineList(body('lines'));
    expect(lines.items[0]?.number).toBeNull();
    expect(lines.items[0]?.flow).toBe('lost_card_line');
  });

  it('parses the catalogue', () => {
    const catalogue = parseCatalogue(body('catalogue'));
    expect(catalogue.stepTypes.length).toBeGreaterThan(0);
  });
});
