import { describe, expect, it } from 'vitest';
import { fixtureCatalogue } from '@/api/fixtures/data';
import { messages } from '../messages';
import { groupOf } from './Palette';

// The server's step types (synapse/flow/model.py) plus the ones the fixture catalogue may lag on.
const serverTypes = ['say', 'collect', 'agent', 'confirm', 'review', 'action', 'call', 'end', 'escalate'];

describe('palette', () => {
  it.each([...new Set([...serverTypes, ...fixtureCatalogue.stepTypes.map((t) => t.type)])])('%s has a group and a description', (type) => {
    expect(groupOf[type]).toBeDefined();
    expect(messages.editor.palette.about[type]).toBeTruthy();
  });
});
